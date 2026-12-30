"""Photoshop & Image Editing Studio for J.A.R.V.I.S.

Provides real programmatic image editing powered by Pillow:
- Text overlays with clean drop shadows (top, center, bottom)
- Studio lighting effects (cinematic, neon cyan/magenta, golden hour, dramatic dark, soft glow, vignette)
- Adjustments & filters (brightness, contrast, saturation, sharpness, blur, grayscale, sepia)
- Saves non-destructive exports to Desktop/Jarvis_Creations/photoshop/ and opens the result.
"""

from __future__ import annotations

import os
import tempfile
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional



# Native Adobe Photoshop Desktop Tools & Adjustments (Windows SendKeys syntax)
PHOTOSHOP_SHORTCUTS: dict[str, str] = {
    # Tools
    "move": "v",
    "marquee": "m",
    "lasso": "l",
    "magic wand": "w",
    "quick selection": "w",
    "crop": "c",
    "eyedropper": "i",
    "healing": "j",
    "spot healing": "j",
    "brush": "b",
    "clone stamp": "s",
    "stamp": "s",
    "eraser": "e",
    "gradient": "g",
    "paint bucket": "g",
    "dodge": "o",
    "burn": "o",
    "pen": "p",
    "text": "t",
    "type": "t",
    "zoom": "z",
    "hand": "h",
    # Adjustments & Layer Actions
    "levels": "^l",
    "curves": "^m",
    "hue saturation": "^u",
    "hue": "^u",
    "color balance": "^b",
    "auto tone": "^+l",
    "auto contrast": "^%+l",
    "auto color": "^+b",
    "invert": "^i",
    "desaturate": "^+u",
    "black and white": "^%+b",
    "duplicate layer": "^j",
    "new layer": "^+n",
    "merge": "^e",
    "flatten": "^+e",
    "free transform": "^t",
    "transform": "^t",
    "undo": "^z",
    "save": "^s",
    "export": "^%+w",
}

@dataclass
class PhotoEditResult:
    ok: bool
    message: str
    output_path: Optional[Path] = None


def _load_font(size: int) -> Any:
    from PIL import ImageFont  # type: ignore

    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


