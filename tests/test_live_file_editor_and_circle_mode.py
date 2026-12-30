"""Tests for J.A.R.V.I.S. 2.6.0 — Universal File Open/Edit, Live Visual Editor & Circle Mode."""

from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.config import ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.command_router import CommandRouter
from jarvis.core.computer_control import ComputerController
from jarvis.core.personal_assistant import PersonalAssistant
from jarvis.database import JarvisDatabase
from tests.test_final_interaction_engine import _build_qt_shim


class TestLiveFileEditorAndCircleMode(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cfg = ConfigManager(data_dir=self.root / "data")
        self.db = JarvisDatabase(self.root / "jarvis.db")
        self.brain = AIBrain(self.cfg, self.db)
        self.controller = ComputerController()
        self.assistant = PersonalAssistant(self.db)
        self.router = CommandRouter(
            db=self.db,
            brain=self.brain,
            controller=self.controller,
            assistant=self.assistant,
            workspace_dir=self.root / "workspace",
        )
        self.sample_file = self.root / "workspace" / "notes.txt"
        self.sample_file.parent.mkdir(parents=True, exist_ok=True)
        self.sample_file.write_text("alpha line\nsecond line\n", encoding="utf-8")

    def test_01_open_any_file_triggers_live_editor_and_circle_mode(self) -> None:
        with patch.object(self.controller, "open_user_file") as mock_open:
            from jarvis.core.computer_control import ActionResult
            mock_open.return_value = ActionResult(ok=True, message="Opened notes.txt")
            resp = self.router.process(f"open file {self.sample_file}")
            self.assertEqual(resp.intent, "file_open")
            self.assertIsNotNone(resp.live_editor_action)
            self.assertEqual(resp.live_editor_action["mode"], "open")
            self.assertTrue(resp.live_editor_action["shrink_to_circle"])
            self.assertIn("alpha line", resp.live_editor_action["original_content"])

    def test_02_edit_any_file_add_replace_and_interactive(self) -> None:
        # 1. Add / append
        r_add = self.router.process(f"edit {self.sample_file} and add hello bro")
        self.assertEqual(r_add.intent, "file_edit")
        self.assertIsNotNone(r_add.live_editor_action)
        self.assertTrue(r_add.live_editor_action["shrink_to_circle"])
        self.assertIn("alpha line", r_add.live_editor_action["new_content"])
        self.assertIn("hello bro", r_add.live_editor_action["new_content"])

        # 2. Targeted replace
        r_rep = self.router.process(f"edit {self.sample_file} replace alpha with omega")
        self.assertEqual(r_rep.intent, "file_edit")
        self.assertIsNotNone(r_rep.live_editor_action)
        self.assertIn("omega line", r_rep.live_editor_action["new_content"])
        self.assertNotIn("alpha line", r_rep.live_editor_action["new_content"])

        # 3. Interactive open-to-edit (no body specified)
        r_int = self.router.process(f"open and edit {self.sample_file}")
        self.assertEqual(r_int.intent, "file_edit")
        self.assertEqual(r_int.status, "OK")
        self.assertIsNotNone(r_int.live_editor_action)
        self.assertEqual(r_int.live_editor_action["mode"], "open")
        self.assertTrue(r_int.live_editor_action["shrink_to_circle"])

    def test_03_live_editor_animation_save_backup_and_mini_orb_circle_mode(self) -> None:
        shim = _build_qt_shim()
        qt_widgets = shim["PySide6.QtWidgets"]
        qt_core = shim["PySide6.QtCore"]

        # Add minimal QPlainTextEdit, QProgressBar, QLineEdit, QMenu support on shim
        class _QPlainTextEdit(qt_widgets.QWidget):
            def __init__(self, parent=None) -> None:
                super().__init__(parent)
                self._text = ""

            def setFont(self, _f) -> None:
                pass

            def setPlainText(self, txt: str) -> None:
                self._text = str(txt)

            def toPlainText(self) -> str:
                return self._text

            def verticalScrollBar(self):
                return None

        class _QProgressBar(qt_widgets.QWidget):
            def __init__(self, parent=None) -> None:
                super().__init__(parent)
                self._val = 0

            def setRange(self, _a: int, _b: int) -> None:
                pass

            def setValue(self, v: int) -> None:
                self._val = int(v)

        class _QLineEdit(qt_widgets.QWidget):
            returnPressed = qt_core.Signal()

            def __init__(self, parent=None) -> None:
                super().__init__(parent)
                self._txt = ""

            def setPlaceholderText(self, _s: str) -> None:
                pass

            def setGeometry(self, *_a) -> None:
                pass

            def text(self) -> str:
                return self._txt

            def clear(self) -> None:
                self._txt = ""

            def hide(self) -> None:
                self._visible = False

            def show(self) -> None:
                self._visible = True

        qt_widgets.QPlainTextEdit = _QPlainTextEdit
        qt_widgets.QProgressBar = _QProgressBar
        qt_widgets.QLineEdit = _QLineEdit
        if not hasattr(qt_core, "QRectF"):
            qt_core.QRectF = qt_core.QRect
        if not hasattr(shim["PySide6.QtGui"], "QRadialGradient"):
            shim["PySide6.QtGui"].QRadialGradient = shim["PySide6.QtGui"].QColor
        if not hasattr(qt_widgets, "QMenu"):
            qt_widgets.QMenu = qt_widgets.QWidget
        if not hasattr(qt_widgets.QWidget, "close"):
            qt_widgets.QWidget.close = lambda self: setattr(self, "_visible", False)
        if not hasattr(qt_widgets.QWidget, "setFont"):
            qt_widgets.QWidget.setFont = lambda self, _f: None
        if not hasattr(shim["PySide6.QtGui"].QFont, "Bold"):
            shim["PySide6.QtGui"].QFont.Bold = 75
        if not hasattr(qt_widgets.QWidget, "setGeometry"):
            qt_widgets.QWidget.setGeometry = lambda self, *_a: None
        if not hasattr(qt_widgets.QWidget, "setFixedSize"):
            def _set_fixed(self, w, h):
                self._w, self._h = w, h
            qt_widgets.QWidget.setFixedSize = _set_fixed
        if not hasattr(qt_widgets.QWidget, "hide"):
            qt_widgets.QWidget.hide = lambda self: setattr(self, "_visible", False)
        if not hasattr(qt_widgets.QWidget, "show"):
            qt_widgets.QWidget.show = lambda self: setattr(self, "_visible", True)
        if not hasattr(qt_widgets.QWidget, "setWindowFlags"):
            qt_widgets.QWidget.setWindowFlags = lambda self, _f: None
        if not hasattr(qt_widgets.QWidget, "setToolTip"):
            qt_widgets.QWidget.setToolTip = lambda self, s: setattr(self, "_tooltip", s)
        for attr in ("FramelessWindowHint", "WindowStaysOnTopHint", "Tool", "WA_TranslucentBackground"):
            if not hasattr(qt_core.Qt, attr):
                setattr(qt_core.Qt, attr, 1)

        with patch.dict(sys.modules, shim):
            for mod_name in ("jarvis.ui.live_file_editor", "jarvis.ui.stark_hud", "jarvis.ui.mini_orb"):
                sys.modules.pop(mod_name, None)
            # Provide lightweight stark_hud STATE_COLORS
            import types
            fake_hud = types.ModuleType("jarvis.ui.stark_hud")
            fake_hud.STATE_COLORS = {}
            sys.modules["jarvis.ui.stark_hud"] = fake_hud

            ed_mod = importlib.import_module("jarvis.ui.live_file_editor")
            orb_mod = importlib.import_module("jarvis.ui.mini_orb")

            # 1. Test JarvisMiniOrb pure 112x112 Circle Mode during editing
            orb = orb_mod.JarvisMiniOrb()
            orb.set_editing_mode(True, "notes.txt", 0.5)
            self.assertEqual((orb._w, orb._h), (112, 112))
            self.assertFalse(orb.input_box._visible)
            self.assertTrue(orb._editing_mode)
            self.assertAlmostEqual(orb._editing_progress, 0.5, places=2)

            orb.set_editing_mode(False)
            self.assertEqual((orb._w, orb._h), (336, 112))
            self.assertTrue(orb.input_box._visible)
            self.assertFalse(orb._editing_mode)

            # 2. Test LiveFileEditorDialog live streaming + progress signal + save with .bak
            progress_events: list[float] = []
            dlg = ed_mod.LiveFileEditorDialog(
                file_path=str(self.sample_file),
                original_content="alpha line\nsecond line\n",
                new_content="alpha line\nsecond line\nhello bro\n",
                instruction="and add hello bro",
                mode="edit",
            )
            dlg.editing_progress.connect(lambda pct, _fn: progress_events.append(pct))
            dlg._tick_live_edit()
            dlg.finish_animation_immediately()
            self.assertGreaterEqual(len(progress_events), 1)
            self.assertAlmostEqual(progress_events[-1], 1.0, places=2)
            self.assertIn("hello bro", dlg.editor.toPlainText())

            ok = dlg.save_to_disk()
            self.assertTrue(ok)
            self.assertIn("hello bro", self.sample_file.read_text(encoding="utf-8"))
            self.assertTrue(self.sample_file.with_suffix(".txt.bak").exists())



    def test_04_exact_user_example_docx_open_and_change_in_circle_mode(self) -> None:
        from docx import Document  # type: ignore

        docs_dir = self.root / "user_docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        docx_path = docs_dir / "Exploring_Demand_and_Supply.docx"
        doc = Document()
        doc.add_heading("Exploring Demand and Supply", level=1)
        doc.add_paragraph("hi bro how are you bro")
        doc.add_paragraph("Law of demand states price and quantity demanded move inversely.")
        doc.save(str(docx_path))

        # Point controller search dirs to our temp user_docs folder
        self.controller._search_dirs = [docs_dir]

        cmd = 'Open exploring demand and supply document and change this "hi bro how are you bro" to "hi sir how are you sir"'
        resp = self.router.process(cmd)

        self.assertEqual(resp.intent, "file_edit")
        self.assertIsNotNone(resp.live_editor_action)
        self.assertEqual(Path(resp.live_editor_action["file_path"]).resolve(), docx_path.resolve())
        self.assertTrue(resp.live_editor_action["shrink_to_circle"])
        self.assertEqual(resp.live_editor_action["mode"], "edit")
        self.assertIn("hi bro how are you bro", resp.live_editor_action["original_content"])
        self.assertIn("hi sir how are you sir", resp.live_editor_action["new_content"])
        self.assertNotIn("hi bro how are you bro", resp.live_editor_action["new_content"])

        # Apply the .docx save safely and verify the Word document remains valid OOXML with updated text + .bak
        self.controller._write_docx_safely(
            docx_path,
            resp.live_editor_action["new_content"],
            replace_pair=(resp.live_editor_action["replace_old"], resp.live_editor_action["replace_new"]),
        )
        reloaded = Document(str(docx_path))
        all_text = "\n".join(p.text for p in reloaded.paragraphs)
        self.assertIn("Exploring Demand and Supply", all_text)
        self.assertIn("hi sir how are you sir", all_text)
        self.assertNotIn("hi bro how are you bro", all_text)
        self.assertTrue(docx_path.with_suffix(".docx.bak").exists())


if __name__ == "__main__":
    unittest.main()
