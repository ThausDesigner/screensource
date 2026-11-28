import subprocess
import threading
import tkinter as tk
from tkinter import ttk
from datetime import datetime
from pathlib import Path
from typing import Callable
from PIL import Image, ImageDraw, ImageEnhance, ImageGrab, ImageTk

from .audio import AudioDevice, list_audio_devices
from .capture import capture_region, copy_image_to_clipboard, copy_text_to_clipboard, get_virtual_screen_rect
from .config import (
    APP_NAME,
    APP_VERSION,
    PICTURES_DIR,
    VIDEOS_DIR,
    load_config,
    save_config,
    set_windows_autostart,
)
from .ocr import capture_and_ocr
from .recorder import ScreenRecorder

# Paleta ScreenSource v2 (Apple Dynamic Island + Nothing OS)
ISLAND_BG = "#000000"
ISLAND_CARD = "#141417"
ISLAND_BORDER = "#242428"
PILL_IDLE = "#1C1C1E"
PILL_HOVER = "#2C2C2E"
PILL_ACTIVE = "#FFFFFF"
TEXT_LIGHT = "#FFFFFF"
TEXT_DARK = "#000000"
TEXT_MUTED = "#8E8E93"
APPLE_BLUE = "#0A84FF"
APPLE_RED = "#FF3B30"
APPLE_RED_HALO = "#3B1111"
APPLE_GREEN = "#30D158"
APPLE_GREEN_BG = "#14331D"
CHROMA_KEY = "#010101"


def _make_rounded_island_image(
    width: int,
    height: int,
    radius: int,
    fill: str,
    border: str | None = None,
    bg_transparent_key: str | None = None,
) -> Image.Image:
    """Gera uma capsula Dynamic Island preta pura com cantos arredondados suaves."""
    if bg_transparent_key:
        img = Image.new("RGB", (width, height), bg_transparent_key)
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle(
            (0, 0, width - 1, height - 1),
            radius=radius,
            fill=fill,
            outline=border if border else fill,
            width=1,
        )
        return img

    scale = 2
    W, H, R = width * scale, height * scale, radius * scale
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        (1, 1, W - 2, H - 2),
        radius=R,
        fill=fill,
        outline=border if border else fill,
        width=scale if border else 0,
    )
    return img.resize((width, height), Image.Resampling.LANCZOS)


