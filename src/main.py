import ctypes
import ctypes.wintypes as wt
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import config as cfg_mod
from .capture import set_dpi_awareness
from .config import (
    APP_NAME,
    APP_VERSION,
    ASSETS_DIR,
    LOG_FILE,
    ROOT_DIR,
    ensure_dirs,
    get_pictures_dir,
    get_videos_dir,
    load_config,
)
from .hotkey import GlobalHotkeyListener
from .icons import svg_pixmap
from .ui_qt import ScreenSourceController

MUTEX_NAME = "Local\\ScreenSource_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183


def _setup_logging() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        str(LOG_FILE),
        maxBytes=2 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[handler],
        force=True,
    )


_setup_logging()
log = logging.getLogger("screensource.main")


def _acquire_single_instance_mutex() -> int | None:
    """Adquire mutex nomeado no Windows. Retorna o handle ou None se já houver instância ativa."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL

    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    err = ctypes.get_last_error()
    if err == ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def _release_single_instance_mutex(handle: int | None) -> None:
    if not handle:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def _resolve_documents_dir(cfg: dict) -> Path:
    fn = getattr(cfg_mod, "get_documents_dir", None)
    if callable(fn):
        return Path(fn(cfg))
    p = Path.home() / "Documents" / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def _resolve_ocr_history_path(cfg: dict) -> Path:
    fn = getattr(cfg_mod, "get_ocr_history_path", None)
    if callable(fn):
        return Path(fn(cfg))
    doc_dir = _resolve_documents_dir(cfg)
    return doc_dir / cfg.get("ocr_history_filename", "ocr_history.md")


def _open_ocr_history() -> None:
    cfg = load_config()
    doc_dir = _resolve_documents_dir(cfg)
    doc_dir.mkdir(parents=True, exist_ok=True)
    hist_path = _resolve_ocr_history_path(cfg)
    try:
        if hist_path.exists():
            os.startfile(str(hist_path))
        else:
            subprocess.Popen(["explorer", str(doc_dir)])
    except Exception:
        log.exception("Falha ao abrir histórico de textos (OCR)")
        subprocess.Popen(["explorer", str(doc_dir)])


class _HotkeyBridge(QObject):
    triggered = Signal(str)
    registration_done = Signal(object)


def _create_tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#2C2C30"), 2))
    p.setBrush(QBrush(QColor("#000000")))
    p.drawRoundedRect(2, 2, 60, 60, 18, 18)
    logo = svg_pixmap("ayvu", "#FFFFFF", 42)
    p.drawPixmap(11, 11, 42, 42, logo)
    p.end()
    return QIcon(pm)


def _run_self_check() -> int:
    """Verifica imports, recursos empacotados e caminhos sem iniciar a bandeja."""
    import json
    import numpy  # noqa: F401
    import pyaudiowpatch  # noqa: F401
    from PIL import Image  # noqa: F401

    ico_path = ASSETS_DIR / "ayvu.ico"
    payload = {
        "app": APP_NAME,
        "version": APP_VERSION,
        "frozen": cfg_mod.is_frozen(),
        "assets_dir": str(ASSETS_DIR),
        "icon_exists": ico_path.is_file(),
        "config_file": str(cfg_mod.CONFIG_FILE),
        "log_file": str(LOG_FILE),
    }
    if sys.stdout is not None:
        print(json.dumps(payload, ensure_ascii=False))
    return 0 if ico_path.is_file() else 1


def main() -> None:
    if "--version" in sys.argv:
        if sys.stdout is not None:
            print(f"{APP_NAME} {APP_VERSION}")
        sys.exit(0)
    if "--self-check" in sys.argv:
        sys.exit(_run_self_check())

    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is None:
        log.info("ScreenSource já está em execução; encerrando segunda instância.")
        sys.exit(0)

    set_dpi_awareness()
    ensure_dirs()
    cfg = load_config()

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ico_path = ASSETS_DIR / "ayvu.ico"
    if ico_path.is_file():
        app.setWindowIcon(QIcon(str(ico_path)))

    bridge = _HotkeyBridge()
    hotkey = GlobalHotkeyListener(
        on_trigger=lambda mode: bridge.triggered.emit(mode),
        key_screenshot=cfg.get("hotkey_screenshot", "S"),
        key_ocr=cfg.get("hotkey_ocr", "T"),
        key_record=cfg.get("hotkey_record", "R"),
        on_registration_done=lambda failed: bridge.registration_done.emit(failed),
    )

    controller = ScreenSourceController(on_hotkeys_changed=lambda ks, kt, kr: _reload_hotkeys(ks, kt, kr))
    bridge.triggered.connect(controller.open_selector)

    tray = QSystemTrayIcon(_create_tray_icon(), app)
    menu = QMenu()
    menu.setStyleSheet("""
        QMenu {
            background-color: #000000;
            color: #FFFFFF;
            border: 1px solid #242428;
            border-radius: 14px;
            padding: 6px;
            font-family: "Segoe UI";
            font-size: 12px;
        }
        QMenu::item {
            padding: 7px 16px;
            border-radius: 9px;
        }
        QMenu::item:selected {
            background-color: #FFFFFF;
            color: #000000;
        }
        QMenu::separator {
            height: 1px;
            background: #242428;
            margin: 5px 8px;
        }
    """)

    act_print = QAction("", menu)
    act_ocr = QAction("", menu)
    act_rec = QAction("", menu)
    act_hist = QAction("Histórico recente", menu)
    act_ocr_hist = QAction("Histórico de Textos (OCR)", menu)
    act_set = QAction("Configurações", menu)
    act_dir_p = QAction("Pasta de Prints", menu)
    act_dir_v = QAction("Pasta de Vídeos", menu)
    act_quit = QAction("Sair do ScreenSource", menu)

    act_print.triggered.connect(lambda: controller.open_selector("screenshot"))
    act_ocr.triggered.connect(lambda: controller.open_selector("ocr"))
    act_rec.triggered.connect(lambda: controller.open_selector("record"))
    act_hist.triggered.connect(controller.open_history)
    act_ocr_hist.triggered.connect(_open_ocr_history)
    act_set.triggered.connect(controller.open_settings)
    act_dir_p.triggered.connect(lambda: subprocess.Popen(["explorer", str(get_pictures_dir(load_config()))]))
    act_dir_v.triggered.connect(lambda: subprocess.Popen(["explorer", str(get_videos_dir(load_config()))]))

    def do_quit():
        hotkey.stop()
        if controller.recorder.is_recording:
            controller.recorder.stop()
        tray.hide()
        app.quit()

    act_quit.triggered.connect(do_quit)

    menu.addAction(act_print)
    menu.addAction(act_ocr)
    menu.addAction(act_rec)
    menu.addSeparator()
    menu.addAction(act_hist)
    menu.addAction(act_ocr_hist)
    menu.addAction(act_set)
    menu.addSeparator()
    menu.addAction(act_dir_p)
    menu.addAction(act_dir_v)
    menu.addSeparator()
    menu.addAction(act_quit)

    active_keys = [
        cfg.get("hotkey_screenshot", "S"),
        cfg.get("hotkey_ocr", "T"),
        cfg.get("hotkey_record", "R"),
    ]
    is_initial_startup = [True]

    def _update_menu_labels(ks: str, kt: str, kr: str) -> None:
        active_keys[0], active_keys[1], active_keys[2] = ks, kt, kr
        act_print.setText(f"Print (Win+Shift+{ks})")
        act_ocr.setText(f"Texto OCR (Win+Shift+{kt})")
        act_rec.setText(f"Gravação de Tela (Win+Shift+{kr})")
        tray.setToolTip(f"{APP_NAME} — Print (Win+Shift+{ks}) · OCR ({kt}) · Gravação ({kr})")

    def _on_hotkeys_registered(failed: list[tuple[str, str, int]]) -> None:
        initial = is_initial_startup[0]
        is_initial_startup[0] = False
        if failed:
            combos = ", ".join(combo for _, combo, _ in failed)
            log.warning("Atalhos globais com falha no registro: %s", failed)
            if len(failed) >= 3:
                controller.show_toast(
                    "Falha nos atalhos globais",
                    f"Em uso por outro aplicativo: {combos}",
                    "#FF3B30",
                    "close",
                    duration_ms=6500,
                )
            else:
                controller.show_toast(
                    "Atalho global em conflito",
                    f"Não foi possível registrar: {combos}",
                    "#FF9F0A",
                    "close",
                    duration_ms=6000,
                )
        elif initial:
            ks, kt, kr = active_keys
            controller.show_toast(
                APP_NAME,
                f"Win+Shift+{ks} (Print) · {kt} (OCR) · {kr} (Gravação)",
                "#30D158",
                "check",
            )

    bridge.registration_done.connect(_on_hotkeys_registered)

    def _reload_hotkeys(ks: str, kt: str, kr: str) -> None:
        _update_menu_labels(ks, kt, kr)
        hotkey.update_keys(ks, kt, kr)

    _update_menu_labels(*active_keys)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: controller.open_selector("screenshot")
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    hotkey.start()

    try:
        sys.exit(app.exec())
    finally:
        hotkey.stop()
        _release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    main()
