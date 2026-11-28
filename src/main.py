import logging
import queue
import subprocess
import threading
import tkinter as tk
from PIL import Image, ImageDraw
import pystray

from .capture import set_dpi_awareness
from .config import APP_NAME, PICTURES_DIR, ROOT_DIR, VIDEOS_DIR, ensure_dirs, load_config
from .hotkey import GlobalHotkeyListener
from .ui import ScreenSourceUI

LOG_FILE = ROOT_DIR / "screensource.log"
logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    encoding="utf-8",
)
log = logging.getLogger("screensource.main")


def _create_tray_icon_image() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=18, outline=(255, 255, 255, 255), width=3)
    draw.ellipse((21, 21, 43, 43), fill=(255, 59, 48, 255))
    return img


def main() -> None:
    set_dpi_awareness()
    ensure_dirs()
    cfg = load_config()

    root = tk.Tk()
    root.withdraw()

    events: queue.Queue[tuple[str, str | None]] = queue.Queue()

    hotkey = GlobalHotkeyListener(
        on_trigger=lambda mode: events.put(("open", mode)),
        key_screenshot=cfg.get("hotkey_screenshot", "S"),
        key_ocr=cfg.get("hotkey_ocr", "T"),
        key_record=cfg.get("hotkey_record", "R"),
    )
    hotkey.start()

    ui = ScreenSourceUI(root, on_hotkeys_changed=lambda ks, kt, kr: hotkey.update_keys(ks, kt, kr))

    def on_quit(icon, item):
        events.put(("quit", None))

    ks = cfg.get("hotkey_screenshot", "S")
    kt = cfg.get("hotkey_ocr", "T")
    kr = cfg.get("hotkey_record", "R")

    menu = pystray.Menu(
        pystray.MenuItem(f"Print (Win+Shift+{ks})", lambda icon, item: events.put(("open", "screenshot")), default=True),
        pystray.MenuItem(f"Texto OCR (Win+Shift+{kt})", lambda icon, item: events.put(("open", "ocr"))),
        pystray.MenuItem(f"Gravar Tela (Win+Shift+{kr})", lambda icon, item: events.put(("open", "record"))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Historico recente", lambda icon, item: events.put(("history", None))),
        pystray.MenuItem("Configuracoes", lambda icon, item: events.put(("settings", None))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Pasta de Prints", lambda icon, item: subprocess.Popen(["explorer", str(PICTURES_DIR)])),
        pystray.MenuItem("Pasta de Videos", lambda icon, item: subprocess.Popen(["explorer", str(VIDEOS_DIR)])),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Sair", on_quit),
    )
    tray = pystray.Icon(APP_NAME, _create_tray_icon_image(), f"{APP_NAME} (Win+Shift+{ks}/{kt}/{kr})", menu)
    threading.Thread(target=tray.run, daemon=True).start()

    def poll_events() -> None:
        try:
            while True:
                ev, payload = events.get_nowait()
                if ev == "open":
                    log.info("Evento 'open' recebido -> modo=%s", payload)
                    try:
                        ui.open_selector(payload)
                    except Exception:
                        log.exception("Erro ao abrir seletor")
                elif ev == "settings":
                    try:
                        ui.open_settings()
                    except Exception:
                        log.exception("Erro ao abrir configuracoes")
                elif ev == "history":
                    try:
                        ui.open_history()
                    except Exception:
                        log.exception("Erro ao abrir historico")
                elif ev == "quit":
                    hotkey.stop()
                    if ui.recorder.is_recording:
                        ui.recorder.stop()
                    tray.stop()
                    root.quit()
                    return
        except queue.Empty:
            pass
        root.after(40, poll_events)

    root.after(40, poll_events)
    ui.show_toast(APP_NAME, f"Ativo • Win+Shift+{ks} (Print) · {kt} (OCR) · {kr} (Gravar)", duration_ms=3200)

    try:
        root.mainloop()
    finally:
        hotkey.stop()
        try:
            tray.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
