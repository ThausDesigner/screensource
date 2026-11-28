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
VK_S = 0x53

HOTKEY_ID = 1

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
    """Registra o atalho global oficial Win+Shift+S via Win32 RegisterHotKey."""

    def __init__(self, on_trigger: Callable[[], None]):
        self._on_trigger = on_trigger
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._last_trigger = 0.0
        self._running = False
        self.registered = False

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
        ok = user32.RegisterHotKey(None, HOTKEY_ID, MOD_WIN | MOD_SHIFT | MOD_NOREPEAT, VK_S)
        err = kernel32.GetLastError()
        self.registered = bool(ok)
        log.info("RegisterHotKey(Win+Shift+S) -> ok=%s err=%s", ok, err)
        if not ok:
            self._running = False
            return

        msg = wt.MSG()
        try:
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    now = time.monotonic()
                    if now - self._last_trigger > 0.30:
                        self._last_trigger = now
                        log.info("WM_HOTKEY recebido -> disparando callback")
                        self._on_trigger()
        except Exception:
            log.exception("Erro no loop de hotkey")
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            self.registered = False
