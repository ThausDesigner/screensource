import json
import os
import shutil
import subprocess
from pathlib import Path

APP_NAME = "ScreenSource"
APP_VERSION = "0.4.0"

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT_DIR / "config.json"

PICTURES_DIR = Path.home() / "Pictures" / APP_NAME
VIDEOS_DIR = Path.home() / "Videos" / APP_NAME
GDRIVE_VIDEOS_CANDIDATES = [
    Path("G:/Meu Drive/Brain/Projetos/ayvu/ecossistema/screensource/Videos"),
    Path("G:/My Drive/Brain/Projetos/ayvu/ecossistema/screensource/Videos"),
]
STARTUP_SHORTCUT = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
    / f"{APP_NAME}.lnk"
)

DEFAULT_CONFIG = {
    "last_mode": "screenshot",  # screenshot | ocr | record
    "save_screenshots": True,
    "record_fps": 30,
    "record_mic_enabled": True,
    "record_system_enabled": True,
    "selected_mic_name": "",
    "selected_system_name": "",
    "hotkey_screenshot": "S",
    "hotkey_ocr": "T",
    "hotkey_record": "R",
    "start_with_windows": False,
    "output_dir": "",
}


def get_pictures_dir(cfg: dict | None = None) -> Path:
    custom = (cfg or {}).get("output_dir", "").strip()
    p = Path(custom) if custom else PICTURES_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_videos_dir(cfg: dict | None = None) -> Path:
    custom = (cfg or {}).get("videos_dir", "").strip() or (cfg or {}).get("output_dir", "").strip()
    if custom:
        p = Path(custom)
    else:
        p = VIDEOS_DIR
        for cand in GDRIVE_VIDEOS_CANDIDATES:
            if cand.parent.exists():
                p = cand
                break
    p.mkdir(parents=True, exist_ok=True)
    return p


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
    cfg["start_with_windows"] = STARTUP_SHORTCUT.exists()
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def set_windows_autostart(enabled: bool) -> bool:
    """Cria ou remove atalho do ScreenSource na pasta Startup do usuario."""
    try:
        if enabled:
            vbs_path = ROOT_DIR / "run_screensource.vbs"
            ps_cmd = (
                f'$ws = New-Object -ComObject WScript.Shell; '
                f'$sc = $ws.CreateShortcut("{STARTUP_SHORTCUT}"); '
                f'$sc.TargetPath = "wscript.exe"; '
                f'$sc.Arguments = """{vbs_path}"""; '
                f'$sc.WorkingDirectory = "{ROOT_DIR}"; '
                f'$sc.Save()'
            )
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], startupinfo=si, check=True)
            return True
        else:
            STARTUP_SHORTCUT.unlink(missing_ok=True)
            return True
    except Exception:
        return False


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    winget_links = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
    if winget_links.exists():
        return str(winget_links)
    winget_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.exists():
        for exe in winget_pkgs.rglob("ffmpeg.exe"):
            return str(exe)
    return None
