import ctypes
import ctypes.wintypes as wt
import io
import logging
import struct
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageGrab

from .config import get_pictures_dir

logger = logging.getLogger(__name__)

CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL

user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.EmptyClipboard.restype = wt.BOOL
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.CloseClipboard.restype = wt.BOOL


def set_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    """Retorna (left, top, width, height) cobrindo todos os monitores."""
    left = user32.GetSystemMetrics(76)    # SM_XVIRTUALSCREEN
    top = user32.GetSystemMetrics(77)     # SM_YVIRTUALSCREEN
    width = user32.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
    height = user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
    return left, top, width, height


def copy_image_to_clipboard(img: Image.Image) -> bool:
    output = io.BytesIO()
    img.convert("RGB").save(output, "BMP")
    dib_data = output.getvalue()[14:]  # Remove cabecalho BMP de 14 bytes
    output.close()

    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_data))
    if not h_mem:
        logger.warning("GlobalAlloc falhou ao copiar imagem para o clipboard.")
        return False
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        logger.warning("GlobalLock falhou ao copiar imagem para o clipboard.")
        return False
    ctypes.memmove(ptr, dib_data, len(dib_data))
    kernel32.GlobalUnlock(h_mem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(h_mem)
        logger.warning("OpenClipboard falhou ao copiar imagem.")
        return False
    try:
        user32.EmptyClipboard()
        res = user32.SetClipboardData(CF_DIB, h_mem)
        return bool(res)
    finally:
        user32.CloseClipboard()


def copy_text_to_clipboard(text: str) -> bool:
    encoded = (text + "\0").encode("utf-16-le")
    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not h_mem:
        logger.warning("GlobalAlloc falhou ao copiar texto para o clipboard.")
        return False
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        logger.warning("GlobalLock falhou ao copiar texto para o clipboard.")
        return False
    ctypes.memmove(ptr, encoded, len(encoded))
    kernel32.GlobalUnlock(h_mem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(h_mem)
        logger.warning("OpenClipboard falhou ao copiar texto.")
        return False
    try:
        user32.EmptyClipboard()
        res = user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        return bool(res)
    finally:
        user32.CloseClipboard()


def copy_file_to_clipboard(file_path: Path) -> bool:
    """Copia um arquivo local para o clipboard do Windows (CF_HDROP) para Ctrl+V."""
    resolved = str(Path(file_path).resolve())
    # Estrutura DROPFILES (20 bytes): pFiles=20, pt=(0,0), fNC=0, fWide=1
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    payload = header + (resolved + "\0\0").encode("utf-16-le")

    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
    if not h_mem:
        logger.warning("GlobalAlloc falhou ao copiar arquivo para o clipboard.")
        return False
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        logger.warning("GlobalLock falhou ao copiar arquivo para o clipboard.")
        return False
    ctypes.memmove(ptr, payload, len(payload))
    kernel32.GlobalUnlock(h_mem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(h_mem)
        logger.warning("OpenClipboard falhou ao copiar arquivo.")
        return False
    try:
        user32.EmptyClipboard()
        res = user32.SetClipboardData(CF_HDROP, h_mem)
        return bool(res)
    finally:
        user32.CloseClipboard()


def save_screenshot_image(img: Image.Image, cfg: dict | None = None) -> Path:
    """Salva uma imagem PIL como PNG na pasta de prints com sufixo unico em colisoes."""
    out_dir = get_pictures_dir(cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    saved_path = out_dir / f"ScreenSource_{ts}.png"
    counter = 1
    while saved_path.exists():
        saved_path = out_dir / f"ScreenSource_{ts}_{counter:02d}.png"
        counter += 1
    img.save(saved_path, "PNG")
    logger.info("Screenshot salvo em %s", saved_path)
    return saved_path


def capture_region(
    bbox: tuple[int, int, int, int],
    save_to_disk: bool = True,
    cfg: dict | None = None,
    auto_save: bool | None = None,
) -> tuple[Image.Image, Path | None]:
    """Captura bbox (x1, y1, x2, y2), copia para o clipboard e opcionalmente salva PNG."""
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    copy_image_to_clipboard(img)
    should_save = save_to_disk if auto_save is None else bool(auto_save)
    saved_path = save_screenshot_image(img, cfg) if should_save else None
    return img, saved_path