class PhotoshopStudio:
    """Real image editor for text overlays, studio lighting, color grading, and filters."""

    def __init__(self, output_dir: Optional[Path] = None) -> None:
        if output_dir is not None:
            self.output_dir = Path(output_dir)
        else:
            desktop = Path.home() / "Desktop"
            self.output_dir = (desktop if desktop.exists() else Path.home()) / "Jarvis_Creations" / "photoshop"
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.output_dir = Path(tempfile.gettempdir()) / "Jarvis_Creations" / "photoshop_edits"
            self.output_dir.mkdir(parents=True, exist_ok=True)

    def edit_image(
        self,
        image_path: Path | str,
        instruction: str,
        auto_open: bool = True,
    ) -> PhotoEditResult:
        """Apply requested text, lighting, color grading, and filters to an image."""
        src = Path(image_path).expanduser()
        if not src.exists() or not src.is_file():
            return PhotoEditResult(ok=False, message=f"Image file not found: {src}")

        try:
            from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps  # type: ignore
        except ImportError:
            return PhotoEditResult(
                ok=False,
                message="Pillow is required for Photoshop edits. Run `pip install Pillow`.",
            )

        low = instruction.lower()
        applied: list[str] = []

        try:
            with Image.open(src) as raw_im:
                im = raw_im.convert("RGBA")

                # 1. Color / Filter Presets
                if "grayscale" in low or "black and white" in low or "b&w" in low:
                    im = ImageOps.grayscale(im).convert("RGBA")
                    applied.append("B&W filter")

                if "sepia" in low or "vintage" in low:
                    gray = ImageOps.grayscale(im)
                    sepia = ImageOps.colorize(gray, black="#2b1b0e", white="#f5e1c0").convert("RGBA")
                    im = Image.blend(im, sepia, 0.75)
                    applied.append("sepia tone")

                if "blur" in low:
                    im = im.filter(ImageFilter.GaussianBlur(radius=3.5))
                    applied.append("soft blur")

                if "sharpen" in low or "crisp" in low or "hd" in low:
                    im = ImageEnhance.Sharpness(im).enhance(1.65)
                    applied.append("sharpen")

                # 2. Studio Lighting & Color Grading
                if "cinematic" in low or "dramatic" in low:
                    im = ImageEnhance.Contrast(im).enhance(1.28)
                    im = ImageEnhance.Color(im).enhance(0.88)
                    im = self._apply_vignette(im, strength=0.45)
                    applied.append("cinematic lighting & vignette")
                elif "neon" in low or "cyberpunk" in low or "stark" in low:
                    im = ImageEnhance.Contrast(im).enhance(1.22)
                    im = self._apply_gradient_lighting(im, (0, 240, 255, 95), (219, 39, 119, 85))
                    applied.append("neon dual-tone lighting")
                elif "golden" in low or "warm" in low or "sun" in low:
                    im = ImageEnhance.Color(im).enhance(1.18)
                    im = self._apply_gradient_lighting(im, (255, 180, 60, 95), (255, 110, 40, 50))
                    applied.append("golden hour lighting")
                elif "glow" in low or "bloom" in low:
                    blurred = im.filter(ImageFilter.GaussianBlur(radius=12))
                    im = Image.blend(im, blurred, 0.30)
                    im = ImageEnhance.Brightness(im).enhance(1.08)
                    applied.append("soft studio glow")
                elif "lighting" in low or "light" in low:
                    im = ImageEnhance.Brightness(im).enhance(1.12)
                    im = ImageEnhance.Contrast(im).enhance(1.15)
                    im = self._apply_spotlight(im)
                    applied.append("studio spotlight")

                if "bright" in low or "brighter" in low:
                    im = ImageEnhance.Brightness(im).enhance(1.25)
                    applied.append("brightness boost")
                if "dark" in low or "moody" in low:
                    im = ImageEnhance.Brightness(im).enhance(0.78)
                    applied.append("moody exposure")
                if "contrast" in low:
                    im = ImageEnhance.Contrast(im).enhance(1.30)
                    applied.append("contrast boost")
                if "vignette" in low:
                    im = self._apply_vignette(im, strength=0.5)
                    applied.append("vignette")

                # 3. Text Overlay ("add text 'HELLO'" or "with text HELLO")
                text_match = re.search(
                    r"(?:add\s+text|with\s+text|text)\s+[\"']([^\"']+)[\"']",
                    instruction,
                    re.IGNORECASE,
                )
                if not text_match:
                    text_match = re.search(
                        r"(?:add\s+text|with\s+text)\s+([a-zA-Z0-9\s!.,?-]{2,40}?)(?:\s+(?:and|with|at|on|in|to)\b|$)",
                        instruction,
                        re.IGNORECASE,
                    )
                if text_match:
                    overlay_text = text_match.group(1).strip()
                    im = self._draw_text_overlay(im, overlay_text, low)
                    applied.append(f'text "{overlay_text}"')

                if not applied:
                    # Default tasteful studio polish if user just said "photoshop <file>"
                    im = ImageEnhance.Contrast(im).enhance(1.12)
                    im = ImageEnhance.Sharpness(im).enhance(1.2)
                    applied.append("auto studio polish")

                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                out_ext = ".png" if src.suffix.lower() == ".png" else ".jpg"
                out_file = self.output_dir / f"{src.stem}_edited_{stamp}{out_ext}"
                if out_ext == ".jpg":
                    im.convert("RGB").save(out_file, format="JPEG", quality=94)
                else:
                    im.save(out_file, format="PNG")

            if auto_open and os.name == "nt":
                try:
                    os.startfile(str(out_file))  # type: ignore[attr-defined]
                except Exception:
                    pass

            summary = ", ".join(applied)
            return PhotoEditResult(
                ok=True,
                message=f"Photoshop edit complete ({summary}), sir. Saved to {out_file}.",
                output_path=out_file,
            )
        except Exception as exc:
            return PhotoEditResult(ok=False, message=f"Photoshop edit failed: {exc}")

    @staticmethod
    def _apply_gradient_lighting(im: Any, top_left_rgba: tuple[int, int, int, int], bottom_right_rgba: tuple[int, int, int, int]) -> Any:
        from PIL import Image, ImageDraw  # type: ignore

        w, h = im.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        draw.ellipse((-w * 0.2, -h * 0.2, w * 0.7, h * 0.7), fill=top_left_rgba)
        draw.ellipse((w * 0.35, h * 0.35, w * 1.2, h * 1.2), fill=bottom_right_rgba)
        from PIL import ImageFilter  # type: ignore
        overlay = overlay.filter(ImageFilter.GaussianBlur(radius=max(20, min(w, h) // 8)))
        return Image.alpha_composite(im, overlay)

    @staticmethod
    def _apply_spotlight(im: Any) -> Any:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore

        w, h = im.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        draw.ellipse((w * 0.2, h * 0.12, w * 0.8, h * 0.75), fill=(255, 250, 235, 70))
        overlay = overlay.filter(ImageFilter.GaussianBlur(radius=max(20, min(w, h) // 7)))
        return Image.alpha_composite(im, overlay)

    @staticmethod
    def _apply_vignette(im: Any, strength: float = 0.45) -> Any:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore

        w, h = im.size
        alpha_val = int(255 * min(0.85, max(0.1, strength)))
        mask = Image.new("RGBA", (w, h), (0, 0, 0, alpha_val))
        draw = ImageDraw.Draw(mask)
        pad_x, pad_y = int(w * 0.14), int(h * 0.14)
        draw.ellipse((pad_x, pad_y, w - pad_x, h - pad_y), fill=(0, 0, 0, 0))
        mask = mask.filter(ImageFilter.GaussianBlur(radius=max(24, min(w, h) // 6)))
        return Image.alpha_composite(im, mask)

    @staticmethod
    def _draw_text_overlay(im: Any, text: str, low_flags: str) -> Any:
        from PIL import Image, ImageDraw  # type: ignore

        w, h = im.size
        txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(txt_layer)

        font_size = max(24, min(110, int(min(w, h) * 0.085)))
        font = _load_font(font_size)
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

        x = (w - tw) / 2.0
        if "top" in low_flags:
            y = h * 0.08
        elif "center" in low_flags or "middle" in low_flags:
            y = (h - th) / 2.0
        else:
            y = h - th - max(28, h * 0.08)

        text_color = (0, 240, 255, 255) if "cyan" in low_flags else (
            (255, 200, 60, 255) if "gold" in low_flags else (255, 255, 255, 255)
        )
        # Drop shadow for crisp readability
        shadow_offset = max(2, font_size // 18)
        draw.text((x + shadow_offset, y + shadow_offset), text, font=font, fill=(0, 0, 0, 195))
        draw.text((x, y), text, font=font, fill=text_color)
        return Image.alpha_composite(im, txt_layer)

    # ── Native Adobe Photoshop Desktop Tool & Adjustment Automation ───────

    def control_photoshop_tool(self, action: str) -> PhotoEditResult:
        """Bring Adobe Photoshop forward on Windows and activate a tool, layer action, or adjustment."""
        act = action.strip().lower()
        shortcut = PHOTOSHOP_SHORTCUTS.get(act)
        if not shortcut:
            for k, v in PHOTOSHOP_SHORTCUTS.items():
                if k in act:
                    act = k
                    shortcut = v
                    break
        if not shortcut:
            return PhotoEditResult(
                ok=False,
                message=(
                    f"Unsupported Photoshop tool '{action}'. Supported tools: brush, eraser, clone stamp, "
                    "healing, lasso, magic wand, crop, pen, text, dodge, levels, curves, hue saturation, "
                    "auto tone, duplicate layer, free transform, save, export."
                ),
            )

        if os.name != "nt":
            return PhotoEditResult(
                ok=True,
                message=f"Photoshop tool '{act}' ({shortcut}) ready (executes natively inside Adobe Photoshop on Windows 10/11).",
            )

        ps_script = (
            "$wshell = New-Object -ComObject WScript.Shell; "
            "$ok = $wshell.AppActivate('Adobe Photoshop'); "
            "if (-not $ok) { $ok = $wshell.AppActivate('Photoshop') }; "
            "if ($ok) { Start-Sleep -Milliseconds 140; "
            f"$wshell.SendKeys('{shortcut}'); Write-Output 'OK' }} "
            "else { Write-Output 'NOT_RUNNING' }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=6,
            )
            out = (proc.stdout or "").strip()
            if "NOT_RUNNING" in out:
                return PhotoEditResult(
                    ok=False,
                    message="Adobe Photoshop is not open right now, sir. Say 'open photoshop' first.",
                )
            return PhotoEditResult(ok=True, message=f"Activated '{act}' in Adobe Photoshop, sir.")
        except Exception as exc:
            return PhotoEditResult(ok=False, message=f"Photoshop control failed: {exc}")

    def open_in_adobe_photoshop(self, image_path: Path | str) -> PhotoEditResult:
        """Open an image file directly inside Adobe Photoshop desktop (via COM or executable)."""
        src = Path(image_path).expanduser().resolve()
        if not src.exists() or not src.is_file():
            return PhotoEditResult(ok=False, message=f"Image file not found: {src}")
        if os.name != "nt":
            return PhotoEditResult(ok=True, message=f"Ready to open {src.name} in Adobe Photoshop on Windows 10/11.")

        escaped = str(src).replace("'", "''")
        ps_com = (
            f"$app = New-Object -ComObject Photoshop.Application; "
            f"$app.Visible = $true; "
            f"$app.Open('{escaped}')"
        )
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_com], check=True, timeout=15)
            return PhotoEditResult(ok=True, message=f"Opened {src.name} inside Adobe Photoshop, sir.", output_path=src)
        except Exception:
            try:
                subprocess.Popen(["Photoshop.exe", str(src)], shell=False)
                return PhotoEditResult(ok=True, message=f"Launched {src.name} in Adobe Photoshop, sir.", output_path=src)
            except Exception as exc:
                return PhotoEditResult(ok=False, message=f"Could not open in Adobe Photoshop: {exc}")

    # ── Photoshop Album Sheet Automation (PSD Template + Photos -> Layered PSD & Print JPG) ──

    @staticmethod
    def _js_escape(path_str: str) -> str:
        return str(path_str).replace("\\", "/").replace('"', '\\"')

    def build_album_psd_jsx(
        self,
        psd_template: Path,
        image_paths: list[Path],
        out_psd: Path,
        out_jpg: Path,
    ) -> str:
        """Generate an Adobe Photoshop ExtendScript (.jsx) that auto-places & clips photos into a PSD album template."""
        psd_esc = self._js_escape(str(psd_template.resolve()))
        out_psd_esc = self._js_escape(str(out_psd.resolve()))
        out_jpg_esc = self._js_escape(str(out_jpg.resolve()))
        imgs_js = ", ".join(f'"{self._js_escape(str(p.resolve()))}"' for p in image_paths)

        return f"""#target photoshop
app.bringToFront();
var origUnits = app.preferences.rulerUnits;
app.preferences.rulerUnits = Units.PIXELS;
app.displayDialogs = DialogModes.NO;

function collectFrameLayers(parent, out) {{
    for (var i = 0; i < parent.layers.length; i++) {{
        var lyr = parent.layers[i];
        if (!lyr.visible) continue;
        if (lyr.typename === "LayerSet") {{
            collectFrameLayers(lyr, out);
        }} else if (lyr.typename === "ArtLayer") {{
            if (lyr.isBackgroundLayer) continue;
            if (lyr.kind === LayerKind.TEXT) continue;
            var nm = lyr.name.toLowerCase();
            var b = lyr.bounds;
            var w = b[2].as("px") - b[0].as("px");
            var h = b[3].as("px") - b[1].as("px");
            if (w < 60 || h < 60) continue;
            var isFrame = (
                nm.indexOf("photo") !== -1 || nm.indexOf("image") !== -1 || nm.indexOf("img") !== -1 ||
                nm.indexOf("pic") !== -1 || nm.indexOf("frame") !== -1 || nm.indexOf("box") !== -1 ||
                nm.indexOf("mask") !== -1 || nm.indexOf("slot") !== -1 || nm.indexOf("shape") !== -1 ||
                nm.indexOf("rect") !== -1 || nm.indexOf("layer") !== -1 || lyr.kind === LayerKind.SMARTOBJECT
            );
            if (isFrame) {{
                out.push({{ layer: lyr, x: b[0].as("px"), y: b[1].as("px"), w: w, h: h }});
            }}
        }}
    }}
}}

function placePhotoFile(filePath) {{
    var desc = new ActionDescriptor();
    desc.putPath(charIDToTypeID("null"), new File(filePath));
    desc.putEnumerated(charIDToTypeID("FTcs"), charIDToTypeID("QCSt"), charIDToTypeID("Qcsa"));
    executeAction(charIDToTypeID("Plc "), desc, DialogModes.NO);
}}

function createClippingMask() {{
    var desc = new ActionDescriptor();
    var ref = new ActionReference();
    ref.putEnumerated(charIDToTypeID("Lyr "), charIDToTypeID("Ordn"), charIDToTypeID("Trgt"));
    desc.putReference(charIDToTypeID("null"), ref);
    executeAction(charIDToTypeID("GrpL"), desc, DialogModes.NO);
}}

try {{
    var doc = app.open(new File("{psd_esc}"));
    var photos = [{imgs_js}];
    var frames = [];
    collectFrameLayers(doc, frames);

    // Sort frames left-to-right, top-to-bottom for predictable album placement
    frames.sort(function(a, b) {{
        if (Math.abs(a.y - b.y) > 80) return a.y - b.y;
        return a.x - b.x;
    }});

    var count = Math.min(photos.length, frames.length);
    for (var idx = 0; idx < count; idx++) {{
        var f = frames[idx];
        doc.activeLayer = f.layer;
        placePhotoFile(photos[idx]);
        var placed = doc.activeLayer;

        // Aspect-fill (cover) the placeholder frame cleanly
        var pb = placed.bounds;
        var pw = pb[2].as("px") - pb[0].as("px");
        var ph = pb[3].as("px") - pb[1].as("px");
        if (pw > 0 && ph > 0) {{
            var scale = Math.max(f.w / pw, f.h / ph) * 100.5;
            placed.resize(scale, scale, AnchorPosition.MIDDLECENTER);
            var nb = placed.bounds;
            var ncx = (nb[0].as("px") + nb[2].as("px")) / 2.0;
            var ncy = (nb[1].as("px") + nb[3].as("px")) / 2.0;
            var fcx = f.x + f.w / 2.0;
            var fcy = f.y + f.h / 2.0;
            placed.translate(fcx - ncx, fcy - ncy);
        }}
        // Clip placed photo cleanly into the PSD template frame layer
        createClippingMask();
    }}

    // Save layered PSD output
    var psdOpts = new PhotoshopSaveOptions();
    psdOpts.layers = true;
    psdOpts.embedColorProfile = true;
    doc.saveAs(new File("{out_psd_esc}"), psdOpts, true, Extension.LOWERCASE);

    // Export high-quality print-ready JPG
    var jpgOpts = new JPEGSaveOptions();
    jpgOpts.quality = 12;
    jpgOpts.embedColorProfile = true;
    doc.saveAs(new File("{out_jpg_esc}"), jpgOpts, true, Extension.LOWERCASE);
}} finally {{
    app.preferences.rulerUnits = origUnits;
    app.displayDialogs = DialogModes.ALL;
}}
"""

    @staticmethod
    def _find_photoshop_exe() -> Optional[Path]:
        for base in (Path("C:/Program Files/Adobe"), Path("C:/Program Files (x86)/Adobe")):
            if base.exists():
                for exe in sorted(base.glob("Adobe Photoshop*/Photoshop.exe"), reverse=True):
                    return exe
        return None

    def create_album_sheet_from_psd(
        self,
        psd_template_path: Path | str,
        image_paths: list[Path | str],
        launch_photoshop: bool = True,
    ) -> PhotoEditResult:
        """Automate Adobe Photoshop with an ExtendScript (.jsx) to place & clip photos into a PSD album template."""
        psd_file = Path(psd_template_path).expanduser()
        if not psd_file.exists():
            return PhotoEditResult(ok=False, message=f"Album PSD template not found: {psd_file}")
        if psd_file.suffix.lower() not in (".psd", ".psb"):
            return PhotoEditResult(ok=False, message="Template file must be a Photoshop .psd or .psb file.")

        valid_imgs = [Path(p).expanduser() for p in image_paths if Path(p).expanduser().exists()]
        if not valid_imgs:
            return PhotoEditResult(ok=False, message="No valid photo files were provided for the album sheet.")

        album_dir = self.output_dir.parent / "albums"
        album_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", psd_file.stem)[:28] or "album_sheet"
        out_psd = album_dir / f"{stem}_{stamp}.psd"
        out_jpg = album_dir / f"{stem}_{stamp}.jpg"
        jsx_path = album_dir / f"{stem}_{stamp}.jsx"

        jsx_code = self.build_album_psd_jsx(psd_file, valid_imgs, out_psd, out_jpg)
        jsx_path.write_text(jsx_code, encoding="utf-8")

        if launch_photoshop and os.name == "nt":
            ps_exe = self._find_photoshop_exe()
            if ps_exe is not None:
                try:
                    subprocess.Popen([str(ps_exe), str(jsx_path)])
                    return PhotoEditResult(
                        ok=True,
                        message=(
                            f"Launched Adobe Photoshop to auto-place {len(valid_imgs)} photo(s) into '{psd_file.name}' "
                            f"with clipping masks. Output will save to {out_psd} and {out_jpg}."
                        ),
                        output_path=out_psd,
                    )
                except Exception as exc:
                    return PhotoEditResult(
                        ok=False,
                        message=f"Generated Photoshop script at {jsx_path}, but failed to launch Photoshop: {exc}",
                        output_path=jsx_path,
                    )
            return PhotoEditResult(
                ok=True,
                message=(
                    f"Generated Photoshop Album Automation script at {jsx_path} for {len(valid_imgs)} photo(s). "
                    "In Adobe Photoshop, run File -> Scripts -> Browse and select this .jsx file."
                ),
                output_path=jsx_path,
            )

        return PhotoEditResult(
            ok=True,
            message=f"Generated Photoshop Album ExtendScript (.jsx) at {jsx_path} for {len(valid_imgs)} photo(s) + '{psd_file.name}'.",
            output_path=jsx_path,
        )

    @staticmethod
    def _compute_pro_album_slots(
        n: int,
        W: int,
        H: int,
        pad: int,
        top_y: int,
        avail_h: int,
        gap: int,
        center_gutter: int,
        layout_style: str = "auto_pro",
    ) -> list[tuple[int, int, int, int]]:
        """Compute balanced, editorial 2-page wedding/studio album slots with center-fold gutter safety."""
        half_w = (W - 2 * pad - center_gutter) // 2
        left_x = pad
        right_x = pad + half_w + center_gutter
        style = (layout_style or "auto_pro").strip().lower()

        if n <= 1:
            return [(pad, top_y, W - 2 * pad, avail_h)]

        if style == "classic_magazine":
            if n == 2:
                return [(left_x, top_y, half_w, avail_h), (right_x, top_y, half_w, avail_h)]
            if n == 3:
                col_w = (W - 2 * pad - 2 * gap) // 3
                return [(pad + i * (col_w + gap), top_y, col_w, avail_h) for i in range(3)]
            if n == 4:
                sub_h = (avail_h - gap) // 2
                return [
                    (left_x, top_y, half_w, sub_h),
                    (left_x, top_y + sub_h + gap, half_w, sub_h),
                    (right_x, top_y, half_w, sub_h),
                    (right_x, top_y + sub_h + gap, half_w, sub_h),
                ]
            cols = 2
            rows = 2
            cw = (half_w - gap) // cols
            ch = (avail_h - gap) // rows
            cells = []
            for px in (left_x, right_x):
                for r in range(rows):
                    for c in range(cols):
                        cells.append((px + c * (cw + gap), top_y + r * (ch + gap), cw, ch))
            return cells[:n]

        if style == "hero_center" and n >= 3:
            # Editorial panoramic center hero flanked by vertical portrait strips on left & right
            side_w = int((W - 2 * pad - 2 * gap) * 0.24)
            mid_w = (W - 2 * pad - 2 * gap) - 2 * side_w
            mid_x = pad + side_w + gap
            far_x = mid_x + mid_w + gap
            slots: list[tuple[int, int, int, int]] = [(mid_x, top_y, mid_w, avail_h)]
            rem = n - 1
            left_n = (rem + 1) // 2
            right_n = rem - left_n
            lh = (avail_h - gap * max(0, left_n - 1)) // max(1, left_n)
            for i in range(left_n):
                slots.append((pad, top_y + i * (lh + gap), side_w, lh))
            if right_n > 0:
                rh = (avail_h - gap * max(0, right_n - 1)) // right_n
                for i in range(right_n):
                    slots.append((far_x, top_y + i * (rh + gap), side_w, rh))
            return slots[:n]

        # Editorial Pro / Hero-Left / Cinematic Collage layouts (Canvera / Karizma studio proportions)
        if n == 2:
            # Asymmetric luxury 56/44 editorial pairing respecting safe fold
            return [
                (left_x, top_y, half_w, avail_h),
                (right_x + int(half_w * 0.06), top_y + int(avail_h * 0.05), int(half_w * 0.88), int(avail_h * 0.90)),
            ]
        if n == 3:
            sub_h = (avail_h - gap) // 2
            return [
                (left_x, top_y, half_w, avail_h),
                (right_x, top_y, half_w, sub_h),
                (right_x, top_y + sub_h + gap, half_w, sub_h),
            ]
        if n == 4:
            # 1 dominant left hero + right editorial trio (1 wide top + 2 portrait bottom)
            top_h = int((avail_h - gap) * 0.52)
            bot_h = avail_h - gap - top_h
            bot_w = (half_w - gap) // 2
            return [
                (left_x, top_y, half_w, avail_h),
                (right_x, top_y, half_w, top_h),
                (right_x, top_y + top_h + gap, bot_w, bot_h),
                (right_x + bot_w + gap, top_y + top_h + gap, bot_w, bot_h),
            ]
        if n == 5:
            # Left: 1 full-height hero; Right: 2x2 balanced gallery mosaic
            cw = (half_w - gap) // 2
            ch = (avail_h - gap) // 2
            return [
                (left_x, top_y, half_w, avail_h),
                (right_x, top_y, cw, ch),
                (right_x + cw + gap, top_y, cw, ch),
                (right_x, top_y + ch + gap, cw, ch),
                (right_x + cw + gap, top_y + ch + gap, cw, ch),
            ]
        if n == 6:
            # Classic 6-photo Karizma spread: Left 2 tall portraits; Right 1 wide hero + 3 strip frames
            lw = (half_w - gap) // 2
            top_h = int((avail_h - gap) * 0.56)
            bot_h = avail_h - gap - top_h
            strip_w = (half_w - 2 * gap) // 3
            return [
                (left_x, top_y, lw, avail_h),
                (left_x + lw + gap, top_y, lw, avail_h),
                (right_x, top_y, half_w, top_h),
                (right_x, top_y + top_h + gap, strip_w, bot_h),
                (right_x + strip_w + gap, top_y + top_h + gap, strip_w, bot_h),
                (right_x + 2 * (strip_w + gap), top_y + top_h + gap, strip_w, bot_h),
            ]
        # 7 or 8 photos: Left 1 hero + 2 side portraits (3); Right 1 wide + 3/4 mosaic
        lw_big = int((half_w - gap) * 0.60)
        lw_sm = half_w - gap - lw_big
        lh_sm = (avail_h - gap) // 2
        slots_78 = [
            (left_x, top_y, lw_big, avail_h),
            (left_x + lw_big + gap, top_y, lw_sm, lh_sm),
            (left_x + lw_big + gap, top_y + lh_sm + gap, lw_sm, lh_sm),
        ]
        rem_right = n - 3
        if rem_right <= 4:
            cw = (half_w - gap) // 2
            ch = (avail_h - gap) // 2
            r_cells = [
                (right_x, top_y, cw, ch),
                (right_x + cw + gap, top_y, cw, ch),
                (right_x, top_y + ch + gap, cw, ch),
                (right_x + cw + gap, top_y + ch + gap, cw, ch),
            ]
            slots_78.extend(r_cells[:rem_right])
        else:
            top_h = int((avail_h - gap) * 0.52)
            bot_h = avail_h - gap - top_h
            tw = (half_w - gap) // 2
            bw = (half_w - 2 * gap) // 3
            slots_78.extend([
                (right_x, top_y, tw, top_h),
                (right_x + tw + gap, top_y, tw, top_h),
                (right_x, top_y + top_h + gap, bw, bot_h),
                (right_x + bw + gap, top_y + top_h + gap, bw, bot_h),
                (right_x + 2 * (bw + gap), top_y + top_h + gap, bw, bot_h),
            ])
        return slots_78[:n]

    def create_instant_album_sheet(
        self,
        image_paths: list[Path | str],
        sheet_size: str = "12x36",
        theme: str = "royal_gold",
        title: str = "",
        open_in_photoshop: bool = False,
        layout_style: str = "auto_pro",
        subtitle: str = "",
        dpi: int = 100,
        auto_enhance: bool = True,
        show_guides: bool = False,
    ) -> PhotoEditResult:
        """Create a pro print-ready studio album spread JPG with editorial layouts, blurred bokeh backdrop,
        real Gaussian soft drop shadows, double-hairline keylines, EXIF auto-rotation, and studio color polish."""
        try:
            from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps  # type: ignore
        except ImportError:
            return PhotoEditResult(ok=False, message="Pillow is required (`pip install Pillow`).")

        valid_imgs = [Path(p).expanduser() for p in image_paths if Path(p).expanduser().exists()]
        if not valid_imgs:
            return PhotoEditResult(ok=False, message="Select at least one photo to build an album sheet.")

        # Inches (width_in, height_in) scaled by chosen DPI (150 fast / 300 true print-ready)
        inch_map = {
            "12x36": (36, 12),
            "12x30": (30, 12),
            "12x24": (24, 12),
            "12x18": (18, 12),
            "8x12": (12, 8),
        }
        w_in, h_in = inch_map.get(sheet_size.lower().strip(), (36, 12))
        eff_dpi = 300 if int(dpi) >= 250 else (150 if int(dpi) >= 130 else 100)
        W, H = int(w_in * eff_dpi), int(h_in * eff_dpi)
        scale_f = max(0.85, eff_dpi / 150.0)

        # Theme palette: (bg_rgb, accent_rgb, matte_rgb, text_rgb, bokeh_blend_alpha)
        themes = {
            "royal_gold": ((16, 14, 22), (218, 178, 92), (26, 22, 32), (246, 238, 220), 0.28),
            "ivory_classic": ((248, 244, 236), (186, 152, 88), (255, 255, 255), (46, 38, 30), 0.14),
            "rose_blush": ((250, 240, 242), (198, 134, 142), (255, 252, 252), (68, 42, 48), 0.18),
            "obsidian_modern": ((12, 15, 20), (226, 232, 240), (22, 26, 34), (242, 246, 252), 0.22),
            "cinematic_bokeh": ((14, 14, 18), (236, 224, 200), (255, 255, 255), (252, 248, 242), 0.55),
        }
        bg_rgb, accent_rgb, matte_rgb, text_rgb, bokeh_alpha = themes.get(theme, themes["royal_gold"])

        photos = valid_imgs[:8]

        # 1. Build luxury studio canvas with blurred bokeh hero backdrop + subtle edge vignette
        base_canvas = Image.new("RGB", (W, H), bg_rgb)
        if bokeh_alpha > 0.0:
            try:
                with Image.open(photos[0]) as hero_im:
                    hero_rgb = ImageOps.exif_transpose(hero_im).convert("RGB")
                    # Downscale -> strong Gaussian blur -> upscale for smooth creamy studio bokeh
                    small_w = max(120, W // 8)
                    small_h = max(40, H // 8)
                    bokeh = ImageOps.fit(hero_rgb, (small_w, small_h), method=Image.Resampling.BILINEAR)
                    bokeh = bokeh.filter(ImageFilter.GaussianBlur(radius=max(6, int(12 * scale_f))))
                    bokeh = bokeh.resize((W, H), Image.Resampling.BILINEAR)
                    base_canvas = Image.blend(base_canvas, bokeh, alpha=bokeh_alpha)
            except Exception:
                pass

        canvas = base_canvas.convert("RGBA")
        shadow_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow_layer)

        pad = int(H * 0.055)
        has_header = bool(title.strip() or subtitle.strip())
        header_h = int(84 * scale_f) if (title.strip() and subtitle.strip()) else (int(58 * scale_f) if has_header else 0)
        top_y = pad + header_h
        avail_h = H - top_y - pad
        gap = int(H * 0.024)
        center_gutter = int(W * 0.024)

        slots = self._compute_pro_album_slots(
            len(photos), W, H, pad, top_y, avail_h, gap, center_gutter, layout_style=layout_style
        )

        # 2. Pre-draw soft elevation shadows for every photo frame
        shadow_off = max(4, int(10 * scale_f))
        shadow_blur = max(6, int(14 * scale_f))
        matte_pad = max(4, int(9 * scale_f)) if theme in ("ivory_classic", "rose_blush", "cinematic_bokeh") else max(2, int(4 * scale_f))

        for sx, sy, sw, sh in slots:
            sdraw.rectangle(
                (sx - matte_pad + shadow_off, sy - matte_pad + shadow_off, sx + sw + matte_pad + shadow_off, sy + sh + matte_pad + shadow_off),
                fill=(0, 0, 0, 115),
            )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
        canvas = Image.alpha_composite(canvas, shadow_layer)
        draw = ImageDraw.Draw(canvas)

        # Subtle double-hairline studio border around entire spread
        outer_m = max(8, pad // 2)
        draw.rectangle((outer_m, outer_m, W - outer_m, H - outer_m), outline=(*accent_rgb, 185), width=max(2, int(3 * scale_f)))
        inner_m = outer_m + max(4, int(8 * scale_f))
        draw.rectangle((inner_m, inner_m, W - inner_m, H - inner_m), outline=(*accent_rgb, 90), width=max(1, int(1.5 * scale_f)))

        # 3. Fit, EXIF-orient, color-polish, matte, and composite each photo
        for img_path, (sx, sy, sw, sh) in zip(photos, slots):
            with Image.open(img_path) as im:
                oriented = ImageOps.exif_transpose(im).convert("RGB")
                if auto_enhance:
                    oriented = ImageEnhance.Contrast(oriented).enhance(1.06)
                    oriented = ImageEnhance.Color(oriented).enhance(1.05)
                    oriented = ImageEnhance.Sharpness(oriented).enhance(1.08)
                fitted = ImageOps.fit(oriented, (sw, sh), method=Image.Resampling.LANCZOS)

            # Gallery matte behind photo
            draw.rectangle(
                (sx - matte_pad, sy - matte_pad, sx + sw + matte_pad, sy + sh + matte_pad),
                fill=(*matte_rgb, 255),
                outline=(*accent_rgb, 210),
                width=max(1, int(2 * scale_f)),
            )
            canvas.paste(fitted.convert("RGBA"), (sx, sy))
            # Crisp inner hairline keyline
            draw.rectangle((sx, sy, sx + sw, sy + sh), outline=(*accent_rgb, 140), width=max(1, int(1.5 * scale_f)))

        # 4. Editorial studio title + optional subtitle with ornamental divider
        if title.strip():
            t_font = _load_font(int(40 * scale_f))
            tb = draw.textbbox((0, 0), title.strip(), font=t_font)
            tw = tb[2] - tb[0]
            ty = pad - int(10 * scale_f)
            draw.text(((W - tw) // 2, ty), title.strip(), font=t_font, fill=(*text_rgb, 255))
            # Subtle ornamental rules flanking title
            rule_y = ty + (tb[3] - tb[1]) // 2 + int(4 * scale_f)
            rule_len = max(30, int(90 * scale_f))
            gap_t = max(12, int(20 * scale_f))
            lx2 = (W - tw) // 2 - gap_t
            rx1 = (W + tw) // 2 + gap_t
            if lx2 - rule_len > outer_m:
                draw.line((lx2 - rule_len, rule_y, lx2, rule_y), fill=(*accent_rgb, 190), width=max(1, int(2 * scale_f)))
            if rx1 + rule_len < W - outer_m:
                draw.line((rx1, rule_y, rx1 + rule_len, rule_y), fill=(*accent_rgb, 190), width=max(1, int(2 * scale_f)))

        if subtitle.strip():
            s_font = _load_font(int(22 * scale_f))
            sb = draw.textbbox((0, 0), subtitle.strip(), font=s_font)
            sw_txt = sb[2] - sb[0]
            sy_txt = pad + (int(40 * scale_f) if title.strip() else 0)
            draw.text(((W - sw_txt) // 2, sy_txt), subtitle.strip(), font=s_font, fill=(*accent_rgb, 235))

        # 5. Optional print-shop center-fold crease & trim-bleed guide lines
        if show_guides:
            mid_x = W // 2
            draw.line((mid_x, 0, mid_x, H), fill=(0, 220, 255, 160), width=max(1, int(2 * scale_f)))
            bleed = int(0.125 * eff_dpi)
            draw.rectangle((bleed, bleed, W - bleed, H - bleed), outline=(255, 80, 120, 140), width=max(1, int(2 * scale_f)))

        final_rgb = canvas.convert("RGB")
        album_dir = self.output_dir.parent / "albums"
        album_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_jpg = album_dir / f"pro_album_{sheet_size}_{theme}_{eff_dpi}dpi_{stamp}.jpg"
        final_rgb.save(out_jpg, format="JPEG", quality=96, subsampling=0, dpi=(eff_dpi, eff_dpi))

        if open_in_photoshop:
            self.open_in_adobe_photoshop(out_jpg)

        return PhotoEditResult(
            ok=True,
            message=(
                f"Created pro {sheet_size} ({W}x{H}px @ {eff_dpi} DPI, {theme}/{layout_style}) album sheet "
                f"with {len(photos)} photo(s) at {out_jpg}."
            ),
            output_path=out_jpg,
        )

    def build_pro_layered_album_jsx(
        self,
        image_paths: list[Path],
        out_psd: Path,
        out_jpg: Path,
        sheet_size: str = "12x36",
        theme: str = "royal_gold",
        layout_style: str = "auto_pro",
        title: str = "",
        subtitle: str = "",
        dpi: int = 300,
    ) -> str:
        """Build a complete Adobe Photoshop ExtendScript (.jsx) that constructs a brand-new, fully layered
        300 DPI editorial album spread (Smart Object photos clipped into frames + editable text layers)."""
        inch_map = {"12x36": (36, 12), "12x30": (30, 12), "12x24": (24, 12), "12x18": (18, 12), "8x12": (12, 8)}
        w_in, h_in = inch_map.get(sheet_size.lower().strip(), (36, 12))
        eff_dpi = 300 if int(dpi) >= 250 else 150
        W, H = int(w_in * eff_dpi), int(h_in * eff_dpi)
        scale_f = eff_dpi / 150.0

        themes = {
            "royal_gold": ((16, 14, 22), (218, 178, 92), (246, 238, 220)),
            "ivory_classic": ((248, 244, 236), (186, 152, 88), (46, 38, 30)),
            "rose_blush": ((250, 240, 242), (198, 134, 142), (68, 42, 48)),
            "obsidian_modern": ((12, 15, 20), (226, 232, 240), (242, 246, 252)),
            "cinematic_bokeh": ((14, 14, 18), (236, 224, 200), (252, 248, 242)),
        }
        bg_rgb, acc_rgb, txt_rgb = themes.get(theme, themes["royal_gold"])

        photos = image_paths[:8]
        pad = int(H * 0.055)
        has_header = bool(title.strip() or subtitle.strip())
        header_h = int(84 * scale_f) if (title.strip() and subtitle.strip()) else (int(58 * scale_f) if has_header else 0)
        top_y = pad + header_h
        avail_h = H - top_y - pad
        gap = int(H * 0.024)
        center_gutter = int(W * 0.024)
        slots = self._compute_pro_album_slots(len(photos), W, H, pad, top_y, avail_h, gap, center_gutter, layout_style=layout_style)

        def _esc(p: Path | str) -> str:
            return str(p).replace("\\", "/").replace('"', '\\"')

        slots_js = ",\n        ".join(
            f'{{ path: "{_esc(p)}", x: {sx}, y: {sy}, w: {sw}, h: {sh} }}'
            for p, (sx, sy, sw, sh) in zip(photos, slots)
        )
        title_esc = title.strip().replace('"', '\\"')
        sub_esc = subtitle.strip().replace('"', '\\"')
        out_psd_esc = _esc(out_psd)
        out_jpg_esc = _esc(out_jpg)

        return f"""#target photoshop
app.bringToFront();

var origUnits = app.preferences.rulerUnits;
app.preferences.rulerUnits = Units.PIXELS;
app.displayDialogs = DialogModes.NO;

function makeColor(r, g, b) {{
    var c = new SolidColor();
    c.rgb.red = r; c.rgb.green = g; c.rgb.blue = b;
    return c;
}}

function placePhotoFile(filePath) {{
    var desc = new ActionDescriptor();
    desc.putPath(charIDToTypeID("null"), new File(filePath));
    desc.putEnumerated(charIDToTypeID("FTcs"), charIDToTypeID("QCSt"), charIDToTypeID("Qcsa"));
    executeAction(charIDToTypeID("Plc "), desc, DialogModes.NO);
}}

function createClippingMask() {{
    var desc = new ActionDescriptor();
    var ref = new ActionReference();
    ref.putEnumerated(charIDToTypeID("Lyr "), charIDToTypeID("Ordn"), charIDToTypeID("Trgt"));
    desc.putReference(charIDToTypeID("null"), ref);
    executeAction(charIDToTypeID("GrpL"), desc, DialogModes.NO);
}}

try {{
    var doc = app.documents.add({W}, {H}, {eff_dpi}, "JARVIS_Pro_Album_{sheet_size}", NewDocumentMode.RGB, DocumentFill.TRANSPARENT);

    // 1. Background Fill Layer
    var bgLayer = doc.artLayers.add();
    bgLayer.name = "Studio_Background";
    doc.selection.selectAll();
    doc.selection.fill(makeColor({bg_rgb[0]}, {bg_rgb[1]}, {bg_rgb[2]}));
    doc.selection.deselect();

    // Center-fold guide for print alignment
    doc.guides.add(Direction.VERTICAL, {W // 2});

    // 2. Create Editable Frame Masks + Clipped Smart Object Photos
    var items = [
        {slots_js}
    ];
    var borderCol = makeColor({acc_rgb[0]}, {acc_rgb[1]}, {acc_rgb[2]});

    for (var i = 0; i < items.length; i++) {{
        var it = items[i];
        var grp = doc.layerSets.add();
        grp.name = "Photo_Slot_" + (i + 1);

        var frameLyr = grp.artLayers.add();
        frameLyr.name = "Frame_Mask_" + (i + 1);
        doc.activeLayer = frameLyr;
        doc.selection.select([[it.x, it.y], [it.x + it.w, it.y], [it.x + it.w, it.y + it.h], [it.x, it.y + it.h]]);
        doc.selection.fill(makeColor(255, 255, 255));
        doc.selection.stroke(borderCol, {max(2, int(3 * scale_f))}, StrokeLocation.OUTSIDE);
        doc.selection.deselect();

        placePhotoFile(it.path);
        var placed = doc.activeLayer;
        placed.name = "Photo_" + (i + 1);
        var pb = placed.bounds;
        var pw = pb[2].as("px") - pb[0].as("px");
        var ph = pb[3].as("px") - pb[1].as("px");
        if (pw > 0 && ph > 0) {{
            var scale = Math.max(it.w / pw, it.h / ph) * 100.5;
            placed.resize(scale, scale, AnchorPosition.MIDDLECENTER);
            var nb = placed.bounds;
            var ncx = (nb[0].as("px") + nb[2].as("px")) / 2.0;
            var ncy = (nb[1].as("px") + nb[3].as("px")) / 2.0;
            placed.translate((it.x + it.w / 2.0) - ncx, (it.y + it.h / 2.0) - ncy);
        }}
        createClippingMask();
    }}

    // 3. Editable Title & Subtitle Text Layers
    var titleText = "{title_esc}";
    if (titleText.length > 0) {{
        var tLyr = doc.artLayers.add();
        tLyr.kind = LayerKind.TEXT;
        tLyr.name = "Album_Title";
        tLyr.textItem.contents = titleText;
        tLyr.textItem.size = {int(38 * scale_f)};
        tLyr.textItem.color = makeColor({txt_rgb[0]}, {txt_rgb[1]}, {txt_rgb[2]});
        tLyr.textItem.justification = Justification.CENTER;
        tLyr.textItem.position = [{W // 2}, {pad + int(24 * scale_f)}];
    }}
    var subText = "{sub_esc}";
    if (subText.length > 0) {{
        var sLyr = doc.artLayers.add();
        sLyr.kind = LayerKind.TEXT;
        sLyr.name = "Album_Subtitle";
        sLyr.textItem.contents = subText;
        sLyr.textItem.size = {int(20 * scale_f)};
        sLyr.textItem.color = borderCol;
        sLyr.textItem.justification = Justification.CENTER;
        sLyr.textItem.position = [{W // 2}, {pad + int(56 * scale_f)}];
    }}

    // 4. Save Editable Layered PSD + Print-Ready JPG
    var psdOpts = new PhotoshopSaveOptions();
    psdOpts.layers = true;
    psdOpts.embedColorProfile = true;
    doc.saveAs(new File("{out_psd_esc}"), psdOpts, true, Extension.LOWERCASE);

    var jpgOpts = new JPEGSaveOptions();
    jpgOpts.quality = 12;
    jpgOpts.embedColorProfile = true;
    doc.saveAs(new File("{out_jpg_esc}"), jpgOpts, true, Extension.LOWERCASE);
}} finally {{
    app.preferences.rulerUnits = origUnits;
    app.displayDialogs = DialogModes.ALL;
}}
"""

    def create_pro_layered_psd_in_photoshop(
        self,
        image_paths: list[Path | str],
        sheet_size: str = "12x36",
        theme: str = "royal_gold",
        layout_style: str = "auto_pro",
        title: str = "",
        subtitle: str = "",
        dpi: int = 300,
        launch_photoshop: bool = True,
    ) -> PhotoEditResult:
        """Generate & launch a Photoshop ExtendScript (.jsx) that builds a brand-new, fully layered 300 DPI
        editable album PSD (no external PSD template required) with Smart Objects & clipping masks."""
        valid_imgs = [Path(p).expanduser() for p in image_paths if Path(p).expanduser().exists()]
        if not valid_imgs:
            return PhotoEditResult(ok=False, message="Select at least one photo to build a layered Photoshop album sheet.")

        album_dir = self.output_dir.parent / "albums"
        album_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_psd = album_dir / f"pro_layered_{sheet_size}_{theme}_{stamp}.psd"
        out_jpg = album_dir / f"pro_layered_{sheet_size}_{theme}_{stamp}.jpg"
        jsx_path = album_dir / f"pro_layered_{sheet_size}_{theme}_{stamp}.jsx"

        jsx_code = self.build_pro_layered_album_jsx(
            valid_imgs,
            out_psd,
            out_jpg,
            sheet_size=sheet_size,
            theme=theme,
            layout_style=layout_style,
            title=title,
            subtitle=subtitle,
            dpi=dpi,
        )
        jsx_path.write_text(jsx_code, encoding="utf-8")

        if launch_photoshop and os.name == "nt":
            ps_exe = self._find_photoshop_exe()
            if ps_exe is not None:
                try:
                    subprocess.Popen([str(ps_exe), str(jsx_path)])
                    return PhotoEditResult(
                        ok=True,
                        message=(
                            f"Launched Adobe Photoshop to build a fully layered {sheet_size} ({dpi} DPI) Pro Album PSD "
                            f"with {len(valid_imgs[:8])} Smart Object photo(s). Saving to {out_psd} and {out_jpg}."
                        ),
                        output_path=out_psd,
                    )
                except Exception as exc:
                    return PhotoEditResult(
                        ok=False,
                        message=f"Generated layered Photoshop script at {jsx_path}, but failed to launch Photoshop: {exc}",
                        output_path=jsx_path,
                    )
        return PhotoEditResult(
            ok=True,
            message=(
                f"Generated Pro Layered Photoshop Album script at {jsx_path} ({sheet_size} @ {dpi} DPI). "
                "In Adobe Photoshop, run File -> Scripts -> Browse and select this .jsx file."
            ),
            output_path=jsx_path,
        )
