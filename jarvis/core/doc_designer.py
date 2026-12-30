"""Professional WPS Office / Microsoft Word (.docx) Documentation Builder for J.A.R.V.I.S.

Generates executive-quality .docx documents compatible with WPS Writer and Microsoft Word:
- Styled title banner & document metadata table
- Clean Heading 1 / Heading 2 typography hierarchy
- Executive summary callout box
- Structured data tables with colored header rows and alternating row shading
- Formatted bullet points and page footer
- Opens automatically in WPS Office (wps.exe) or the default .docx application.
"""

from __future__ import annotations

import json
import os
import tempfile
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from jarvis.core.ai_brain import AIBrain


@dataclass
class DocResult:
    ok: bool
    message: str
    output_path: Optional[Path] = None


def _slugify(text: str, fallback: str = "document") -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text.lower()).strip("_")
    return (slug[:34] or fallback) + "_" + datetime.now().strftime("%H%M%S")



def _parse_resilient_json(raw: str) -> dict[str, Any]:
    """Parse LLM JSON output resiliently, repairing trailing commas, fences, smart quotes, and truncation."""
    text = (raw or "").strip()
    m = re.search(r"```(?:json)?\s*\n([\s\S]*?)```", text, re.IGNORECASE)
    if m:
        text = m.group(1).strip()
    else:
        first = text.find("{")
        last = text.rfind("}")
        if first != -1 and last > first:
            text = text[first : last + 1]
    # Normalize smart double quotes & strip trailing commas before } or ]
    repaired = text.replace("\u201c", '"').replace("\u201d", '"')
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    try:
        data = json.loads(repaired, strict=False)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    # Truncated JSON recovery: salvage complete objects inside the top-level slides/sections array
    arr_key = "slides" if '"slides"' in repaired else ("sections" if '"sections"' in repaired else "")
    if arr_key:
        arr_pos = repaired.find(f'"{arr_key}"')
        lb = repaired.find("[", arr_pos)
        if lb != -1:
            decoder = json.JSONDecoder(strict=False)
            items: list[dict[str, Any]] = []
            idx = lb + 1
            n = len(repaired)
            while idx < n:
                while idx < n and repaired[idx] in " \t\r\n,":
                    idx += 1
                if idx >= n or repaired[idx] == "]":
                    break
                if repaired[idx] != "{":
                    break
                try:
                    obj, end_idx = decoder.raw_decode(repaired, idx)
                    if isinstance(obj, dict):
                        items.append(obj)
                    idx = end_idx
                except json.JSONDecodeError:
                    break
            if items:
                title_m = re.search(r'"title"\s*:\s*"([^"]+)"', repaired[:arr_pos])
                sub_m = re.search(r'"subtitle"\s*:\s*"([^"]+)"', repaired[:arr_pos])
                return {
                    "title": title_m.group(1) if title_m else "Presentation",
                    "subtitle": sub_m.group(1) if sub_m else "",
                    arr_key: items,
                }
    # Final attempt raising the original JSONDecodeError cleanly
    return json.loads(repaired, strict=False)


def _extract_json(raw: str) -> dict[str, Any]:
    return _parse_resilient_json(raw)


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    from docx.oxml import OxmlElement  # type: ignore
    from docx.oxml.ns import qn  # type: ignore

    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex.lstrip("#"))
    tc_pr.append(shd)


def _set_cell_margins(cell: Any, top: int = 100, bottom: int = 100, left: int = 140, right: int = 140) -> None:
    from docx.oxml import OxmlElement  # type: ignore
    from docx.oxml.ns import qn  # type: ignore

    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


