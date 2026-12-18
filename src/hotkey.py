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
kernel32.SetLastError.argtypes = [wt.DWORD]
kernel32.SetLastError.restype = None


def _letter_to_vk(letter: str, fallback: str) -> tuple[int, str]:
    ch = (letter or fallback).strip().upper()
    if len(ch) == 1 and "A" <= ch <= "Z":
        return ord(ch), ch
    return ord(fallback), fallback


class GlobalHotkeyListener:
    """Registra atalhos globais configuráveis Win+Shift+<tecla> para Print, OCR e Gravar."""

    def __init__(
        self,
        on_trigger: Callable[[str], None],
        key_screenshot: str = "S",
        key_ocr: str = "T",
        key_record: str = "R",
        on_registration_done: Callable[[list[tuple[str, str, int]]], None] | None = None,
    ):
        self._on_trigger = on_trigger
        self._on_registration_done = on_registration_done
        self._keys = {
            "screenshot": key_screenshot,
            "ocr": key_ocr,
            "record": key_record,
        }
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._last_trigger = 0.0
        self._running = False
        self.registered_ids: list[int] = []
        self.failed_hotkeys: list[tuple[str, str, int]] = []

    def update_keys(self, key_screenshot: str, key_ocr: str, key_record: str) -> None:
        self.stop()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._keys = {
            "screenshot": key_screenshot,
            "ocr": key_ocr,
            "record": key_record,
        }
        self.start()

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
        self.failed_hotkeys = []

        vk_s, ch_s = _letter_to_vk(self._keys.get("screenshot", "S"), "S")
        vk_t, ch_t = _letter_to_vk(self._keys.get("ocr", "T"), "T")
        vk_r, ch_r = _letter_to_vk(self._keys.get("record", "R"), "R")

        hotkeys = {
            1: ("screenshot", vk_s, f"Win+Shift+{ch_s}"),
            2: ("ocr", vk_t, f"Win+Shift+{ch_t}"),
            3: ("record", vk_r, f"Win+Shift+{ch_r}"),
        }

        for hid, (mode, vk, label) in hotkeys.items():
            kernel32.SetLastError(0)
            ok = user32.RegisterHotKey(None, hid, MOD_WIN | MOD_SHIFT | MOD_NOREPEAT, vk)
            err = int(kernel32.GetLastError())
            log.info("RegisterHotKey(%s -> %s) -> ok=%s err=%s", label, mode, ok, err)
            if ok:
                self.registered_ids.append(hid)
            else:
                self.failed_hotkeys.append((mode, label, err))
                log.warning("Falha ao registrar atalho %s (%s): err=%s", label, mode, err)

        if self._on_registration_done is not None:
            try:
                self._on_registration_done(list(self.failed_hotkeys))
            except Exception:
                log.exception("Erro no callback on_registration_done")

        if not self.registered_ids:
            self._running = False
            return

        msg = wt.MSG()
        try:
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in hotkeys:
                    now = time.monotonic()
                    if now - self._last_trigger > 0.25:
                        self._last_trigger = now
                        mode = hotkeys[msg.wParam][0]
                        log.info("WM_HOTKEY recebido -> modo=%s", mode)
                        self._on_trigger(mode)
        except Exception:
            log.exception("Erro no loop de hotkey")
        finally:
            for hid in self.registered_ids:
                user32.UnregisterHotKey(None, hid)
            self.registered_ids = []
