import logging
import subprocess
import sys

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .capture import set_dpi_awareness
from .config import APP_NAME, ROOT_DIR, ensure_dirs, get_pictures_dir, get_videos_dir, load_config
from .hotkey import GlobalHotkeyListener
from .icons import svg_pixmap
from .ui_qt import ScreenSourceController

LOG_FILE = ROOT_DIR / "screensource.log"
logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    encoding="utf-8",
)
log = logging.getLogger("screensource.main")


class _HotkeyBridge(QObject):
    triggered = Signal(str)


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


def main() -> None:
    set_dpi_awareness()
    ensure_dirs()
    cfg = load_config()

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    bridge = _HotkeyBridge()
    hotkey = GlobalHotkeyListener(
        on_trigger=lambda mode: bridge.triggered.emit(mode),
        key_screenshot=cfg.get("hotkey_screenshot", "S"),
        key_ocr=cfg.get("hotkey_ocr", "T"),
        key_record=cfg.get("hotkey_record", "R"),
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
    act_hist = QAction("Historico recente", menu)
    act_set = QAction("Configuracoes", menu)
    act_dir_p = QAction("Pasta de Prints", menu)
    act_dir_v = QAction("Pasta de Videos", menu)
    act_quit = QAction("Sair do ScreenSource", menu)

    act_print.triggered.connect(lambda: controller.open_selector("screenshot"))
    act_ocr.triggered.connect(lambda: controller.open_selector("ocr"))
    act_rec.triggered.connect(lambda: controller.open_selector("record"))
    act_hist.triggered.connect(controller.open_history)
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
    menu.addAction(act_set)
    menu.addSeparator()
    menu.addAction(act_dir_p)
    menu.addAction(act_dir_v)
    menu.addSeparator()
    menu.addAction(act_quit)

    def _update_menu_labels(ks: str, kt: str, kr: str) -> None:
        act_print.setText(f"Print (Win+Shift+{ks})")
        act_ocr.setText(f"Texto OCR (Win+Shift+{kt})")
        act_rec.setText(f"Gravar Tela (Win+Shift+{kr})")
        tray.setToolTip(f"{APP_NAME} (Win+Shift+{ks}/{kt}/{kr})")

    def _reload_hotkeys(ks: str, kt: str, kr: str) -> None:
        hotkey.update_keys(ks, kt, kr)
        _update_menu_labels(ks, kt, kr)

    ks = cfg.get("hotkey_screenshot", "S")
    kt = cfg.get("hotkey_ocr", "T")
    kr = cfg.get("hotkey_record", "R")
    _update_menu_labels(ks, kt, kr)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: controller.open_selector("screenshot")
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    hotkey.start()
    controller.show_toast(APP_NAME, f"Win+Shift+{ks} (Print) · {kt} (OCR) · {kr} (Gravar)", "#30D158", "check")

    try:
        sys.exit(app.exec())
    finally:
        hotkey.stop()


if __name__ == "__main__":
    main()
