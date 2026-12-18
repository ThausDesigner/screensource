import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

APP_NAME = "ScreenSource"
APP_VERSION = "0.4.0"
CONFIG_VERSION = 2

ROOT_DIR = Path(__file__).resolve().parent.parent


def is_frozen() -> bool:
    """Retorna True quando executado como executavel empacotado (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def get_app_data_dir() -> Path:
    """Diretorio gravavel para config.json e logs.
    Em modo empacotado (frozen), usa %LOCALAPPDATA%\\ScreenSource (sempre gravavel
    mesmo quando instalado em Program Files). Em modo dev, preserva ROOT_DIR.
    """
    if is_frozen():
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        app_dir = base / APP_NAME
        app_dir.mkdir(parents=True, exist_ok=True)
        return app_dir
    return ROOT_DIR


def get_assets_dir() -> Path:
    """Diretorio somente leitura de assets empacotados (icones e SVGs)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass) / "assets"
        return Path(sys.executable).resolve().parent / "assets"
    return ROOT_DIR / "assets"


APP_DATA_DIR = get_app_data_dir()
ASSETS_DIR = get_assets_dir()
CONFIG_FILE = APP_DATA_DIR / "config.json"
LOG_FILE = APP_DATA_DIR / "screensource.log"

FOLDERID_PICTURES = "{33E28130-4E1E-4676-835A-98395C3BC3BB}"
FOLDERID_VIDEOS = "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}"
FOLDERID_DOCUMENTS = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"

_LEGACY_GDRIVE_PREFIXES = (
    "g:/meu drive/",
    "g:/my drive/",
)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def get_known_folder_path(folder_guid: str, fallback: Path) -> Path:
    """Resolve uma Windows Known Folder via SHGetKnownFolderPath com fallback seguro."""
    try:
        guid = _GUID.from_buffer_copy(uuid.UUID(folder_guid).bytes_le)
        path_ptr = ctypes.c_void_p()
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        hr = shell32.SHGetKnownFolderPath(
            ctypes.byref(guid),
            0,
            None,
            ctypes.byref(path_ptr),
        )
        try:
            if hr == 0 and path_ptr.value:
                resolved = ctypes.wstring_at(path_ptr.value)
                if resolved:
                    return Path(resolved)
        finally:
            if path_ptr.value:
                ole32.CoTaskMemFree(path_ptr)
    except Exception as exc:
        logger.warning("Falha ao resolver Known Folder %s: %s", folder_guid, exc)
    return fallback


PICTURES_DIR = get_known_folder_path(FOLDERID_PICTURES, Path.home() / "Pictures") / APP_NAME
VIDEOS_DIR = get_known_folder_path(FOLDERID_VIDEOS, Path.home() / "Videos") / APP_NAME
DOCUMENTS_DIR = get_known_folder_path(FOLDERID_DOCUMENTS, Path.home() / "Documents") / APP_NAME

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
    "config_version": CONFIG_VERSION,
    "last_mode": "screenshot",  # screenshot | ocr | record
    "save_screenshots": True,
    "record_fps": 30,
    "record_mic_enabled": True,
    "record_system_enabled": True,
    "record_countdown": False,
    "selected_mic_name": "",
    "selected_system_name": "",
    "hotkey_screenshot": "S",
    "hotkey_ocr": "T",
    "hotkey_record": "R",
    "start_with_windows": False,
    "pictures_dir": "",
    "videos_dir": "",
    "documents_dir": "",
    "ocr_history_filename": "ocr_history.md",
    "save_ocr_history": True,
}


def _is_legacy_gdrive_path(path_str: str) -> bool:
    norm = path_str.strip().replace("\\", "/").lower()
    return any(norm.startswith(prefix) for prefix in _LEGACY_GDRIVE_PREFIXES)


def migrate_config(data: dict) -> tuple[dict, bool]:
    """Migra configuracoes legadas (v1 -> v2) preservando pastas customizadas validas."""
    migrated = dict(data)
    raw_version = migrated.get("config_version", 1)
    try:
        version = int(raw_version)
    except (TypeError, ValueError):
        version = 1

    if version >= CONFIG_VERSION:
        return migrated, False

    legacy_out = str(migrated.pop("output_dir", "") or "").strip()
    if legacy_out:
        if not str(migrated.get("pictures_dir", "") or "").strip():
            migrated["pictures_dir"] = legacy_out
        if not str(migrated.get("videos_dir", "") or "").strip():
            migrated["videos_dir"] = legacy_out

    videos_val = str(migrated.get("videos_dir", "") or "").strip()
    if videos_val and _is_legacy_gdrive_path(videos_val):
        logger.info("Removendo caminho legado do Google Drive de videos_dir: %s", videos_val)
        migrated["videos_dir"] = ""

    migrated["config_version"] = CONFIG_VERSION
    return migrated, True


def get_pictures_dir(cfg: dict | None = None) -> Path:
    custom = str((cfg or {}).get("pictures_dir", "") or "").strip()
    p = Path(custom) if custom else PICTURES_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_videos_dir(cfg: dict | None = None) -> Path:
    custom = str((cfg or {}).get("videos_dir", "") or "").strip()
    p = Path(custom) if custom else VIDEOS_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_documents_dir(cfg: dict | None = None) -> Path:
    custom = str((cfg or {}).get("documents_dir", "") or "").strip()
    p = Path(custom) if custom else DOCUMENTS_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_ocr_history_path(cfg: dict | None = None) -> Path:
    docs_dir = get_documents_dir(cfg)
    raw_name = str((cfg or {}).get("ocr_history_filename", "") or "").strip()
    filename = Path(raw_name).name if raw_name else DEFAULT_CONFIG["ocr_history_filename"]
    if not filename:
        filename = DEFAULT_CONFIG["ocr_history_filename"]
    return docs_dir / filename


def ensure_dirs(cfg: dict | None = None) -> None:
    get_pictures_dir(cfg)
    get_videos_dir(cfg)
    get_documents_dir(cfg)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    migrated = False
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                migrated_data, migrated = migrate_config(data)
                cfg.update(migrated_data)
            else:
                logger.warning("config.json nao contem um objeto JSON valido; usando padroes.")
        except Exception as exc:
            logger.exception("Erro ao ler %s: %s", CONFIG_FILE, exc)
    cfg["config_version"] = CONFIG_VERSION
    cfg["start_with_windows"] = STARTUP_SHORTCUT.exists()
    if migrated:
        save_config(cfg)
    ensure_dirs(cfg)
    return cfg


def save_config(cfg: dict) -> bool:
    tmp_path = CONFIG_FILE.with_name(f"{CONFIG_FILE.name}.tmp")
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CONFIG_FILE)
        return True
    except Exception as exc:
        logger.exception("Erro ao salvar configuracao em %s: %s", CONFIG_FILE, exc)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def set_windows_autostart(enabled: bool) -> bool:
    """Cria ou remove atalho do ScreenSource na pasta Startup do usuario."""
    try:
        if enabled:
            if is_frozen():
                exe_path = Path(sys.executable).resolve()
                ps_cmd = (
                    f'$ws = New-Object -ComObject WScript.Shell; '
                    f'$sc = $ws.CreateShortcut("{STARTUP_SHORTCUT}"); '
                    f'$sc.TargetPath = "{exe_path}"; '
                    f'$sc.WorkingDirectory = "{exe_path.parent}"; '
                    f'$sc.IconLocation = "{exe_path},0"; '
                    f'$sc.Save()'
                )
            else:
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
    except Exception as exc:
        logger.exception("Erro ao configurar autostart do Windows: %s", exc)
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
