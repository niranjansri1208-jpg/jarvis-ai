"""Executive-Grade Microsoft PowerPoint (.pptx) Designer for J.A.R.V.I.S.

Produces consulting/keynote-quality 16:9 widescreen decks with:
- Dark bookend Cover & Closing slides + crisp light editorial interior slides (or dark tech theme)
- 6 varied professional layouts (Cover, KPI Metric Cards, Image + Numbered Insight Cards,
  Connected Horizontal Timeline, Two-Column Comparison, Executive Summary / Closing)
- Native Pillow aspect-ratio-preserving photos from Wikimedia/Wikipedia (zero stretching)
- Subtle bottom progress bar, section kickers, clean typography hierarchy, and anti-overlap padding
"""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from pptx import Presentation  # type: ignore
from pptx.dml.color import RGBColor  # type: ignore
from pptx.enum.shapes import MSO_SHAPE  # type: ignore
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
from pptx.util import Inches, Pt  # type: ignore


# Curated agency-grade palettes (dark bookends + crisp light editorial interiors)
EXECUTIVE_PALETTES: list[dict[str, str]] = [
    {
        "name": "Executive Navy & Cobalt",
        "dark_bg": "#0B132B",
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "border": "#E2E8F0",
        "accent": "#2563EB",
        "accent2": "#0EA5E9",
        "text": "#0F172A",
        "muted": "#64748B",
        "on_dark": "#F8FAFC",
        "on_dark_muted": "#94A3B8",
    },
    {
        "name": "Editorial Terracotta & Ivory",
        "dark_bg": "#1C1917",
        "bg": "#FAF7F2",
        "surface": "#FFFFFF",
        "border": "#E7E5E4",
        "accent": "#C2410C",
        "accent2": "#D97706",
        "text": "#1C1917",
        "muted": "#57534E",
        "on_dark": "#FAFAF9",
        "on_dark_muted": "#A8A29E",
    },
    {
        "name": "Botanical Emerald & Sage",
        "dark_bg": "#062C22",
        "bg": "#F3FAF7",
        "surface": "#FFFFFF",
        "border": "#D1FAE5",
        "accent": "#059669",
        "accent2": "#0D9488",
        "text": "#064E3B",
        "muted": "#475569",
        "on_dark": "#ECFDF5",
        "on_dark_muted": "#A7F3D0",
    },
    {
        "name": "Royal Indigo & Magenta",
        "dark_bg": "#1E1B4B",
        "bg": "#FAF5FF",
        "surface": "#FFFFFF",
        "border": "#E9D5FF",
        "accent": "#7C3AED",
        "accent2": "#DB2777",
        "text": "#1E1B4B",
        "muted": "#6B7280",
        "on_dark": "#F5F3FF",
        "on_dark_muted": "#C4B5FD",
    },
    {
        "name": "Obsidian & Amber Gold",
        "dark_bg": "#111827",
        "bg": "#F9FAFB",
        "surface": "#FFFFFF",
        "border": "#E5E7EB",
        "accent": "#B45309",
        "accent2": "#F59E0B",
        "text": "#111827",
        "muted": "#4B5563",
        "on_dark": "#F9FAFB",
        "on_dark_muted": "#9CA3AF",
    },
]


