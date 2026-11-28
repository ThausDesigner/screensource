import logging
import queue
import subprocess
import sys
import threading
import tkinter as tk
from PIL import Image, ImageDraw
import pystray

from .capture import set_dpi_awareness
from .config import APP_NAME, PICTURES_DIR, ROOT_DIR, VIDEOS_DIR, ensure_dirs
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
    img = Image.new("RGBA", (64, 64), (24, 24, 27, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((6, 6, 58, 58), radius=14, outline=(59, 130, 246, 255), width=4)
    draw.ellipse((22, 22, 42, 42), fill=(59, 130, 246, 255))
    return img


def main() -> None:
    set_dpi_awareness()
    ensure_dirs()

    root = tk.Tk()
    root.withdraw()

    ui = ScreenSourceUI(root)
    events: queue.Queue[tuple[str, str | None]] = queue.Queue()

    hotkey = GlobalHotkeyListener(on_trigger=lambda mode: events.put(("open", mode)))
    hotkey.start()

    def on_quit(icon, item):
        events.put(("quit", None))

    menu = pystray.Menu(
        pystray.MenuItem("Print (Win+Shift+S)", lambda icon, item: events.put(("open", "screenshot")), default=True),
        pystray.MenuItem("Texto OCR (Win+Shift+T)", lambda icon, item: events.put(("open", "ocr"))),
        pystray.MenuItem("Gravar Tela (Win+Shift+R)", lambda icon, item: events.put(("open", "record"))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Pasta de Prints", lambda icon, item: subprocess.Popen(["explorer", str(PICTURES_DIR)])),
        pystray.MenuItem("Pasta de Videos", lambda icon, item: subprocess.Popen(["explorer", str(VIDEOS_DIR)])),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Sair", on_quit),
    )
    tray = pystray.Icon(APP_NAME, _create_tray_icon_image(), f"{APP_NAME} (Win+Shift+S/T/R)", menu)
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
    ui.show_toast(APP_NAME, "Ativo em segundo plano. Aperte Win+Shift+S para usar.", duration_ms=3000)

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