class ScreenSourceUI:
    def __init__(self, root: tk.Tk, on_hotkeys_changed: Callable[[str, str, str], None] | None = None) -> None:
        self.root = root
        self._on_hotkeys_changed = on_hotkeys_changed
        self.cfg = load_config()
        self.recorder = ScreenRecorder()
        self.history: list[dict] = []

        self._overlay: tk.Toplevel | None = None
        self._canvas: tk.Canvas | None = None
        self._bg_photo: ImageTk.PhotoImage | None = None
        self._island_photo: ImageTk.PhotoImage | None = None
        self._island_canvas_id = None
        self._island_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._island_widgets_frame: tk.Frame | None = None
        self._audio_widgets_frame: tk.Frame | None = None

        self._rec_bar: tk.Toplevel | None = None
        self._rec_bg_photo: ImageTk.PhotoImage | None = None
        self._toast: tk.Toplevel | None = None
        self._toast_bg_photo: ImageTk.PhotoImage | None = None
        self._ocr_card: tk.Toplevel | None = None
        self._ocr_bg_photo: ImageTk.PhotoImage | None = None
        self._settings_win: tk.Toplevel | None = None
        self._history_win: tk.Toplevel | None = None

        self._mode = self.cfg.get("last_mode", "screenshot")
        self._mics: list[AudioDevice] = []
        self._systems: list[AudioDevice] = []

        self._mic_enabled_var = tk.BooleanVar(value=bool(self.cfg.get("record_mic_enabled", True)))
        self._sys_enabled_var = tk.BooleanVar(value=bool(self.cfg.get("record_system_enabled", True)))
        self._mic_choice_var = tk.StringVar(value=self.cfg.get("selected_mic_name", ""))
        self._sys_choice_var = tk.StringVar(value=self.cfg.get("selected_system_name", ""))

        self._rect_id = None
        self._dim_bg_id = None
        self._dim_text_id = None
        self._start_x = 0
        self._start_y = 0
        self._dragging = False
        self._v_left = 0
        self._v_top = 0
        self._v_w = 0
        self._v_h = 0

        self._mode_buttons: dict[str, tk.Button] = {}
        self._mic_toggle_btn: tk.Button | None = None
        self._sys_toggle_btn: tk.Button | None = None
        self._rec_timer_label: tk.Label | None = None
        self._rec_timer_job = None

    # =========================================================================
    # SELETOR PRINCIPAL & OVERLAY (DYNAMIC ISLAND V2)
    # =========================================================================
    def open_selector(self, initial_mode: str | None = None) -> None:
        if self.recorder.is_recording:
            self._stop_recording()
            return
        if self._overlay is not None:
            if initial_mode and initial_mode != self._mode:
                self._set_mode(initial_mode)
                return
            self.close_selector()
            return

        if initial_mode in ("screenshot", "ocr", "record"):
            self._mode = initial_mode
            self.cfg["last_mode"] = initial_mode
            save_config(self.cfg)

        self._mics, self._systems = list_audio_devices()
        self._sync_audio_defaults()

        self._v_left, self._v_top, self._v_w, self._v_h = get_virtual_screen_rect()

        raw_bg = ImageGrab.grab(all_screens=True)
        dark_bg = ImageEnhance.Brightness(raw_bg).enhance(0.56)

        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.geometry(f"{self._v_w}x{self._v_h}+{self._v_left}+{self._v_top}")
        ov.configure(bg="black")

        canvas = tk.Canvas(ov, bg="black", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)

        self._bg_photo = ImageTk.PhotoImage(dark_bg, master=ov)
        canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)

        canvas.bind("<ButtonPress-1>", self._on_drag_start)
        canvas.bind("<B1-Motion>", self._on_drag_move)
        canvas.bind("<ButtonRelease-1>", self._on_drag_end)

        ov.bind("<Escape>", lambda e: self.close_selector())
        ov.bind("1", lambda e: self._set_mode("screenshot"))
        ov.bind("2", lambda e: self._set_mode("ocr"))
        ov.bind("3", lambda e: self._set_mode("record"))

        self._overlay = ov
        self._canvas = canvas

        self._render_dynamic_island()
        ov.lift()
        ov.focus_force()

    def _sync_audio_defaults(self) -> None:
        mic_names = [m.name for m in self._mics]
        sys_names = [s.name for s in self._systems]
        if self._mic_choice_var.get() not in mic_names:
            self._mic_choice_var.set(mic_names[0] if mic_names else "Nenhum microfone")
        if self._sys_choice_var.get() not in sys_names:
            self._sys_choice_var.set(sys_names[0] if sys_names else "Nenhuma saida")

    def _render_dynamic_island(self) -> None:
        if self._overlay is None or self._canvas is None:
            return

        if self._island_canvas_id is not None:
            self._canvas.delete(self._island_canvas_id)
            self._island_canvas_id = None
        if self._island_widgets_frame is not None:
            self._island_widgets_frame.destroy()
            self._island_widgets_frame = None
        if self._audio_widgets_frame is not None:
            self._audio_widgets_frame.destroy()
            self._audio_widgets_frame = None

        is_record = self._mode == "record"
        island_w = 524 if is_record else 476
        island_h = 160 if is_record else 54
        radius = 27

        screen_w = self.root.winfo_screenwidth()
        ix = (-self._v_left) + max(10, (screen_w - island_w) // 2)
        iy = (-self._v_top) + 14
        self._island_rect = (ix, iy, ix + island_w, iy + island_h)

        island_img = _make_rounded_island_image(island_w, island_h, radius, ISLAND_BG, ISLAND_BORDER)
        self._island_photo = ImageTk.PhotoImage(island_img, master=self._overlay)
        self._island_canvas_id = self._canvas.create_image(ix, iy, anchor="nw", image=self._island_photo)

        # Top row (Print / Texto / Gravar / Tela cheia / Fechar)
        top_row = tk.Frame(self._overlay, bg=ISLAND_BG, cursor="arrow")
        self._mode_buttons.clear()

        modes = [
            ("screenshot", "Print", TEXT_LIGHT),
            ("ocr", "Texto", TEXT_LIGHT),
            ("record", "● Gravar", APPLE_RED),
        ]
        for key, label, idle_fg in modes:
            active = self._mode == key
            btn = tk.Button(
                top_row,
                text=label,
                command=lambda k=key: self._set_mode(k),
                bg=PILL_ACTIVE if active else PILL_IDLE,
                fg=TEXT_DARK if active else idle_fg,
                activebackground=PILL_ACTIVE if active else PILL_HOVER,
                activeforeground=TEXT_DARK if active else idle_fg,
                relief="flat",
                bd=0,
                padx=14,
                pady=6,
                font=("Segoe UI", 9, "bold"),
                cursor="hand2",
            )
            btn.pack(side="left", padx=4)
            self._mode_buttons[key] = btn

        tk.Frame(top_row, bg=ISLAND_BORDER, width=1, height=20).pack(side="left", padx=8)

        tk.Button(
            top_row,
            text="Tela cheia",
            command=self._execute_fullscreen,
            bg=PILL_IDLE,
            fg=TEXT_LIGHT,
            activebackground=PILL_HOVER,
            activeforeground=TEXT_LIGHT,
            relief="flat",
            bd=0,
            padx=12,
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left", padx=3)

        tk.Button(
            top_row,
            text="×",
            command=self.close_selector,
            bg=PILL_IDLE,
            fg=TEXT_MUTED,
            activebackground=APPLE_RED,
            activeforeground=TEXT_LIGHT,
            relief="flat",
            bd=0,
            padx=9,
            pady=4,
            font=("Segoe UI", 11, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        top_row.place(x=ix + island_w // 2, y=iy + 27, anchor="center")
        self._island_widgets_frame = top_row

        # Control Center Audio Box (modo Gravar)
        if is_record:
            audio_box = tk.Frame(self._overlay, bg=ISLAND_BG, cursor="arrow")

            style = ttk.Style(self._overlay)
            style.theme_use("clam")
            style.configure(
                "V2.TCombobox",
                fieldbackground=ISLAND_CARD,
                background=ISLAND_CARD,
                foreground=TEXT_LIGHT,
                bordercolor=ISLAND_BORDER,
                lightcolor=ISLAND_BORDER,
                darkcolor=ISLAND_BORDER,
                arrowcolor=TEXT_MUTED,
            )
            style.map(
                "V2.TCombobox",
                fieldbackground=[("readonly", ISLAND_CARD)],
                foreground=[("readonly", TEXT_LIGHT)],
            )

            tk.Frame(audio_box, bg="#1C1C20", height=1, width=island_w - 44).pack(pady=(0, 10))

            r1 = tk.Frame(audio_box, bg=ISLAND_BG)
            r1.pack(fill="x", pady=(0, 8))
            self._mic_toggle_btn = tk.Button(
                r1,
                text="",
                command=self._toggle_mic,
                relief="flat",
                bd=0,
                width=13,
                pady=4,
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
            )
            self._mic_toggle_btn.pack(side="left")

            mic_combo = ttk.Combobox(
                r1,
                textvariable=self._mic_choice_var,
                values=[m.name for m in self._mics] or ["Nenhum microfone"],
                state="readonly",
                width=44,
                style="V2.TCombobox",
            )
            mic_combo.pack(side="left", padx=(10, 0))
            mic_combo.bind("<<ComboboxSelected>>", lambda e: self._persist_audio_prefs())

            r2 = tk.Frame(audio_box, bg=ISLAND_BG)
            r2.pack(fill="x")
            self._sys_toggle_btn = tk.Button(
                r2,
                text="",
                command=self._toggle_sys,
                relief="flat",
                bd=0,
                width=13,
                pady=4,
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
            )
            self._sys_toggle_btn.pack(side="left")

            sys_combo = ttk.Combobox(
                r2,
                textvariable=self._sys_choice_var,
                values=[s.name for s in self._systems] or ["Nenhuma saida"],
                state="readonly",
                width=44,
                style="V2.TCombobox",
            )
            sys_combo.pack(side="left", padx=(10, 0))
            sys_combo.bind("<<ComboboxSelected>>", lambda e: self._persist_audio_prefs())

            self._refresh_audio_toggle_styles()
            audio_box.place(x=ix + island_w // 2, y=iy + 104, anchor="center")
            self._audio_widgets_frame = audio_box

    def _toggle_mic(self) -> None:
        self._mic_enabled_var.set(not self._mic_enabled_var.get())
        self._refresh_audio_toggle_styles()
        self._persist_audio_prefs()

    def _toggle_sys(self) -> None:
        self._sys_enabled_var.set(not self._sys_enabled_var.get())
        self._refresh_audio_toggle_styles()
        self._persist_audio_prefs()

    def _refresh_audio_toggle_styles(self) -> None:
        if self._mic_toggle_btn:
            on = self._mic_enabled_var.get()
            self._mic_toggle_btn.configure(
                text="● Mic ON" if on else "○ Mic OFF",
                bg=APPLE_GREEN_BG if on else PILL_IDLE,
                fg=APPLE_GREEN if on else TEXT_MUTED,
                activebackground="#1B4527" if on else PILL_HOVER,
                activeforeground=APPLE_GREEN if on else TEXT_LIGHT,
            )
        if self._sys_toggle_btn:
            on = self._sys_enabled_var.get()
            self._sys_toggle_btn.configure(
                text="● Sistema ON" if on else "○ Sistema OFF",
                bg=APPLE_GREEN_BG if on else PILL_IDLE,
                fg=APPLE_GREEN if on else TEXT_MUTED,
                activebackground="#1B4527" if on else PILL_HOVER,
                activeforeground=APPLE_GREEN if on else TEXT_LIGHT,
            )

    def _set_mode(self, mode: str) -> None:
        if self._mode == mode:
            return
        self._mode = mode
        self.cfg["last_mode"] = mode
        save_config(self.cfg)
        self._render_dynamic_island()

    def _persist_audio_prefs(self) -> None:
        self.cfg["record_mic_enabled"] = bool(self._mic_enabled_var.get())
        self.cfg["record_system_enabled"] = bool(self._sys_enabled_var.get())
        self.cfg["selected_mic_name"] = self._mic_choice_var.get()
        self.cfg["selected_system_name"] = self._sys_choice_var.get()
        save_config(self.cfg)

    def close_selector(self) -> None:
        if self._overlay is not None:
            try:
                self._overlay.destroy()
            except Exception:
                pass
        self._island_widgets_frame = None
        self._audio_widgets_frame = None
        self._overlay = None
        self._canvas = None
        self._bg_photo = None
        self._island_photo = None
        self._island_canvas_id = None
        self._rect_id = None
        self._dim_bg_id = None
        self._dim_text_id = None
        self._dragging = False

    def _point_in_island(self, x: int, y: int) -> bool:
        x1, y1, x2, y2 = self._island_rect
        return x1 <= x <= x2 and y1 <= y <= y2

    def _on_drag_start(self, event) -> None:
        if self._point_in_island(event.x, event.y):
            self._dragging = False
            return
        self._dragging = True
        self._start_x = event.x
        self._start_y = event.y
        if self._canvas:
            for item in (self._rect_id, self._dim_bg_id, self._dim_text_id):
                if item:
                    self._canvas.delete(item)
            self._rect_id = self._canvas.create_rectangle(
                event.x, event.y, event.x, event.y,
                outline=APPLE_BLUE, width=2
            )
            self._dim_bg_id = self._canvas.create_rectangle(0, 0, 0, 0, fill=ISLAND_BG, outline=ISLAND_BORDER, width=1)
            self._dim_text_id = self._canvas.create_text(
                event.x + 8, max(16, event.y - 16),
                text="", fill=TEXT_LIGHT, anchor="w", font=("Consolas", 9, "bold")
            )

    def _on_drag_move(self, event) -> None:
        if not self._dragging or not self._canvas or not self._rect_id:
            return
        self._canvas.coords(self._rect_id, self._start_x, self._start_y, event.x, event.y)
        w = abs(event.x - self._start_x)
        h = abs(event.y - self._start_y)
        if self._dim_text_id and self._dim_bg_id:
            tx = min(self._start_x, event.x) + 6
            ty = max(18, min(self._start_y, event.y) - 18)
            self._canvas.coords(self._dim_text_id, tx, ty)
            self._canvas.itemconfig(self._dim_text_id, text=f"{w} × {h}")
            bbox = self._canvas.bbox(self._dim_text_id)
            if bbox:
                self._canvas.coords(self._dim_bg_id, bbox[0] - 6, bbox[1] - 3, bbox[2] + 6, bbox[3] + 3)

    def _on_drag_end(self, event) -> None:
        if not self._dragging:
            return
        self._dragging = False
        x1 = min(self._start_x, event.x) + self._v_left
        y1 = min(self._start_y, event.y) + self._v_top
        x2 = max(self._start_x, event.x) + self._v_left
        y2 = max(self._start_y, event.y) + self._v_top
        if (x2 - x1) < 10 or (y2 - y1) < 10:
            return
        self.close_selector()
        self.root.after(120, lambda: self._run_action((x1, y1, x2, y2)))

    def _execute_fullscreen(self) -> None:
        bbox = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        self.close_selector()
        self.root.after(120, lambda: self._run_action(bbox))

    def _run_action(self, bbox: tuple[int, int, int, int]) -> None:
        if self._mode == "screenshot":
            self._do_screenshot(bbox)
        elif self._mode == "ocr":
            self._do_ocr(bbox)
        elif self._mode == "record":
            self._start_recording(bbox)

    def _record_history(self, kind: str, title: str, meta: str, path: Path | None = None, text: str | None = None) -> None:
        self.history.insert(0, {
            "kind": kind,
            "title": title,
            "meta": meta,
            "time": datetime.now().strftime("%H:%M"),
            "path": path,
            "text": text,
        })
        if len(self.history) > 12:
            self.history.pop()

    # =========================================================================
    # PRINT & OCR (ILHA EXPANDIDA DE RESULTADO OCR V2)
    # =========================================================================
    def _do_screenshot(self, bbox: tuple[int, int, int, int]) -> None:
        def worker():
            try:
                img, path = capture_region(bbox, save_to_disk=bool(self.cfg.get("save_screenshots", True)))
                w, h = img.size
                self._record_history("print", f"Print • {datetime.now().strftime('%H:%M')}", f"{w}×{h} PNG", path=path)
                self.root.after(0, lambda: self.show_toast("Print copiado", "Pronto para colar (Ctrl+V)", open_path=path))
            except Exception as e:
                self.root.after(0, lambda: self.show_toast("Erro no Print", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _do_ocr(self, bbox: tuple[int, int, int, int]) -> None:
        self.show_toast("Extraindo texto...", "Windows OCR offline (pt-BR)", duration_ms=1800)

        def worker():
            try:
                text = capture_and_ocr(bbox)
                if text:
                    short = text.replace("\n", " ")[:40]
                    self._record_history("ocr", f"OCR • {datetime.now().strftime('%H:%M')}", short, text=text)
                    self.root.after(0, lambda: self._show_ocr_result_island(text))
                else:
                    self.root.after(0, lambda: self.show_toast("Sem texto detectado", "Selecione uma area mais nitida"))
            except Exception as e:
                self.root.after(0, lambda: self.show_toast("Erro no OCR", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _show_ocr_result_island(self, text: str) -> None:
        """Ilha expandida de resultado OCR (Tela 04 do Figma v2)."""
        if self._ocr_card is not None:
            try:
                self._ocr_card.destroy()
            except Exception:
                pass
            self._ocr_card = None

        w, h = 440, 194
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=CHROMA_KEY)
        win.attributes("-transparentcolor", CHROMA_KEY)
        win.bind("<Escape>", lambda e: self._close_ocr_card())

        canvas = tk.Canvas(win, width=w, height=h, bg=CHROMA_KEY, highlightthickness=0)
        canvas.pack()

        bg_img = _make_rounded_island_image(w, h, 26, ISLAND_BG, ISLAND_BORDER, bg_transparent_key=CHROMA_KEY)
        self._ocr_bg_photo = ImageTk.PhotoImage(bg_img, master=win)
        canvas.create_image(0, 0, anchor="nw", image=self._ocr_bg_photo)

        box = tk.Frame(win, bg=ISLAND_BG)
        box.place(x=18, y=14, width=w - 36, height=h - 28)

        head = tk.Frame(box, bg=ISLAND_BG)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="Texto coletado (OCR)", bg=ISLAND_BG, fg=TEXT_LIGHT, font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Label(
            head,
            text=" ✓ Copiado ",
            bg=APPLE_GREEN_BG,
            fg=APPLE_GREEN,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")

        preview_txt = text.strip()
        if len(preview_txt) > 190:
            preview_txt = preview_txt[:190] + "..."
        txt_box = tk.Label(
            box,
            text=preview_txt,
            bg=ISLAND_CARD,
            fg="#E4E4E7",
            font=("Consolas", 9),
            justify="left",
            anchor="nw",
            wraplength=w - 58,
            padx=10,
            pady=8,
        )
        txt_box.pack(fill="both", expand=True, pady=(0, 10))

        foot = tk.Frame(box, bg=ISLAND_BG)
        foot.pack(fill="x")
        tk.Button(
            foot,
            text="Copiar novamente",
            command=lambda: (copy_text_to_clipboard(text), self._close_ocr_card()),
            bg=PILL_ACTIVE,
            fg=TEXT_DARK,
            activebackground="#E4E4E7",
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            foot,
            text="Fechar",
            command=self._close_ocr_card,
            bg=PILL_IDLE,
            fg=TEXT_MUTED,
            activebackground=PILL_HOVER,
            activeforeground=TEXT_LIGHT,
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))

        sw = self.root.winfo_screenwidth()
        win.geometry(f"{w}x{h}+{max(10, (sw - w) // 2)}+14")
        self._ocr_card = win
        self.root.after(6500, lambda: self._close_ocr_card(target=win))

    def _close_ocr_card(self, target: tk.Toplevel | None = None) -> None:
        if target is not None and self._ocr_card is not target:
            return
        if self._ocr_card is not None:
            try:
                self._ocr_card.destroy()
            except Exception:
                pass
            self._ocr_card = None
            self._ocr_bg_photo = None

    # =========================================================================
    # GRAVACAO ATIVA (ILHA HORIZONTAL V2 COM BOTAO CIRCULAR STOP)
    # =========================================================================
    def _get_selected_devices(self) -> tuple[AudioDevice | None, AudioDevice | None]:
        mic = None
        sys_dev = None
        if self._mic_enabled_var.get():
            target = self._mic_choice_var.get()
            for m in self._mics:
                if m.name == target:
                    mic = m
                    break
        if self._sys_enabled_var.get():
            target = self._sys_choice_var.get()
            for s in self._systems:
                if s.name == target:
                    sys_dev = s
                    break
        return mic, sys_dev

    def _start_recording(self, bbox: tuple[int, int, int, int]) -> None:
        self._persist_audio_prefs()
        mic, sys_dev = self._get_selected_devices()
        fps = int(self.cfg.get("record_fps", 30))
        try:
            self.recorder.start(bbox=bbox, fps=fps, mic_device=mic, system_device=sys_dev)
            self._show_recording_island(mic is not None, sys_dev is not None, fps)
        except Exception as e:
            self.show_toast("Erro ao gravar", str(e))

    def _show_recording_island(self, has_mic: bool, has_sys: bool, fps: int) -> None:
        """Dynamic Island horizontal v2 (Ref 2 do Figma: cronometro + fps + botao circular Stop)."""
        w, h = 296, 48
        rb = tk.Toplevel(self.root)
        rb.overrideredirect(True)
        rb.attributes("-topmost", True)
        rb.configure(bg=CHROMA_KEY)
        rb.attributes("-transparentcolor", CHROMA_KEY)

        canvas = tk.Canvas(rb, width=w, height=h, bg=CHROMA_KEY, highlightthickness=0)
        canvas.pack()

        bg_img = _make_rounded_island_image(w, h, 24, ISLAND_BG, ISLAND_BORDER, bg_transparent_key=CHROMA_KEY)
        self._rec_bg_photo = ImageTk.PhotoImage(bg_img, master=rb)
        canvas.create_image(0, 0, anchor="nw", image=self._rec_bg_photo)

        inner = tk.Frame(rb, bg=ISLAND_BG)
        tk.Label(inner, text="●", bg=ISLAND_BG, fg=APPLE_RED, font=("Segoe UI", 11, "bold")).pack(side="left", padx=(0, 6))
        self._rec_timer_label = tk.Label(inner, text="00:00:00", bg=ISLAND_BG, fg=TEXT_LIGHT, font=("Consolas", 11, "bold"))
        self._rec_timer_label.pack(side="left", padx=(0, 10))

        tags = [f"{fps}fps"]
        if has_mic:
            tags.append("Mic")
        if has_sys:
            tags.append("Sis")
        tk.Label(inner, text="·".join(tags), bg=ISLAND_BG, fg=TEXT_MUTED, font=("Consolas", 8)).pack(side="left", padx=(0, 12))

        # Botao circular vermelho estilo Apple (halo #3B1111 + quadrado vermelho #FF3B30)
        stop_c = tk.Canvas(inner, width=32, height=32, bg=ISLAND_BG, highlightthickness=0, cursor="hand2")
        stop_c.create_oval(1, 1, 31, 31, fill=APPLE_RED_HALO, outline="")
        stop_c.create_rectangle(10, 10, 22, 22, fill=APPLE_RED, outline="")
        stop_c.bind("<Button-1>", lambda e: self._stop_recording())
        stop_c.pack(side="left")

        inner.place(x=w // 2, y=h // 2, anchor="center")

        screen_w = self.root.winfo_screenwidth()
        rb.geometry(f"{w}x{h}+{max(10, (screen_w - w) // 2)}+14")
        self._rec_bar = rb
        self._tick_timer()

    def _tick_timer(self) -> None:
        if not self.recorder.is_recording or not self._rec_timer_label:
            return
        total = int(self.recorder.elapsed_seconds)
        hh, rem = divmod(total, 3600)
        mm, ss = divmod(rem, 60)
        self._rec_timer_label.configure(text=f"{hh:02d}:{mm:02d}:{ss:02d}")
        self._rec_timer_job = self.root.after(250, self._tick_timer)

    def _stop_recording(self) -> None:
        elapsed = int(self.recorder.elapsed_seconds)
        if self._rec_timer_job:
            try:
                self.root.after_cancel(self._rec_timer_job)
            except Exception:
                pass
            self._rec_timer_job = None
        if self._rec_bar:
            try:
                self._rec_bar.destroy()
            except Exception:
                pass
            self._rec_bar = None
        self._rec_timer_label = None
        self._rec_bg_photo = None

        self.show_toast("Salvando MP4...", "Mixando audio e video", duration_ms=2200)

        def worker():
            out_path = self.recorder.stop()
            if out_path:
                size_mb = round(out_path.stat().st_size / (1024 * 1024), 1)
                mm, ss = divmod(elapsed, 60)
                self._record_history(
                    "video",
                    f"Video • {datetime.now().strftime('%H:%M')}",
                    f"{mm:02d}:{ss:02d} • {size_mb} MB MP4",
                    path=out_path,
                )
                self.root.after(
                    0,
                    lambda: self.show_toast(
                        "Video MP4 salvo (clique para abrir)",
                        f"{out_path.name} • {size_mb} MB",
                        duration_ms=5000,
                        open_path=out_path,
                    ),
                )
            else:
                self.root.after(0, lambda: self.show_toast("Gravacao cancelada", "Nenhum arquivo gerado"))

        threading.Thread(target=worker, daemon=True).start()

    # =========================================================================
    # JANELA DE CONFIGURACOES V2 (TELA 05 DO FIGMA)
    # =========================================================================
    def open_settings(self) -> None:
        if self._settings_win is not None and self._settings_win.winfo_exists():
            self._settings_win.lift()
            self._settings_win.focus_force()
            return

        self.cfg = load_config()
        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} — Configuracoes")
        win.configure(bg=ISLAND_BG)
        win.resizable(False, False)
        win.attributes("-topmost", True)

        wrap = tk.Frame(win, bg=ISLAND_BG, padx=22, pady=20)
        wrap.pack(fill="both", expand=True)

        # Header
        head = tk.Frame(wrap, bg=ISLAND_BG)
        head.pack(fill="x", pady=(0, 14))
        tk.Label(head, text="Configuracoes", bg=ISLAND_BG, fg=TEXT_LIGHT, font=("Segoe UI", 14, "bold")).pack(side="left")
        tk.Label(head, text=f" v{APP_VERSION} ", bg=PILL_IDLE, fg=TEXT_MUTED, font=("Consolas", 8, "bold")).pack(side="right")

        # Bloco 1: Atalhos por ferramenta
        sc_card = tk.Frame(wrap, bg=ISLAND_CARD, padx=14, pady=12)
        sc_card.pack(fill="x", pady=(0, 10))
        tk.Label(sc_card, text="ATALHOS POR FERRAMENTA (WIN + SHIFT + TECLA)", bg=ISLAND_CARD, fg=TEXT_MUTED, font=("Consolas", 8, "bold")).pack(anchor="w", pady=(0, 8))

        key_vars = {
            "hotkey_screenshot": tk.StringVar(value=self.cfg.get("hotkey_screenshot", "S")),
            "hotkey_ocr": tk.StringVar(value=self.cfg.get("hotkey_ocr", "T")),
            "hotkey_record": tk.StringVar(value=self.cfg.get("hotkey_record", "R")),
        }

        for cfg_key, label in [
            ("hotkey_screenshot", "Print (Captura)"),
            ("hotkey_ocr", "Texto (OCR)"),
            ("hotkey_record", "Gravar tela"),
        ]:
            r = tk.Frame(sc_card, bg=ISLAND_CARD)
            r.pack(fill="x", pady=3)
            tk.Label(r, text=label, bg=ISLAND_CARD, fg=TEXT_LIGHT, font=("Segoe UI", 9, "bold")).pack(side="left")
            right = tk.Frame(r, bg=ISLAND_CARD)
            right.pack(side="right")
            tk.Label(right, text="Win + Shift + ", bg=ISLAND_CARD, fg=TEXT_MUTED, font=("Consolas", 9)).pack(side="left")
            ent = tk.Entry(
                right,
                textvariable=key_vars[cfg_key],
                width=3,
                justify="center",
                bg=PILL_HOVER,
                fg=TEXT_LIGHT,
                insertbackground=TEXT_LIGHT,
                relief="flat",
                font=("Consolas", 10, "bold"),
            )
            ent.pack(side="left")

        # Bloco 2: FPS (30fps / 60fps)
        fps_var = tk.IntVar(value=int(self.cfg.get("record_fps", 30)))
        fps_card = tk.Frame(wrap, bg=ISLAND_CARD, padx=14, pady=10)
        fps_card.pack(fill="x", pady=(0, 10))
        tk.Label(fps_card, text="Qualidade de gravacao (FPS)", bg=ISLAND_CARD, fg=TEXT_LIGHT, font=("Segoe UI", 9, "bold")).pack(side="left")
        fps_btns = tk.Frame(fps_card, bg=ISLAND_CARD)
        fps_btns.pack(side="right")
        b30 = tk.Button(fps_btns, text="30fps", relief="flat", bd=0, padx=10, pady=3, font=("Consolas", 9, "bold"), cursor="hand2")
        b60 = tk.Button(fps_btns, text="60fps", relief="flat", bd=0, padx=10, pady=3, font=("Consolas", 9, "bold"), cursor="hand2")

        def refresh_fps():
            v = fps_var.get()
            b30.configure(bg=PILL_ACTIVE if v == 30 else PILL_HOVER, fg=TEXT_DARK if v == 30 else TEXT_MUTED)
            b60.configure(bg=PILL_ACTIVE if v == 60 else PILL_HOVER, fg=TEXT_DARK if v == 60 else TEXT_MUTED)

        b30.configure(command=lambda: (fps_var.set(30), refresh_fps()))
        b60.configure(command=lambda: (fps_var.set(60), refresh_fps()))
        b30.pack(side="left", padx=(0, 4))
        b60.pack(side="left")
        refresh_fps()

        # Bloco 3: Toggles (Autostart + Auto-save)
        autostart_var = tk.BooleanVar(value=bool(self.cfg.get("start_with_windows", False)))
        autosave_var = tk.BooleanVar(value=bool(self.cfg.get("save_screenshots", True)))

        tog_card = tk.Frame(wrap, bg=ISLAND_CARD, padx=14, pady=10)
        tog_card.pack(fill="x", pady=(0, 10))
        tk.Checkbutton(
            tog_card,
            text="Iniciar com o Windows (silencioso na bandeja)",
            variable=autostart_var,
            bg=ISLAND_CARD,
            fg=TEXT_LIGHT,
            selectcolor=ISLAND_BG,
            activebackground=ISLAND_CARD,
            activeforeground=TEXT_LIGHT,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=2)
        tk.Checkbutton(
            tog_card,
            text="Salvar prints automaticamente em Imagens\\ScreenSource",
            variable=autosave_var,
            bg=ISLAND_CARD,
            fg=TEXT_LIGHT,
            selectcolor=ISLAND_BG,
            activebackground=ISLAND_CARD,
            activeforeground=TEXT_LIGHT,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=2)

        # Botoes de acao
        foot = tk.Frame(wrap, bg=ISLAND_BG)
        foot.pack(fill="x", pady=(8, 0))

        def on_save():
            ks = (key_vars["hotkey_screenshot"].get() or "S").strip().upper()[:1]
            kt = (key_vars["hotkey_ocr"].get() or "T").strip().upper()[:1]
            kr = (key_vars["hotkey_record"].get() or "R").strip().upper()[:1]
            self.cfg["hotkey_screenshot"] = ks
            self.cfg["hotkey_ocr"] = kt
            self.cfg["hotkey_record"] = kr
            self.cfg["record_fps"] = fps_var.get()
            self.cfg["save_screenshots"] = bool(autosave_var.get())
            self.cfg["start_with_windows"] = bool(autostart_var.get())
            set_windows_autostart(bool(autostart_var.get()))
            save_config(self.cfg)
            if self._on_hotkeys_changed:
                self._on_hotkeys_changed(ks, kt, kr)
            win.destroy()
            self.show_toast("Configuracoes salvas", f"Atalhos: Win+Shift+{ks} / {kt} / {kr}")

        tk.Button(
            foot,
            text="Salvar alteracoes",
            command=on_save,
            bg=PILL_ACTIVE,
            fg=TEXT_DARK,
            activebackground="#E4E4E7",
            relief="flat",
            bd=0,
            padx=16,
            pady=7,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            foot,
            text="Fechar",
            command=win.destroy,
            bg=PILL_IDLE,
            fg=TEXT_MUTED,
            activebackground=PILL_HOVER,
            relief="flat",
            bd=0,
            padx=14,
            pady=7,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))

        win.update_idletasks()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        ww, wh = win.winfo_reqwidth(), win.winfo_reqheight()
        win.geometry(f"+{(sw - ww) // 2}+{(sh - wh) // 2}")
        self._settings_win = win

    # =========================================================================
    # JANELA DE HISTORICO RAPIDO (TELA 06 DO FIGMA)
    # =========================================================================
    def open_history(self) -> None:
        if self._history_win is not None and self._history_win.winfo_exists():
            self._history_win.destroy()

        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} — Recentes")
        win.configure(bg=ISLAND_BG)
        win.resizable(False, False)
        win.attributes("-topmost", True)

        wrap = tk.Frame(win, bg=ISLAND_BG, padx=18, pady=16)
        wrap.pack(fill="both", expand=True)

        head = tk.Frame(wrap, bg=ISLAND_BG)
        head.pack(fill="x", pady=(0, 12))
        tk.Label(head, text="Recentes", bg=ISLAND_BG, fg=TEXT_LIGHT, font=("Segoe UI", 13, "bold")).pack(side="left")
        tk.Label(head, text=f"{len(self.history)} itens", bg=ISLAND_BG, fg=TEXT_MUTED, font=("Consolas", 9)).pack(side="right")

        if not self.history:
            tk.Label(
                wrap,
                text="Nenhuma captura nesta sessao ainda.\nUse Win+Shift+S, T ou R para comecar.",
                bg=ISLAND_CARD,
                fg=TEXT_MUTED,
                font=("Segoe UI", 9),
                padx=24,
                pady=20,
            ).pack(fill="x")
        else:
            for item in self.history[:6]:
                row = tk.Frame(wrap, bg=ISLAND_CARD, padx=12, pady=8)
                row.pack(fill="x", pady=4)
                left = tk.Frame(row, bg=ISLAND_CARD)
                left.pack(side="left", fill="x", expand=True)
                tk.Label(left, text=item["title"], bg=ISLAND_CARD, fg=TEXT_LIGHT, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
                tk.Label(left, text=item["meta"], bg=ISLAND_CARD, fg=TEXT_MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x")

                def make_action(it=item):
                    if it["kind"] == "ocr" and it.get("text"):
                        copy_text_to_clipboard(it["text"])
                        self.show_toast("Texto recopiado", it["meta"])
                    elif it.get("path") and Path(it["path"]).exists():
                        if it["kind"] == "print":
                            copy_image_to_clipboard(Image.open(it["path"]))
                            self.show_toast("Print recopiado", it["title"], open_path=it["path"])
                        else:
                            subprocess.Popen(["explorer", "/select,", str(it["path"])])

                btn_lbl = "Abrir" if item["kind"] == "video" else "Copiar"
                tk.Button(
                    row,
                    text=btn_lbl,
                    command=make_action,
                    bg=PILL_HOVER,
                    fg=TEXT_LIGHT,
                    activebackground=PILL_ACTIVE,
                    activeforeground=TEXT_DARK,
                    relief="flat",
                    bd=0,
                    padx=10,
                    pady=4,
                    font=("Segoe UI", 8, "bold"),
                    cursor="hand2",
                ).pack(side="right", padx=(12, 0))

        win.update_idletasks()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        ww = max(360, win.winfo_reqwidth())
        wh = win.winfo_reqheight()
        win.geometry(f"{ww}x{wh}+{(sw - ww) // 2}+{(sh - wh) // 2}")
        self._history_win = win

    # =========================================================================
    # TOAST MINI DYNAMIC ISLAND
    # =========================================================================
    def show_toast(self, title: str, message: str, duration_ms: int = 3200, open_path: Path | None = None) -> None:
        if self._toast is not None:
            try:
                self._toast.destroy()
            except Exception:
                pass
            self._toast = None

        w, h = 340, 50
        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.configure(bg=CHROMA_KEY)
        t.attributes("-transparentcolor", CHROMA_KEY)

        canvas = tk.Canvas(t, width=w, height=h, bg=CHROMA_KEY, highlightthickness=0)
        canvas.pack()

        bg_img = _make_rounded_island_image(w, h, 25, ISLAND_BG, ISLAND_BORDER, bg_transparent_key=CHROMA_KEY)
        self._toast_bg_photo = ImageTk.PhotoImage(bg_img, master=t)
        canvas.create_image(0, 0, anchor="nw", image=self._toast_bg_photo)

        frame = tk.Frame(t, bg=ISLAND_BG)
        tk.Label(frame, text=title, bg=ISLAND_BG, fg=TEXT_LIGHT, font=("Segoe UI", 9, "bold")).pack()
        tk.Label(frame, text=message, bg=ISLAND_BG, fg=TEXT_MUTED, font=("Segoe UI", 8)).pack()
        frame.place(x=w // 2, y=h // 2, anchor="center")

        if open_path and open_path.exists():
            def open_folder(_e=None):
                subprocess.Popen(["explorer", "/select,", str(open_path)])
                try:
                    t.destroy()
                except Exception:
                    pass

            for widget in (canvas, frame, *frame.winfo_children()):
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", open_folder)

        sw = self.root.winfo_screenwidth()
        t.geometry(f"{w}x{h}+{max(10, (sw - w) // 2)}+14")
        self._toast = t

        def auto_close():
            if self._toast is t:
                try:
                    t.destroy()
                except Exception:
                    pass
                self._toast = None
                self._toast_bg_photo = None

        self.root.after(duration_ms, auto_close)