def _rgb(hex_str: str, fallback: str = "#2563EB") -> RGBColor:
    raw = str(hex_str or fallback).strip().lstrip("#")
    if len(raw) != 6 or not all(c in "0123456789abcdefABCDEF" for c in raw):
        raw = fallback.lstrip("#")
    return RGBColor(int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _set_bg(slide: Any, color: RGBColor) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = color


def _add_rect(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    fill_color: RGBColor,
    border_color: Optional[RGBColor] = None,
    rounded: bool = False,
    border_pt: float = 1.0,
) -> Any:
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    sh = slide.shapes.add_shape(shape_type, Inches(left), Inches(top), Inches(width), Inches(height))
    sh.fill.solid()
    sh.fill.fore_color.rgb = fill_color
    if rounded and sh.adjustments:
        sh.adjustments[0] = 0.06  # Subtle modern corner radius, never bloated
    if border_color is not None:
        sh.line.color.rgb = border_color
        sh.line.width = Pt(border_pt)
    else:
        sh.line.fill.background()
    return sh


def _add_textbox(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    font_size: int = 15,
    color: RGBColor = RGBColor(15, 23, 42),
    bold: bool = False,
    font_name: str = "Segoe UI",
    align: Any = PP_ALIGN.LEFT,
    valign: Any = MSO_ANCHOR.TOP,
) -> Any:
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    p = tf.paragraphs[0]
    p.alignment = align
    p.text = text
    p.font.name = font_name
    p.font.size = Pt(font_size)
    p.font.bold = bold
    p.font.color.rgb = color
    return tb


def _add_fitted_picture(
    slide: Any, img_bytes: bytes, left: float, top: float, max_w: float, max_h: float
) -> bool:
    """Embed an image cleanly preserving native aspect ratio inside its frame."""
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(img_bytes)) as im:
            iw, ih = im.size
            if iw <= 0 or ih <= 0:
                return False
            buf = io.BytesIO()
            im.convert("RGB").save(buf, format="PNG")
            buf.seek(0)

        ratio = min(max_w / iw, max_h / ih)
        w_in = iw * ratio
        h_in = ih * ratio
        x_in = left + (max_w - w_in) / 2.0
        y_in = top + (max_h - h_in) / 2.0
        slide.shapes.add_picture(buf, Inches(x_in), Inches(y_in), width=Inches(w_in), height=Inches(h_in))
        return True
    except Exception:
        return False


