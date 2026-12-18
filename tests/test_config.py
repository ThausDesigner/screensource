import ctypes
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import src.config as cfg_mod


class TestConfigStorageAndMigration(unittest.TestCase):
    def test_no_gdrive_override_present(self):
        self.assertFalse(hasattr(cfg_mod, "GDRIVE_VIDEOS_CANDIDATES"))
        self.assertNotIn("output_dir", cfg_mod.DEFAULT_CONFIG)
        for key in (
            "config_version",
            "pictures_dir",
            "videos_dir",
            "documents_dir",
            "ocr_history_filename",
            "save_ocr_history",
            "record_countdown",
        ):
            self.assertIn(key, cfg_mod.DEFAULT_CONFIG)

    def test_known_folders_resolve_and_fallback(self):
        fallback = Path("C:/Fallback/Pictures")
        with mock.patch.object(ctypes, "windll", create=True) as mock_windll:
            mock_windll.shell32.SHGetKnownFolderPath.side_effect = OSError("simulated failure")
            resolved = cfg_mod.get_known_folder_path(cfg_mod.FOLDERID_PICTURES, fallback)
        self.assertEqual(resolved, fallback)

        # Real resolution on Windows should end with Pictures/Videos/Documents\ScreenSource
        self.assertTrue(str(cfg_mod.PICTURES_DIR).endswith(f"Pictures\\{cfg_mod.APP_NAME}"))
        self.assertTrue(str(cfg_mod.VIDEOS_DIR).endswith(f"Videos\\{cfg_mod.APP_NAME}"))
        self.assertTrue(str(cfg_mod.DOCUMENTS_DIR).endswith(f"Documents\\{cfg_mod.APP_NAME}"))

    def test_migrate_v1_empty_output_dir(self):
        migrated, changed = cfg_mod.migrate_config({"output_dir": "", "record_fps": 60})
        self.assertTrue(changed)
        self.assertEqual(migrated["config_version"], cfg_mod.CONFIG_VERSION)
        self.assertNotIn("output_dir", migrated)
        self.assertEqual(migrated["record_fps"], 60)

    def test_migrate_v1_custom_output_dir_preserved(self):
        migrated, changed = cfg_mod.migrate_config({"output_dir": r"D:\CustomCaptures"})
        self.assertTrue(changed)
        self.assertEqual(migrated["config_version"], cfg_mod.CONFIG_VERSION)
        self.assertEqual(migrated["pictures_dir"], r"D:\CustomCaptures")
        self.assertEqual(migrated["videos_dir"], r"D:\CustomCaptures")
        self.assertNotIn("output_dir", migrated)

    def test_migrate_v1_clears_legacy_gdrive_paths(self):
        for gdrive_path in (
            "G:/Meu Drive/Brain/Projetos/ayvu/ecossistema/screensource/Videos",
            r"G:\My Drive\Brain\Projetos\ayvu\ecossistema\screensource\Videos",
        ):
            migrated, changed = cfg_mod.migrate_config({"videos_dir": gdrive_path})
            self.assertTrue(changed)
            self.assertEqual(migrated["videos_dir"], "")
            self.assertEqual(migrated["config_version"], cfg_mod.CONFIG_VERSION)

    def test_migrate_v2_is_idempotent(self):
        original = {
            "config_version": cfg_mod.CONFIG_VERSION,
            "pictures_dir": "",
            "videos_dir": "",
            "documents_dir": "",
        }
        migrated, changed = cfg_mod.migrate_config(original)
        self.assertFalse(changed)
        self.assertEqual(migrated, original)

    def test_dir_getters_and_ensure_dirs_create_folders(self):
        with tempfile.TemporaryDirectory(prefix="ss_cfg_dirs_") as td:
            base = Path(td)
            custom_cfg = {
                "pictures_dir": str(base / "pics"),
                "videos_dir": str(base / "vids"),
                "documents_dir": str(base / "docs"),
                "ocr_history_filename": "ocr_history.md",
            }
            cfg_mod.ensure_dirs(custom_cfg)
            self.assertTrue((base / "pics").is_dir())
            self.assertTrue((base / "vids").is_dir())
            self.assertTrue((base / "docs").is_dir())
            self.assertEqual(cfg_mod.get_pictures_dir(custom_cfg), base / "pics")
            self.assertEqual(cfg_mod.get_videos_dir(custom_cfg), base / "vids")
            self.assertEqual(cfg_mod.get_documents_dir(custom_cfg), base / "docs")
            self.assertEqual(
                cfg_mod.get_ocr_history_path(custom_cfg),
                base / "docs" / "ocr_history.md",
            )

    def test_atomic_save_and_load_migration_on_temp_config_file(self):
        with tempfile.TemporaryDirectory(prefix="ss_cfg_file_") as td:
            tmp_cfg_file = Path(td) / "config.json"
            tmp_cfg_file.write_text(
                json.dumps(
                    {
                        "output_dir": "",
                        "videos_dir": "G:/Meu Drive/Brain/Projetos/ayvu/ecossistema/screensource/Videos",
                        "record_fps": 60,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(cfg_mod, "CONFIG_FILE", tmp_cfg_file):
                loaded = cfg_mod.load_config()
                self.assertEqual(loaded["config_version"], cfg_mod.CONFIG_VERSION)
                self.assertEqual(loaded["videos_dir"], "")
                self.assertNotIn("output_dir", loaded)
                # Ensure no leftover .tmp file
                self.assertFalse(tmp_cfg_file.with_suffix(".json.tmp").exists())
                # Persisted file should now be v2
                persisted = json.loads(tmp_cfg_file.read_text(encoding="utf-8"))
                self.assertEqual(persisted["config_version"], cfg_mod.CONFIG_VERSION)


if __name__ == "__main__":
    unittest.main()
