import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw, ImageFont

import src.ocr as ocr_mod


class TestOcrHistoryAndErrors(unittest.TestCase):
    def test_append_ocr_history_utf8_markdown_and_mkdir(self):
        with tempfile.TemporaryDirectory(prefix="ss_ocr_hist_") as td:
            docs_dir = Path(td) / "nested" / "docs"
            cfg = {"documents_dir": str(docs_dir), "ocr_history_filename": "ocr_history.md"}
            p1 = ocr_mod.append_ocr_history("Ação, coração, edição, vídeo!", cfg, source="OCR")
            p2 = ocr_mod.append_ocr_history("Segunda entrada do Editor", cfg, source="Editor")

            self.assertIsNotNone(p1)
            self.assertEqual(p1, p2)
            self.assertTrue(p1.exists())
            content = p1.read_text(encoding="utf-8")
            self.assertIn("· OCR", content)
            self.assertIn("· Editor", content)
            self.assertIn("Ação, coração, edição, vídeo!", content)
            self.assertIn("Segunda entrada do Editor", content)
            self.assertIn("---", content)

    def test_append_ocr_history_thread_safety(self):
        with tempfile.TemporaryDirectory(prefix="ss_ocr_thr_") as td:
            cfg = {"documents_dir": td, "ocr_history_filename": "ocr_history.md"}
            errors: list[Exception] = []

            def worker(idx: int) -> None:
                try:
                    for j in range(5):
                        ocr_mod.append_ocr_history(f"Thread-{idx}-Entry-{j}", cfg, source="OCR")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(errors, [])
            content = (Path(td) / "ocr_history.md").read_text(encoding="utf-8")
            for i in range(4):
                for j in range(5):
                    self.assertIn(f"Thread-{i}-Entry-{j}", content)

    def test_append_ocr_history_handles_io_error_gracefully(self):
        with tempfile.TemporaryDirectory(prefix="ss_ocr_err_") as td:
            cfg = {"documents_dir": td, "ocr_history_filename": "ocr_history.md"}
            with mock.patch("builtins.open", side_effect=PermissionError("denied")):
                res = ocr_mod.append_ocr_history("texto", cfg)
            self.assertIsNone(res)

    def test_extract_text_detailed_engine_unavailable(self):
        img = Image.new("RGB", (640, 240), "white")
        fake_proc = subprocess.CompletedProcess(
            args=["powershell"],
            returncode=2,
            stdout="",
            stderr="OCR_ENGINE_UNAVAILABLE: Nenhum pacote de idioma OCR disponivel.",
        )
        with mock.patch.object(ocr_mod.subprocess, "run", return_value=fake_proc):
            txt, err, lang = ocr_mod.extract_text_detailed(img)
        self.assertEqual(txt, "")
        self.assertIsNotNone(err)
        self.assertIn("indisponível", err.lower())
        self.assertEqual(lang, "")

    def test_extract_text_detailed_nonzero_returncode(self):
        img = Image.new("RGB", (640, 240), "white")
        fake_proc = subprocess.CompletedProcess(
            args=["powershell"],
            returncode=1,
            stdout="",
            stderr="Simulated PowerShell crash",
        )
        with mock.patch.object(ocr_mod.subprocess, "run", return_value=fake_proc):
            txt, err, lang = ocr_mod.extract_text_detailed(img)
        self.assertEqual(txt, "")
        self.assertIsNotNone(err)
        self.assertIn("Simulated PowerShell crash", err)
        self.assertEqual(lang, "")

    def test_extract_text_detailed_winrt_integration_pt_en(self):
        img = Image.new("RGB", (720, 200), "white")
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", 26)
        except Exception:
            font = ImageFont.load_default()
        draw.text((20, 24), "Configurações: gravação e histórico 2026!", fill="black", font=font)
        draw.text((20, 74), "English + Português OCR OK", fill="black", font=font)

        txt, err, lang = ocr_mod.extract_text_detailed(img)
        if err and "indisponível" in err.lower():
            self.skipTest(f"WinRT OCR language pack unavailable: {err}")
        self.assertIsNone(err)
        self.assertTrue(len(lang) >= 2)
        self.assertIn("Configurações", txt)
        self.assertIn("OCR OK", txt)


if __name__ == "__main__":
    unittest.main()
