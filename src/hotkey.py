import ctypes
import ctypes.wintypes as wt
import logging
import threading
import time
from typing import Callable

log = logging.getLogger("screensource.hotkey")

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

VK_S = 0x53  # Print
VK_T = 0x54  # Texto (OCR)
VK_R = 0x52  # Gravar

HOTKEYS = {
    1: ("screenshot", VK_S, "Win+Shift+S"),
    2: ("ocr", VK_T, "Win+Shift+T"),
    3: ("record", VK_R, "Win+Shift+R"),
}

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostThreadMessageW.restype = wt.BOOL
kernel32.GetCurrentThreadId.restype = wt.DWORD


class GlobalHotkeyListener:
    """Registra os atalhos globais Win+Shift+S (Print), Win+Shift+T (OCR) e Win+Shift+R (Gravar)."""

    def __init__(self, on_trigger: Callable[[str], None]):
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._last_trigger = 0.0
        self._running = False
        self.registered_ids: list[int] = []

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="ScreenSourceHotkey", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        self.registered_ids = []

        for hid, (mode, vk, label) in HOTKEYS.items():
            ok = user32.RegisterHotKey(None, hid, MOD_WIN | MOD_SHIFT | MOD_NOREPEAT, vk)
            err = kernel32.GetLastError()
            log.info("RegisterHotKey(%s -> %s) -> ok=%s err=%s", label, mode, ok, err)
            if ok:
                self.registered_ids.append(hid)

        if not self.registered_ids:
            self._running = False
            return

        msg = wt.MSG()
        try:
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in HOTKEYS:
                    now = time.monotonic()
                    if now - self._last_trigger > 0.25:
                        self._last_trigger = now
                        mode = HOTKEYS[msg.wParam][0]
                        log.info("WM_HOTKEY recebido -> modo=%s", mode)
                        self._on_trigger(mode)
        except Exception:
            log.exception("Erro no loop de hotkey")
        finally:
            for hid in self.registered_ids:
                user32.UnregisterHotKey(None, hid)
            self.registered_ids = []
