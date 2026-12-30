"""Safe image processor for PNG, JPG/JPEG, and WEBP attachments.

Enforces decompression-bomb pixel limits safely across concurrent worker threads,
applies EXIF orientation correction, strips private EXIF metadata, and produces a
resized base64 payload suitable for vision-capable AI providers.
"""

from __future__ import annotations

import base64
import io
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

ProgressCallback = Callable[[int], None]

# Synchronizes access to Pillow's process-global Image.MAX_IMAGE_PIXELS ceiling
# so concurrent attachment worker threads can never interfere with each other's limits.
_PILLOW_LIMIT_LOCK = threading.RLock()


class ImageProcessingError(RuntimeError):
    """Raised when image decoding or encoding fails or is cancelled."""


@dataclass
class ExtractedImage:
    width: int
    height: int
    image_format: str
    color_mode: str
    encoded_mime: str
    base64_data: str
    summary_text: str
    metadata: dict[str, str] = field(default_factory=dict)


class ImageProcessor:
    """Decodes, validates, strips EXIF, and encodes uploaded images for multimodal AI."""

    def __init__(self, max_dimension: int = 1536, max_pixels: int = 40_000_000) -> None:
        self.max_dimension = max_dimension
        self.max_pixels = max_pixels

    def process(
        self,
        path: Path,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> ExtractedImage:
        if cancel_event is not None and cancel_event.is_set():
            raise ImageProcessingError("Image processing cancelled by user.")
        try:
            from PIL import Image, ImageOps  # type: ignore
        except ImportError as exc:
            raise ImageProcessingError("Image processing requires 'Pillow' (`pip install Pillow`).") from exc

        try:
            if progress_cb:
                progress_cb(20)

            # Synchronize Pillow open/verify/decode so global Image.MAX_IMAGE_PIXELS
            # is never raced across concurrent attachment workers.
            with _PILLOW_LIMIT_LOCK:
                prev_max = Image.MAX_IMAGE_PIXELS
                Image.MAX_IMAGE_PIXELS = self.max_pixels
                try:
                    with Image.open(path) as im:
                        w0, h0 = im.size
                        if w0 * h0 > self.max_pixels:
                            raise ImageProcessingError(
                                f"Image '{path.name}' exceeds pixel limit ({w0 * h0:,} > {self.max_pixels:,} pixels)."
                            )
                        im.verify()

                    if cancel_event is not None and cancel_event.is_set():
                        raise ImageProcessingError("Image processing cancelled by user.")

                    with Image.open(path) as im2:
                        w1, h1 = im2.size
                        if w1 * h1 > self.max_pixels:
                            raise ImageProcessingError(
                                f"Image '{path.name}' exceeds pixel limit ({w1 * h1:,} > {self.max_pixels:,} pixels)."
                            )
                        orig_format = (im2.format or path.suffix.lstrip(".")).upper()
                        orig_mode = im2.mode
                        oriented = ImageOps.exif_transpose(im2)
                        w, h = oriented.size
                        work = oriented.copy()
                finally:
                    Image.MAX_IMAGE_PIXELS = prev_max

            if progress_cb:
                progress_cb(60)

            if max(w, h) > self.max_dimension:
                work.thumbnail((self.max_dimension, self.max_dimension), Image.Resampling.LANCZOS)

            # Re-encode cleanly without EXIF/GPS metadata
            buf = io.BytesIO()
            if work.mode in ("RGBA", "LA", "P"):
                work.convert("RGBA").save(buf, format="PNG", optimize=True)
                enc_mime = "image/png"
            else:
                work.convert("RGB").save(buf, format="JPEG", quality=88, optimize=True)
                enc_mime = "image/jpeg"
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")

            if progress_cb:
                progress_cb(100)
            summary = (
                f"Attached Image: {path.name} ({orig_format}, {w}x{h} px, mode={orig_mode}, "
                f"encoded as {enc_mime} for vision analysis)."
            )
            return ExtractedImage(
                width=w,
                height=h,
                image_format=orig_format,
                color_mode=orig_mode,
                encoded_mime=enc_mime,
                base64_data=b64,
                summary_text=summary,
                metadata={"width": str(w), "height": str(h), "format": orig_format, "mode": orig_mode},
            )
        except ImageProcessingError:
            raise
        except Exception as exc:
            raise ImageProcessingError(f"Failed to decode image '{path.name}': {exc}") from exc
