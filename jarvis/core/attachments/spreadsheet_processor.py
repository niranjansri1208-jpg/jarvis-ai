"""Read-only spreadsheet processor for XLSX, XLS (if xlrd installed), and CSV files.

Never evaluates Excel macros or active scripts; extracts structured sheet summaries,
column headers, numeric statistics, and bounded Markdown preview tables.
"""

from __future__ import annotations

import csv
import io
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

ProgressCallback = Callable[[int], None]


class SpreadsheetProcessingError(RuntimeError):
    """Raised when spreadsheet parsing fails or is cancelled."""


@dataclass
class ExtractedSpreadsheet:
    summary_text: str
    sheet_names: list[str]
    total_rows: int
    total_columns: int
    truncated: bool = False
    metadata: dict[str, str] = field(default_factory=dict)


def _check_cancelled(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise SpreadsheetProcessingError("Spreadsheet processing cancelled by user.")


def _summarize_rows(sheet_name: str, rows: list[list[Any]], max_preview_rows: int, max_cols: int) -> tuple[str, int, int, bool]:
    total_rows = len(rows)
    total_cols = max((len(r) for r in rows), default=0)
    if total_rows == 0:
        return f"### Sheet: {sheet_name}\n(Empty sheet)", 0, 0, False

    capped_cols = min(total_cols, max_cols)
    headers = [str(c if c is not None else "").strip() or f"Col_{i+1}" for i, c in enumerate(rows[0][:capped_cols])]
    data_rows = rows[1:]

    # Compute lightweight numeric column statistics (min / max / mean) for analytical queries
    num_stats: list[str] = []
    for c_idx in range(capped_cols):
        vals: list[float] = []
        for r in data_rows[:2000]:
            if c_idx < len(r) and r[c_idx] is not None:
                raw_v = str(r[c_idx]).strip().replace(",", "")
                if raw_v:
                    try:
                        vals.append(float(raw_v))
                    except ValueError:
                        pass
        if len(vals) >= 2:
            num_stats.append(
                f"- {headers[c_idx]}: count={len(vals)}, min={min(vals):g}, max={max(vals):g}, avg={sum(vals)/len(vals):.2f}"
            )

    lines = [
        f"### Sheet: {sheet_name} ({total_rows} rows x {total_cols} cols)",
        "Headers: " + ", ".join(headers),
    ]
    if num_stats:
        lines.append("Numeric Summary:")
        lines.extend(num_stats[:12])

    preview_rows = rows[: max_preview_rows + 1]
    truncated = total_rows > (max_preview_rows + 1) or total_cols > max_cols
    lines.append("")
    lines.append("| " + " | ".join(h.replace("|", "/") for h in headers) + " |")
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for r in preview_rows[1:]:
        cells = [str(r[i] if (i < len(r) and r[i] is not None) else "").replace("\n", " ").replace("|", "/")[:80] for i in range(capped_cols)]
        lines.append("| " + " | ".join(cells) + " |")
    if truncated:
        lines.append(f"... (showing first {min(max_preview_rows, max(0, total_rows - 1))} data rows of {max(0, total_rows - 1)})")

    return "\n".join(lines), total_rows, total_cols, truncated


class SpreadsheetProcessor:
    """Safely parses XLSX, XLS (when xlrd is installed), and CSV files."""

    def __init__(self, max_preview_rows: int = 60, max_cols: int = 25, max_scan_rows: int = 5000) -> None:
        self.max_preview_rows = max_preview_rows
        self.max_cols = max_cols
        self.max_scan_rows = max_scan_rows

    def process(
        self,
        path: Path,
        extension: str,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> ExtractedSpreadsheet:
        ext = extension.lower()
        _check_cancelled(cancel_event)
        if progress_cb:
            progress_cb(15)

        if ext == ".csv":
            return self._process_csv(path, cancel_event, progress_cb)
        if ext == ".xlsx":
            return self._process_xlsx(path, cancel_event, progress_cb)
        if ext == ".xls":
            return self._process_xls(path, cancel_event, progress_cb)
        raise SpreadsheetProcessingError(f"Unsupported spreadsheet extension: {ext}")

    def _process_csv(
        self,
        path: Path,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedSpreadsheet:
        try:
            raw_bytes = path.read_bytes()
            text = None
            for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
                try:
                    text = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                text = raw_bytes.decode("utf-8", errors="replace")

            sample = text[:4096]
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
            except csv.Error:
                dialect = csv.excel

            rows: list[list[Any]] = []
            reader = csv.reader(io.StringIO(text), dialect)
            for idx, row in enumerate(reader):
                if idx % 200 == 0:
                    _check_cancelled(cancel_event)
                rows.append(row)
                if len(rows) >= self.max_scan_rows:
                    break

            summary, r_cnt, c_cnt, trunc = _summarize_rows(path.stem, rows, self.max_preview_rows, self.max_cols)
            if progress_cb:
                progress_cb(100)
            return ExtractedSpreadsheet(
                summary_text=summary,
                sheet_names=[path.stem],
                total_rows=r_cnt,
                total_columns=c_cnt,
                truncated=trunc or (len(rows) >= self.max_scan_rows),
                metadata={"format": "CSV", "rows": str(r_cnt), "columns": str(c_cnt)},
            )
        except SpreadsheetProcessingError:
            raise
        except Exception as exc:
            raise SpreadsheetProcessingError(f"Failed to read CSV '{path.name}': {exc}") from exc

    def _process_xlsx(
        self,
        path: Path,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedSpreadsheet:
        try:
            import openpyxl  # type: ignore
        except ImportError as exc:
            raise SpreadsheetProcessingError("XLSX extraction requires 'openpyxl' (`pip install openpyxl`).") from exc

        wb = None
        try:
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            sheets = list(wb.sheetnames)
            parts: list[str] = []
            total_r = 0
            max_c = 0
            any_trunc = False

            for s_idx, sname in enumerate(sheets[:10]):
                _check_cancelled(cancel_event)
                ws = wb[sname]
                rows: list[list[Any]] = []
                for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                    if r_idx % 200 == 0:
                        _check_cancelled(cancel_event)
                    rows.append(list(row))
                    if len(rows) >= self.max_scan_rows:
                        any_trunc = True
                        break
                txt, r_cnt, c_cnt, trunc = _summarize_rows(sname, rows, self.max_preview_rows, self.max_cols)
                parts.append(txt)
                total_r += r_cnt
                max_c = max(max_c, c_cnt)
                any_trunc = any_trunc or trunc
                if progress_cb and sheets:
                    progress_cb(min(95, 20 + int((s_idx + 1) / min(len(sheets), 10) * 75)))

            if progress_cb:
                progress_cb(100)
            return ExtractedSpreadsheet(
                summary_text="\n\n".join(parts),
                sheet_names=sheets,
                total_rows=total_r,
                total_columns=max_c,
                truncated=any_trunc or len(sheets) > 10,
                metadata={"format": "XLSX", "sheets": str(len(sheets)), "rows": str(total_r), "columns": str(max_c)},
            )
        except SpreadsheetProcessingError:
            raise
        except Exception as exc:
            raise SpreadsheetProcessingError(f"Failed to read XLSX '{path.name}': {exc}") from exc
        finally:
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass

    def _process_xls(
        self,
        path: Path,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedSpreadsheet:
        try:
            import xlrd  # type: ignore
        except ImportError as exc:
            raise SpreadsheetProcessingError("Legacy .xls extraction requires 'xlrd' (`pip install xlrd`).") from exc

        try:
            wb = xlrd.open_workbook(str(path))
            sheets = wb.sheet_names()
            parts: list[str] = []
            total_r = 0
            max_c = 0
            any_trunc = False

            for s_idx, sname in enumerate(sheets[:10]):
                _check_cancelled(cancel_event)
                sh = wb.sheet_by_name(sname)
                row_lim = min(sh.nrows, self.max_scan_rows)
                rows = [sh.row_values(r) for r in range(row_lim)]
                txt, r_cnt, c_cnt, trunc = _summarize_rows(sname, rows, self.max_preview_rows, self.max_cols)
                parts.append(txt)
                total_r += r_cnt
                max_c = max(max_c, c_cnt)
                any_trunc = any_trunc or trunc or (sh.nrows > self.max_scan_rows)
                if progress_cb and sheets:
                    progress_cb(min(95, 20 + int((s_idx + 1) / min(len(sheets), 10) * 75)))

            if progress_cb:
                progress_cb(100)
            return ExtractedSpreadsheet(
                summary_text="\n\n".join(parts),
                sheet_names=sheets,
                total_rows=total_r,
                total_columns=max_c,
                truncated=any_trunc or len(sheets) > 10,
                metadata={"format": "XLS", "sheets": str(len(sheets)), "rows": str(total_r), "columns": str(max_c)},
            )
        except SpreadsheetProcessingError:
            raise
        except Exception as exc:
            raise SpreadsheetProcessingError(f"Failed to read XLS '{path.name}': {exc}") from exc
