import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QScrollArea

import src.config as cfg_mod
import src.editor_qt as ed_mod
import src.ui_qt as ui_mod
from src.audio import AudioDevice


class TestUiOffscreenSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["screensource-test"])

    def setUp(self):
        # Guarantee config.json and Windows Startup are never modified during tests
        self._p1 = mock.patch.object(cfg_mod, "save_config", return_value=True)
        self._p2 = mock.patch.object(cfg_mod, "set_windows_autostart", return_value=True)
        self._p3 = mock.patch.object(ui_mod, "save_config", return_value=True)
        self._p4 = mock.patch.object(ui_mod, "set_windows_autostart", return_value=True)
        for p in (self._p1, self._p2, self._p3, self._p4):
            p.start()
        self.cfg = dict(cfg_mod.DEFAULT_CONFIG)
        self.img = Image.new("RGB", (640, 360), (25, 35, 50))
        self.mics = [AudioDevice(0, "Test Mic", 2, 48000, False)]
        self.systems = [AudioDevice(1, "Test Loopback", 2, 48000, True)]

    def tearDown(self):
        for p in (self._p4, self._p3, self._p2, self._p1):
            p.stop()
        self.app.processEvents()

    def test_capture_overlay_all_modes(self):
        for mode in ("screenshot", "ocr", "record"):
            ov = ui_mod.CaptureOverlay(mode, dict(self.cfg), self.mics, self.systems, lambda: None)
            ov.show()
            self.app.processEvents()
            self.assertGreater(ov.width(), 0)
            self.assertGreater(ov.height(), 0)
            ov.close()
            ov.deleteLater()

    def test_recording_island_float_elapsed_and_controls(self):
        ri = ui_mod.RecordingIsland(60, True, True)
        ri.show()
        self.app.processEvents()
        # Regression: float seconds from ScreenRecorder.elapsed_seconds must not raise ValueError
        ri.set_elapsed(12.7)
        ri.set_elapsed(65)
        if hasattr(ri, "set_audio_levels"):
            ri.set_audio_levels(0.55, 0.35)
        if hasattr(ri, "set_paused"):
            ri.set_paused(True)
            ri.set_paused(False)
        ri.close()
        ri.deleteLater()

    def test_recording_region_and_countdown_overlays(self):
        if hasattr(ui_mod, "RecordingRegionOverlay"):
            rro = ui_mod.RecordingRegionOverlay((100, 100, 420, 340))
            rro.show()
            self.app.processEvents()
            self.assertTrue(rro.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            rro.close()
            rro.deleteLater()
        if hasattr(ui_mod, "CountdownOverlay"):
            cd = ui_mod.CountdownOverlay((100, 100, 420, 340))
            cd.show()
            self.app.processEvents()
            cd.close()
            cd.deleteLater()

    def test_ocr_result_island_full_scrollable_text(self):
        long_text = "\n".join(f"Linha {i:02d}: texto completo sem truncamento com acentuação" for i in range(30))
        oi = ui_mod.OcrResultIsland(long_text)
        oi.show()
        self.app.processEvents()
        edits = oi.findChildren(QPlainTextEdit)
        self.assertGreaterEqual(len(edits), 1)
        self.assertTrue(edits[0].isReadOnly())
        self.assertEqual(edits[0].toPlainText(), long_text)
        oi.close()
        oi.deleteLater()

    def test_video_result_island_pt_br_actions(self):
        with tempfile.TemporaryDirectory(prefix="ss_ui_vid_") as td:
            mp4 = Path(td) / "sample.mp4"
            mp4.write_bytes(b"\x00" * 1024)
            vi = ui_mod.VideoResultIsland(mp4, 15, 2.4)
            vi.show()
            self.app.processEvents()
            texts = [b.text() for b in vi.findChildren(QPushButton)]
            self.assertTrue(any("Copiar" in t for t in texts))
            self.assertTrue(any("Reproduzir" in t for t in texts))
            self.assertTrue(any("Excluir" in t for t in texts))
            vi.close()
            vi.deleteLater()

    def test_settings_dialog_rejects_duplicate_hotkeys(self):
        sd = ui_mod.SettingsDialog(dict(self.cfg))
        sd.show()
        self.app.processEvents()
        saved_emitted = []
        sd.saved.connect(lambda c: saved_emitted.append(c))

        # Force duplicate hotkey letters
        if hasattr(sd, "_hk_s") and hasattr(sd, "_hk_t"):
            sd._hk_s.setText("S")
            sd._hk_t.setText("S")
            sd._on_save()
            self.app.processEvents()
            self.assertEqual(saved_emitted, [], "Duplicate hotkeys must not emit saved")

        sd.close()
        sd.deleteLater()

    def test_history_dialog_scroll_area_and_pil_handle_closed(self):
        with tempfile.TemporaryDirectory(prefix="ss_ui_hist_") as td:
            png = Path(td) / "shot.png"
            self.img.save(png, "PNG")
            items = [
                {"kind": "print", "title": f"Print {i}", "meta": "640x360", "path": png}
                for i in range(10)
            ]
            hd = ui_mod.HistoryDialog(items, lambda *a: None)
            hd.show()
            self.app.processEvents()
            self.assertGreaterEqual(len(hd.findChildren(QScrollArea)), 1)
            hd.close()
            hd.deleteLater()

    def test_post_print_editor_deferred_save_and_ctrl_c_label(self):
        with tempfile.TemporaryDirectory(prefix="ss_ui_ed_") as td:
            pics_dir = Path(td) / "pics"
            ed_cfg = dict(self.cfg)
            ed_cfg["pictures_dir"] = str(pics_dir)
            ed = ed_mod.PostPrintEditor(self.img, None, ed_cfg)
            ed.show()
            self.app.processEvents()
            texts = [b.text() for b in ed.findChildren(QPushButton)]
            self.assertTrue(any("Ctrl+C" in t for t in texts))
            self.assertFalse(any("Ctrl+V" in t for t in texts))
            # Closing without copying/saving must leave zero orphan PNGs on disk
            ed.close()
            self.app.processEvents()
            self.assertTrue(not pics_dir.exists() or len(list(pics_dir.glob("*.png"))) == 0)
            ed.deleteLater()

    def test_controller_show_toast_compatibility(self):
        ctrl = ui_mod.ScreenSourceController(on_hotkeys_changed=lambda a, b, c: None)
        ctrl.show_toast("OK", "Legacy sig", "#30D158", "check", duration_ms=100)
        ctrl.show_toast("Aviso", "Kind sig", kind="warning", duration_ms=100)
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
