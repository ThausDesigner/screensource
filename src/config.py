import json
import os
import shutil
from pathlib import Path

APP_NAME = "ScreenSource"
APP_VERSION = "0.1.0"

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT_DIR / "config.json"

PICTURES_DIR = Path.home() / "Pictures" / APP_NAME
VIDEOS_DIR = Path.home() / "Videos" / APP_NAME

DEFAULT_CONFIG = {
    "last_mode": "screenshot",  # screenshot | ocr | record
    "save_screenshots": True,
    "record_fps": 30,
    "record_mic_enabled": True,
    "record_system_enabled": True,
    "selected_mic_name": "",
    "selected_system_name": "",
}


def ensure_dirs() -> None:
    PICTURES_DIR.mkdir(parents=True, exist_ok=True)
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    ensure_dirs()
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    # Fallback para alias do winget no usuario atual
    winget_links = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
    if winget_links.exists():
        return str(winget_links)
    winget_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.exists():
        for exe in winget_pkgs.rglob("ffmpeg.exe"):
            return str(exe)
    return None