class ProfessionalDeckDesigner:
    """Renders structured JSON outlines into executive-grade widescreen PowerPoint (.pptx) files."""

    def __init__(self) -> None:
        self.last_design_manifest: dict[str, Any] = {}

    def build_pptx(
        self,
        deck_data: dict[str, Any],
        topic: str,
        output_path: Path,
        image_fetcher: Optional[Callable[[str], Optional[bytes]]] = None,
    ) -> int:
        base_pal = EXECUTIVE_PALETTES[abs(hash(topic.lower())) % len(EXECUTIVE_PALETTES)]
        user_pal = deck_data.get("palette") if isinstance(deck_data.get("palette"), dict) else {}

        dark_bg = _rgb(user_pal.get("dark_bg", ""), base_pal["dark_bg"])
        bg = _rgb(user_pal.get("bg", ""), base_pal["bg"])
        surface = _rgb(user_pal.get("surface", ""), base_pal["surface"])
        border = _rgb(user_pal.get("border", ""), base_pal["border"])
        accent = _rgb(user_pal.get("accent", ""), base_pal["accent"])
        accent2 = _rgb(user_pal.get("accent2", ""), base_pal["accent2"])
        text_col = _rgb(user_pal.get("text", ""), base_pal["text"])
        muted_col = _rgb(user_pal.get("muted", ""), base_pal["muted"])
        on_dark = _rgb(user_pal.get("on_dark", ""), base_pal["on_dark"])
        on_dark_muted = _rgb(user_pal.get("on_dark_muted", ""), base_pal["on_dark_muted"])

        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        blank = prs.slide_layouts[6]

        deck_title = str(deck_data.get("title") or topic.title()).strip()
        deck_subtitle = str(
            deck_data.get("subtitle") or f"Executive Overview  •  {datetime.now().strftime('%B %Y')}"
        ).strip()
        slides_list: list[dict[str, Any]] = deck_data.get("slides") or []
        total_slides = len(slides_list) + 2  # Cover + content + Closing bookend

        # ── SLIDE 1: DARK BOOKEND EXECUTIVE COVER ─────────────────────────
        cover = prs.slides.add_slide(blank)
        _set_bg(cover, dark_bg)

        # Left vertical architectural accent strip + top hairline
        _add_rect(cover, 0.0, 0.0, 0.24, 7.5, accent)
        _add_rect(cover, 0.24, 0.0, 0.06, 7.5, accent2)
        _add_rect(cover, 0.85, 6.55, 11.6, 0.02, RGBColor(51, 65, 85))

        # Category Kicker Pill
        pill = _add_rect(cover, 0.9, 1.35, 2.7, 0.38, accent, rounded=True)
        ptf = pill.text_frame
        ptf.vertical_anchor = MSO_ANCHOR.MIDDLE
        pp = ptf.paragraphs[0]
        pp.alignment = PP_ALIGN.CENTER
        pp.text = str(deck_data.get("kicker") or "EXECUTIVE BRIEFING").upper()[:24]
        pp.font.name = "Segoe UI"
        pp.font.size = Pt(10)
        pp.font.bold = True
        pp.font.color.rgb = RGBColor(255, 255, 255)

        cover_img = image_fetcher(str(deck_data.get("cover_image_query") or topic)) if image_fetcher else None
        title_w = 7.1 if cover_img else 11.2

        _add_textbox(cover, 0.9, 2.0, title_w, 2.1, deck_title, font_size=42, color=on_dark, bold=True, font_name="Georgia")
        _add_textbox(cover, 0.9, 4.2, title_w - 0.2, 1.2, deck_subtitle, font_size=18, color=on_dark_muted)
        _add_textbox(
            cover, 0.9, 6.72, 11.0, 0.4,
            f"J.A.R.V.I.S. EXECUTIVE DECK   |   {datetime.now().strftime('%B %d, %Y').upper()}",
            font_size=10, color=on_dark_muted, bold=True,
        )

        if cover_img:
            # Framed hero card on right
            _add_rect(cover, 8.35, 1.15, 4.35, 4.95, RGBColor(20, 30, 52), border_color=accent2, rounded=True, border_pt=1.5)
            _add_fitted_picture(cover, cover_img, 8.5, 1.3, 4.05, 4.65)

        # ── CONTENT SLIDES (VARIED AGENCY LAYOUTS) ────────────────────────
        layout_cycle = ["kpi_cards", "image_right", "process_timeline", "two_column", "image_left"]

        def _draw_chrome(slide: Any, s_idx: int, kicker: str, heading: str) -> None:
            _set_bg(slide, bg)
            # Top slim accent bar
            _add_rect(slide, 0.0, 0.0, 13.333, 0.08, accent)
            # Kicker + Action Title
            _add_textbox(slide, 0.72, 0.34, 8.0, 0.3, kicker.upper()[:38], font_size=10, color=accent, bold=True)
            _add_textbox(slide, 0.72, 0.62, 11.8, 0.75, heading, font_size=26, color=text_col, bold=True, font_name="Georgia")
            _add_rect(slide, 0.72, 1.40, 11.88, 0.02, border)

            # Footer + Progress Bar
            _add_rect(slide, 0.72, 7.05, 11.88, 0.04, border)
            prog_w = 11.88 * ((s_idx + 1) / max(1, total_slides))
            _add_rect(slide, 0.72, 7.05, prog_w, 0.04, accent)
            _add_textbox(slide, 0.72, 7.12, 8.5, 0.28, deck_title.upper()[:60], font_size=9, color=muted_col, bold=True)
            _add_textbox(
                slide, 10.6, 7.12, 2.0, 0.28, f"{s_idx + 1:02d} / {total_slides:02d}",
                font_size=9, color=muted_col, bold=True, align=PP_ALIGN.RIGHT,
            )

        for idx, sdata in enumerate(slides_list, start=1):
            slide = prs.slides.add_slide(blank)
            heading = str(sdata.get("heading") or f"Key Pillar {idx}").strip()
            kicker = str(sdata.get("kicker") or f"SECTION {idx:02d}").strip()
            bullets = [str(b).strip() for b in (sdata.get("bullets") or []) if str(b).strip()][:6]
            layout = str(sdata.get("layout") or layout_cycle[(idx - 1) % len(layout_cycle)]).lower()
            _draw_chrome(slide, idx, kicker, heading)

            # LAYOUT 0: Structured Data Table Slide (for Markdown tables / schedules)
            tbl = sdata.get("table")
            if isinstance(tbl, dict) and tbl.get("headers") and tbl.get("rows"):
                headers = [str(h) for h in tbl["headers"]][:6]
                rows = tbl["rows"][:8]
                n_cols = len(headers)
                n_rows = 1 + len(rows)
                tbl_h = min(3.75, 0.56 * n_rows)
                t_shape = slide.shapes.add_table(n_rows, n_cols, Inches(0.85), Inches(1.75), Inches(11.6), Inches(tbl_h))
                table = t_shape.table
                for ci, h_txt in enumerate(headers):
                    cell = table.cell(0, ci)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = dark_bg
                    p0 = cell.text_frame.paragraphs[0]
                    p0.text = h_txt
                    p0.alignment = PP_ALIGN.CENTER
                    p0.font.name = "Segoe UI"
                    p0.font.size = Pt(14)
                    p0.font.bold = True
                    p0.font.color.rgb = RGBColor(255, 255, 255)
                for ri, rvals in enumerate(rows, start=1):
                    row_bg = surface if ri % 2 == 1 else bg
                    for ci in range(n_cols):
                        cell = table.cell(ri, ci)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = row_bg
                        p1 = cell.text_frame.paragraphs[0]
                        p1.text = str(rvals[ci]) if ci < len(rvals) else ""
                        p1.alignment = PP_ALIGN.CENTER
                        p1.font.name = "Segoe UI"
                        p1.font.size = Pt(14)
                        p1.font.color.rgb = text_col
                if bullets:
                    note_y = 1.95 + tbl_h
                    _add_rect(slide, 0.85, note_y, 11.6, max(0.95, 6.75 - note_y), surface, border_color=border, rounded=True)
                    _add_rect(slide, 0.85, note_y, 0.12, max(0.95, 6.75 - note_y), accent)
                    _add_textbox(slide, 1.15, note_y + 0.14, 11.0, max(0.7, 6.5 - note_y), "  •  ".join(bullets[:3]), font_size=14, color=text_col)
                continue

            # LAYOUT A: KPI Metric Cards (3 or 4 bold stat cards + synthesis strip)
            kpis = sdata.get("kpis") if isinstance(sdata.get("kpis"), list) else []
            if layout == "kpi_cards" and len(kpis) >= 2:
                kpis = kpis[:4]
                n = len(kpis)
                gap = 0.28
                card_w = (11.88 - gap * (n - 1)) / n
                for ki, kpi in enumerate(kpis):
                    cx = 0.72 + ki * (card_w + gap)
                    _add_rect(slide, cx, 1.72, card_w, 3.05, surface, border_color=border, rounded=True)
                    _add_rect(slide, cx, 1.72, card_w, 0.10, accent if ki % 2 == 0 else accent2)
                    val = str(kpi.get("value") or f"0{ki+1}")[:14]
                    lbl = str(kpi.get("label") or "Key Metric")[:36]
                    sub = str(kpi.get("detail") or "")[:95]
                    _add_textbox(slide, cx + 0.22, 2.05, card_w - 0.44, 0.9, val, font_size=34, color=accent if ki % 2 == 0 else accent2, bold=True)
                    _add_textbox(slide, cx + 0.22, 3.02, card_w - 0.44, 0.5, lbl, font_size=14, color=text_col, bold=True)
                    _add_textbox(slide, cx + 0.22, 3.55, card_w - 0.44, 1.05, sub, font_size=12, color=muted_col)

                # Bottom takeaway bar
                takeaway = str(sdata.get("takeaway") or (bullets[0] if bullets else heading))
                _add_rect(slide, 0.72, 5.15, 11.88, 1.55, surface, border_color=border, rounded=True)
                _add_rect(slide, 0.72, 5.15, 0.12, 1.55, accent)
                _add_textbox(slide, 1.05, 5.32, 11.2, 0.3, "KEY TAKEAWAY", font_size=10, color=accent, bold=True)
                _add_textbox(slide, 1.05, 5.65, 11.2, 0.9, takeaway, font_size=15, color=text_col)
                continue

            # LAYOUT B: Horizontal Connected Process / Timeline Nodes
            if layout == "process_timeline" and len(bullets) >= 3:
                steps = bullets[:4]
                n = len(steps)
                gap = 0.28
                col_w = (11.88 - gap * (n - 1)) / n
                # Connecting horizontal rail
                _add_rect(slide, 1.4, 2.52, 10.5, 0.05, accent2)
                for si, step_text in enumerate(steps):
                    sx = 0.72 + si * (col_w + gap)
                    # Circular numbered node
                    node = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(sx + col_w / 2 - 0.36), Inches(2.18), Inches(0.72), Inches(0.72))
                    node.fill.solid()
                    node.fill.fore_color.rgb = accent if si % 2 == 0 else accent2
                    node.line.fill.background()
                    ntf = node.text_frame
                    ntf.vertical_anchor = MSO_ANCHOR.MIDDLE
                    np = ntf.paragraphs[0]
                    np.alignment = PP_ALIGN.CENTER
                    np.text = f"0{si + 1}"
                    np.font.name = "Segoe UI"
                    np.font.size = Pt(16)
                    np.font.bold = True
                    np.font.color.rgb = RGBColor(255, 255, 255)

                    # Card beneath node
                    _add_rect(slide, sx, 3.22, col_w, 3.45, surface, border_color=border, rounded=True)
                    parts = step_text.split(":", 1)
                    stitle = parts[0].strip() if len(parts) == 2 else f"Phase {si + 1}"
                    sbody = parts[1].strip() if len(parts) == 2 else step_text
                    _add_textbox(slide, sx + 0.2, 3.42, col_w - 0.4, 0.65, stitle, font_size=15, color=text_col, bold=True)
                    _add_rect(slide, sx + 0.2, 4.12, 0.8, 0.04, accent)
                    _add_textbox(slide, sx + 0.2, 4.30, col_w - 0.4, 2.15, sbody, font_size=13, color=muted_col)
                continue

            # LAYOUT C: Two-Column Structured Comparison Cards
            if layout == "two_column" and len(bullets) >= 2:
                mid = (len(bullets) + 1) // 2
                col_titles = [
                    str(sdata.get("left_title") or "Core Drivers"),
                    str(sdata.get("right_title") or "Key Outcomes"),
                ]
                for ci, col_items in enumerate((bullets[:mid], bullets[mid:])):
                    cx = 0.72 + ci * 6.10
                    _add_rect(slide, cx, 1.72, 5.78, 4.98, surface, border_color=border, rounded=True)
                    hdr_col = accent if ci == 0 else accent2
                    _add_rect(slide, cx, 1.72, 5.78, 0.62, hdr_col)
                    _add_textbox(slide, cx + 0.24, 1.84, 5.3, 0.42, col_titles[ci], font_size=16, color=RGBColor(255, 255, 255), bold=True)

                    item_h = 3.85 / max(1, len(col_items))
                    for bi, btxt in enumerate(col_items):
                        iy = 2.55 + bi * item_h
                        _add_rect(slide, cx + 0.25, iy + 0.12, 0.12, 0.12, hdr_col, rounded=True)
                        _add_textbox(slide, cx + 0.50, iy, 5.05, item_h - 0.08, btxt, font_size=14, color=text_col)
                continue

            # LAYOUT D: Image Split (Alternating Left/Right) + Numbered Insight Cards
            img_q = str(sdata.get("image_query") or heading)
            slide_img = None
            if image_fetcher:
                slide_img = image_fetcher(img_q) or image_fetcher(f"{topic} {heading[:28]}") or image_fetcher(topic)
            if slide_img:
                img_left = layout == "image_left" or (idx % 2 == 0 and layout != "image_right")
                img_x = 0.72 if img_left else 7.65
                cards_x = 5.95 if img_left else 0.72
                cards_w = 6.65

                # Framed visual container
                _add_rect(slide, img_x, 1.72, 4.95, 4.98, surface, border_color=border, rounded=True)
                _add_fitted_picture(slide, slide_img, img_x + 0.15, 1.87, 4.65, 4.68)

                # Stacked numbered insight cards (clean executive design, not plain bullets!)
                shown = bullets[:4] or [heading]
                n = len(shown)
                gap = 0.18
                ch = (4.98 - gap * (n - 1)) / n
                for bi, btxt in enumerate(shown):
                    cy = 1.72 + bi * (ch + gap)
                    _add_rect(slide, cards_x, cy, cards_w, ch, surface, border_color=border, rounded=True)
                    _add_rect(slide, cards_x, cy, 0.10, ch, accent if bi % 2 == 0 else accent2)
                    _add_textbox(slide, cards_x + 0.24, cy + 0.12, 0.55, ch - 0.2, f"0{bi+1}", font_size=16, color=accent, bold=True, valign=MSO_ANCHOR.MIDDLE)
                    _add_textbox(slide, cards_x + 0.85, cy + 0.10, cards_w - 1.05, ch - 0.2, btxt, font_size=14, color=text_col, valign=MSO_ANCHOR.MIDDLE)
                continue

            # LAYOUT E (Fallback): Clean 2x2 Insight Grid Cards
            shown = bullets[:4] or [heading]
            for bi, btxt in enumerate(shown):
                col = bi % 2
                row = bi // 2
                gx = 0.72 + col * 6.08
                gy = 1.72 + row * 2.58
                _add_rect(slide, gx, gy, 5.80, 2.36, surface, border_color=border, rounded=True)
                _add_rect(slide, gx, gy, 0.10, 2.36, accent if bi % 2 == 0 else accent2)
                _add_textbox(slide, gx + 0.28, gy + 0.22, 0.8, 0.45, f"0{bi+1}", font_size=20, color=accent, bold=True)
                _add_textbox(slide, gx + 0.28, gy + 0.72, 5.25, 1.45, btxt, font_size=15, color=text_col)

        # ── FINAL SLIDE: DARK BOOKEND EXECUTIVE CLOSING ───────────────────
        closing = prs.slides.add_slide(blank)
        _set_bg(closing, dark_bg)
        _add_rect(closing, 0.0, 0.0, 0.24, 7.5, accent)
        _add_rect(closing, 0.24, 0.0, 0.06, 7.5, accent2)
        _add_rect(closing, 5.65, 2.55, 2.0, 0.06, accent2)

        closing_quote = str(deck_data.get("closing_takeaway") or f"Thank you for exploring {deck_title}.")
        _add_textbox(closing, 1.2, 2.95, 10.9, 1.3, "Thank You", font_size=46, color=on_dark, bold=True, font_name="Georgia", align=PP_ALIGN.CENTER)
        _add_textbox(closing, 1.5, 4.35, 10.3, 1.2, closing_quote, font_size=18, color=on_dark_muted, align=PP_ALIGN.CENTER)
        _add_textbox(
            closing, 1.5, 6.45, 10.3, 0.4,
            "CRAFTED BY J.A.R.V.I.S. PRESENTATION ENGINE",
            font_size=10, color=accent2, bold=True, align=PP_ALIGN.CENTER,
        )

        # Record exact grabbed theme colors, fonts, and slide text for Live PPT Studio
        resolved_colors = {
            k: str(user_pal.get(k) or base_pal[k])
            for k in ("dark_bg", "bg", "surface", "border", "accent", "accent2", "text", "muted", "on_dark", "on_dark_muted")
        }
        manifest_slides: list[dict[str, Any]] = [
            {
                "number": 1,
                "layout": "cover",
                "kicker": str(deck_data.get("kicker") or "EXECUTIVE BRIEFING").upper()[:24],
                "heading": deck_title,
                "subtitle": deck_subtitle,
                "bullets": [],
                "kpis": [],
                "takeaway": "",
                "bg_hex": resolved_colors["dark_bg"],
                "accent_hex": resolved_colors["accent"],
                "text_hex": resolved_colors["on_dark"],
            }
        ]
        for idx, s in enumerate(slides_list):
            lay = str(s.get("layout") or layout_cycle[idx % len(layout_cycle)]).strip().lower()
            manifest_slides.append(
                {
                    "number": idx + 2,
                    "layout": lay,
                    "kicker": str(s.get("kicker") or f"SECTION {idx + 1:02d}").upper(),
                    "heading": str(s.get("heading") or f"Key Insight {idx + 1}").strip(),
                    "subtitle": "",
                    "bullets": [str(b).strip() for b in (s.get("bullets") or []) if str(b).strip()],
                    "kpis": s.get("kpis") if isinstance(s.get("kpis"), list) else [],
                    "takeaway": str(s.get("takeaway") or "").strip(),
                    "bg_hex": resolved_colors["bg"],
                    "accent_hex": resolved_colors["accent"],
                    "text_hex": resolved_colors["text"],
                }
            )
        manifest_slides.append(
            {
                "number": total_slides,
                "layout": "closing",
                "kicker": "CLOSING SUMMARY",
                "heading": "Thank You",
                "subtitle": closing_quote,
                "bullets": [],
                "kpis": [],
                "takeaway": "",
                "bg_hex": resolved_colors["dark_bg"],
                "accent_hex": resolved_colors["accent2"],
                "text_hex": resolved_colors["on_dark"],
            }
        )
        pal_idx = abs(hash(topic.lower())) % len(EXECUTIVE_PALETTES)
        self.last_design_manifest = {
            "theme_name": str(base_pal.get("name") or "Executive Theme"),
            "palette_index": pal_idx,
            "topic": topic,
            "deck_data": dict(deck_data),
            "colors": resolved_colors,
            "fonts": [
                {"role": "Cover Title", "family": "Georgia", "size_pt": 42, "bold": True},
                {"role": "Slide Heading", "family": "Georgia", "size_pt": 24, "bold": True},
                {"role": "Body & Bullets", "family": "Segoe UI", "size_pt": 14, "bold": False},
                {"role": "Section Kicker", "family": "Segoe UI", "size_pt": 10, "bold": True},
            ],
            "slides": manifest_slides,
        }

        output_path.parent.mkdir(parents=True, exist_ok=True)
        prs.save(str(output_path))
        return len(prs.slides)