class ProfessionalDocDesigner:
    """Generates polished WPS Writer / MS Word (.docx) documentation."""

    def __init__(self, brain: AIBrain, output_dir: Optional[Path] = None) -> None:
        self.brain = brain
        if output_dir is not None:
            self.output_dir = Path(output_dir)
        else:
            desktop = Path.home() / "Desktop"
            self.output_dir = (desktop if desktop.exists() else Path.home()) / "Jarvis_Creations" / "documents"
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.output_dir = Path(tempfile.gettempdir()) / "Jarvis_Creations" / "documents"
            self.output_dir.mkdir(parents=True, exist_ok=True)

    def build_document(self, topic: str, auto_open: bool = True) -> DocResult:
        try:
            from docx import Document  # type: ignore
            from docx.enum.text import WD_ALIGN_PARAGRAPH  # type: ignore
            from docx.shared import Inches, Pt, RGBColor  # type: ignore
        except ImportError:
            return DocResult(
                ok=False,
                message="The 'python-docx' library is not installed. Run `setup_windows11.bat` or `pip install python-docx`.",
            )

        prompt = (
            f"You are a senior technical writer creating a professional, executive-ready document on: {topic}.\n"
            "Return ONLY valid JSON matching this schema:\n"
            '{"title": "Formal Document Title", "subtitle": "Executive subtitle", '
            '"category": "TECHNICAL BRIEF", '
            '"executive_summary": "2-3 crisp sentences summarizing the document.", '
            '"sections": ['
            '{"heading": "1. Section Heading", "paragraphs": ["Detailed paragraph 1."], "bullets": ["Key point 1", "Key point 2", "Key point 3"]}'
            '], '
            '"table": {"title": "Key Comparison / Metrics", "headers": ["Dimension", "Details", "Impact"], "rows": [["Item 1", "Description", "High"], ["Item 2", "Description", "Medium"]]}}'
        )
        try:
            raw_json, _ = self.brain.generate_reply(prompt, long_output=True)
            data = _extract_json(raw_json)
            if not isinstance(data.get("sections"), list) or not data["sections"]:
                raise ValueError("Missing document sections")
        except Exception as exc:
            return DocResult(
                ok=False,
                message=f"Document generation requires an active AI provider in Settings ({exc}).",
            )

        doc = Document()
        for sec in doc.sections:
            sec.top_margin = Inches(0.85)
            sec.bottom_margin = Inches(0.85)
            sec.left_margin = Inches(0.9)
            sec.right_margin = Inches(0.9)

        navy = RGBColor(15, 23, 42)
        cobalt = RGBColor(37, 99, 235)
        slate = RGBColor(71, 85, 105)
        body_col = RGBColor(30, 41, 59)

        # Base Normal style
        normal_style = doc.styles["Normal"]
        normal_style.font.name = "Calibri"
        normal_style.font.size = Pt(11)
        normal_style.font.color.rgb = body_col

        # Category Kicker
        kicker_p = doc.add_paragraph()
        kr = kicker_p.add_run(str(data.get("category") or "PROFESSIONAL DOCUMENTATION").upper())
        kr.font.size = Pt(9.5)
        kr.font.bold = True
        kr.font.color.rgb = cobalt

        # Document Title & Subtitle
        title_p = doc.add_paragraph()
        title_p.paragraph_format.space_after = Pt(4)
        tr = title_p.add_run(str(data.get("title") or topic.title()))
        tr.font.size = Pt(24)
        tr.font.bold = True
        tr.font.color.rgb = navy

        sub_p = doc.add_paragraph()
        sub_p.paragraph_format.space_after = Pt(14)
        sr = sub_p.add_run(
            f"{data.get('subtitle', '')}   |   Prepared by J.A.R.V.I.S. • {datetime.now().strftime('%B %d, %Y')}"
        )
        sr.font.size = Pt(10.5)
        sr.font.color.rgb = slate

        # Executive Summary Callout Box (1x1 styled table)
        exec_sum = str(data.get("executive_summary") or "").strip()
        if exec_sum:
            callout = doc.add_table(rows=1, cols=1)
            cell = callout.cell(0, 0)
            _set_cell_shading(cell, "EFF6FF")
            _set_cell_margins(cell, top=140, bottom=140, left=180, right=180)
            cp = cell.paragraphs[0]
            cp.paragraph_format.space_after = Pt(4)
            clbl = cp.add_run("EXECUTIVE SUMMARY\n")
            clbl.font.size = Pt(9.5)
            clbl.font.bold = True
            clbl.font.color.rgb = cobalt
            cbody = cp.add_run(exec_sum)
            cbody.font.size = Pt(10.5)
            cbody.font.color.rgb = navy
            doc.add_paragraph().paragraph_format.space_after = Pt(6)

        # Body Sections
        for sec_data in data["sections"]:
            hp = doc.add_paragraph()
            hp.paragraph_format.space_before = Pt(12)
            hp.paragraph_format.space_after = Pt(4)
            hp.paragraph_format.keep_with_next = True
            hr = hp.add_run(str(sec_data.get("heading") or "Section"))
            hr.font.size = Pt(14.5)
            hr.font.bold = True
            hr.font.color.rgb = navy

            for para_txt in sec_data.get("paragraphs") or []:
                p = doc.add_paragraph(str(para_txt))
                p.paragraph_format.space_after = Pt(6)
                p.paragraph_format.line_spacing = 1.15

            for b_txt in sec_data.get("bullets") or []:
                bp = doc.add_paragraph(style="List Bullet")
                bp.paragraph_format.space_after = Pt(3)
                bp.add_run(str(b_txt))

        # Structured Table (if provided)
        tbl_data = data.get("table")
        if isinstance(tbl_data, dict) and tbl_data.get("headers") and tbl_data.get("rows"):
            headers = [str(h) for h in tbl_data["headers"]][:5]
            rows = tbl_data["rows"][:8]
            thp = doc.add_paragraph()
            thp.paragraph_format.space_before = Pt(12)
            thp.paragraph_format.space_after = Pt(4)
            thr = thp.add_run(str(tbl_data.get("title") or "Summary Matrix"))
            thr.font.size = Pt(13)
            thr.font.bold = True
            thr.font.color.rgb = navy

            table = doc.add_table(rows=1 + len(rows), cols=len(headers))
            table.style = "Table Grid"
            for ci, h_text in enumerate(headers):
                c = table.rows[0].cells[ci]
                _set_cell_shading(c, "1E3A8A")
                _set_cell_margins(c)
                r = c.paragraphs[0].add_run(h_text)
                r.font.bold = True
                r.font.size = Pt(10)
                r.font.color.rgb = RGBColor(255, 255, 255)

            for ri, row_vals in enumerate(rows, start=1):
                bg = "F8FAFC" if ri % 2 == 0 else "FFFFFF"
                for ci in range(len(headers)):
                    val = str(row_vals[ci]) if ci < len(row_vals) else ""
                    c = table.rows[ri].cells[ci]
                    _set_cell_shading(c, bg)
                    _set_cell_margins(c)
                    r = c.paragraphs[0].add_run(val)
                    r.font.size = Pt(10)
                    r.font.color.rgb = body_col

        # Footer
        footer_p = doc.sections[0].footer.paragraphs[0]
        footer_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        fr = footer_p.add_run(f"{data.get('title', topic)}  •  Generated by J.A.R.V.I.S.")
        fr.font.size = Pt(8.5)
        fr.font.color.rgb = slate

        out_file = self.output_dir / f"{_slugify(topic, 'document')}.docx"
        doc.save(str(out_file))

        if auto_open and os.name == "nt":
            self._open_in_wps_or_default(out_file)

        return DocResult(
            ok=True,
            message=f"Professional document created and saved to {out_file}, sir. Opening in WPS Office / Word.",
            output_path=out_file,
        )

    @staticmethod
    def _open_in_wps_or_default(file_path: Path) -> None:
        wps_exe = shutil.which("wps.exe") or shutil.which("wps")
        if wps_exe:
            try:
                subprocess.Popen([wps_exe, str(file_path)], shell=False)
                return
            except Exception:
                pass
        try:
            os.startfile(str(file_path))  # type: ignore[attr-defined]
        except Exception:
            pass
