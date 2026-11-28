import subprocess
import threading
import tkinter as tk
from tkinter import ttk
from pathlib import Path
from PIL import Image, ImageDraw, ImageEnhance, ImageGrab, ImageTk

from .audio import AudioDevice, list_audio_devices
from .capture import capture_region, get_virtual_screen_rect
from .config import APP_NAME, load_config, save_config
from .ocr import capture_and_ocr
from .recorder import ScreenRecorder

# Paleta Apple Dynamic Island (Dark)
ISLAND_BG = "#0a0a0c"
ISLAND_BORDER = "#2c2c30"
PILL_IDLE = "#1c1c1f"
PILL_HOVER = "#2c2c30"
PILL_ACTIVE = "#ffffff"
TEXT_LIGHT = "#f5f5f7"
TEXT_DARK = "#0a0a0c"
TEXT_MUTED = "#8e8e93"
APPLE_BLUE = "#0a84ff"
APPLE_RED = "#ff453a"
APPLE_GREEN = "#30d158"
CHROMA_KEY = "#010101"


def _make_rounded_island_image(
    width: int,
    height: int,
    radius: int,
    fill: str,
    border: str,
    bg_transparent_key: str | None = None,
) -> Image.Image:
    """Gera uma capsula arredondada com anti-aliasing 2x (visual Dynamic Island)."""
    scale = 2
    W, H, R = width * scale, height * scale, radius * scale
    if bg_transparent_key:
        # Para Toplevel flutuante com -transparentcolor, usa fundo chroma-key sem alpha parcial nas bordas
        img = Image.new("RGB", (width, height), bg_transparent_key)
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=radius, fill=fill, outline=border, width=1)
        return img

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((1, 1, W - 2, H - 2), radius=R, fill=fill, outline=border, width=scale)
    return img.resize((width, height), Image.Resampling.LANCZOS)


class ScreenSourceUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.cfg = load_config()
        self.recorder = ScreenRecorder()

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
        dark_bg = ImageEnhance.Brightness(raw_bg).enhance(0.58)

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

        # Limpa elementos anteriores da ilha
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
        island_w = 500 if is_record else 460
        island_h = 148 if is_record else 52
        radius = 26

        screen_w = self.root.winfo_screenwidth()
        # Posiciona no centro do monitor principal (compensando offset virtual)
        primary_offset_x = -self._v_left
        primary_offset_y = -self._v_top
        ix = primary_offset_x + max(10, (screen_w - island_w) // 2)
        iy = primary_offset_y + 14

        self._island_rect = (ix, iy, ix + island_w, iy + island_h)

        # Desenha a capsula Dynamic Island suave com anti-aliasing 2x direto no Canvas
        island_img = _make_rounded_island_image(island_w, island_h, radius, ISLAND_BG, ISLAND_BORDER)
        self._island_photo = ImageTk.PhotoImage(island_img, master=self._overlay)
        self._island_canvas_id = self._canvas.create_image(ix, iy, anchor="nw", image=self._island_photo)

        # Linha principal da ilha (botoes de modo)
        top_row = tk.Frame(self._overlay, bg=ISLAND_BG, cursor="arrow")
        self._mode_buttons.clear()

        modes = [
            ("screenshot", "Print"),
            ("ocr", "Texto"),
            ("record", "Gravar"),
        ]
        for key, label in modes:
            active = self._mode == key
            btn = tk.Button(
                top_row,
                text=label,
                command=lambda k=key: self._set_mode(k),
                bg=PILL_ACTIVE if active else PILL_IDLE,
                fg=TEXT_DARK if active else TEXT_LIGHT,
                activebackground=PILL_ACTIVE if active else PILL_HOVER,
                activeforeground=TEXT_DARK if active else TEXT_LIGHT,
                relief="flat",
                bd=0,
                padx=14,
                pady=5,
                font=("SF Pro Text", 9, "bold"),
                cursor="hand2",
            )
            btn.pack(side="left", padx=4)
            self._mode_buttons[key] = btn

        # Separador sutil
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
            pady=5,
            font=("SF Pro Text", 9),
            cursor="hand2",
        ).pack(side="left", padx=3)

        tk.Button(
            top_row,
            text="×",
            command=self.close_selector,
            bg=ISLAND_BG,
            fg=TEXT_MUTED,
            activebackground=APPLE_RED,
            activeforeground=TEXT_LIGHT,
            relief="flat",
            bd=0,
            padx=8,
            pady=3,
            font=("SF Pro Text", 12, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        top_row.place(x=ix + island_w // 2, y=iy + 26, anchor="center")
        self._island_widgets_frame = top_row

        # Area expandida da Dynamic Island no modo Gravar (Microfone + Som do Sistema)
        if is_record:
            audio_box = tk.Frame(self._overlay, bg=ISLAND_BG, cursor="arrow")

            style = ttk.Style(self._overlay)
            style.theme_use("clam")
            style.configure(
                "Island.TCombobox",
                fieldbackground=PILL_IDLE,
                background=PILL_IDLE,
                foreground=TEXT_LIGHT,
                bordercolor=ISLAND_BORDER,
                lightcolor=ISLAND_BORDER,
                darkcolor=ISLAND_BORDER,
                arrowcolor=TEXT_MUTED,
            )
            style.map(
                "Island.TCombobox",
                fieldbackground=[("readonly", PILL_IDLE)],
                foreground=[("readonly", TEXT_LIGHT)],
            )

            # Separador horizontal sutil dentro da ilha expandida
            tk.Frame(audio_box, bg="#1f1f24", height=1, width=island_w - 44).pack(pady=(0, 8))

            # Linha Microfone
            r1 = tk.Frame(audio_box, bg=ISLAND_BG)
            r1.pack(fill="x", pady=(0, 6))
            self._mic_toggle_btn = tk.Button(
                r1,
                text="",
                command=self._toggle_mic,
                relief="flat",
                bd=0,
                width=12,
                pady=3,
                font=("SF Pro Text", 8, "bold"),
                cursor="hand2",
            )
            self._mic_toggle_btn.pack(side="left")

            mic_combo = ttk.Combobox(
                r1,
                textvariable=self._mic_choice_var,
                values=[m.name for m in self._mics] or ["Nenhum microfone"],
                state="readonly",
                width=42,
                style="Island.TCombobox",
            )
            mic_combo.pack(side="left", padx=(8, 0))
            mic_combo.bind("<<ComboboxSelected>>", lambda e: self._persist_audio_prefs())

            # Linha Som do sistema
            r2 = tk.Frame(audio_box, bg=ISLAND_BG)
            r2.pack(fill="x")
            self._sys_toggle_btn = tk.Button(
                r2,
                text="",
                command=self._toggle_sys,
                relief="flat",
                bd=0,
                width=12,
                pady=3,
                font=("SF Pro Text", 8, "bold"),
                cursor="hand2",
            )
            self._sys_toggle_btn.pack(side="left")

            sys_combo = ttk.Combobox(
                r2,
                textvariable=self._sys_choice_var,
                values=[s.name for s in self._systems] or ["Nenhuma saida"],
                state="readonly",
                width=42,
                style="Island.TCombobox",
            )
            sys_combo.pack(side="left", padx=(8, 0))
            sys_combo.bind("<<ComboboxSelected>>", lambda e: self._persist_audio_prefs())

            self._refresh_audio_toggle_styles()
            audio_box.place(x=ix + island_w // 2, y=iy + 96, anchor="center")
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
                bg="#14331d" if on else PILL_IDLE,
                fg=APPLE_GREEN if on else TEXT_MUTED,
                activebackground="#1b4527" if on else PILL_HOVER,
                activeforeground=APPLE_GREEN if on else TEXT_LIGHT,
            )
        if self._sys_toggle_btn:
            on = self._sys_enabled_var.get()
            self._sys_toggle_btn.configure(
                text="● Sistema ON" if on else "○ Sistema OFF",
                bg="#14331d" if on else PILL_IDLE,
                fg=APPLE_GREEN if on else TEXT_MUTED,
                activebackground="#1b4527" if on else PILL_HOVER,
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
                text="", fill=TEXT_LIGHT, anchor="w", font=("SF Pro Text", 9, "bold")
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
        mode = self._mode
        if mode == "screenshot":
            self._do_screenshot(bbox)
        elif mode == "ocr":
            self._do_ocr(bbox)
        elif mode == "record":
            self._start_recording(bbox)

    def _do_screenshot(self, bbox: tuple[int, int, int, int]) -> None:
        def worker():
            try:
                _, path = capture_region(bbox, save_to_disk=bool(self.cfg.get("save_screenshots", True)))
                self.root.after(0, lambda: self.show_toast("Print copiado", "Pronto para colar (Ctrl+V)", open_path=path))
            except Exception as e:
                self.root.after(0, lambda: self.show_toast("Erro no Print", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _do_ocr(self, bbox: tuple[int, int, int, int]) -> None:
        self.show_toast("Extraindo texto...", "Lendo area selecionada", duration_ms=1800)

        def worker():
            try:
                text = capture_and_ocr(bbox)
                if text:
                    preview = text.replace("\n", " ")[:48]
                    if len(text) > 48:
                        preview += "..."
                    self.root.after(0, lambda: self.show_toast("Texto copiado", preview))
                else:
                    self.root.after(0, lambda: self.show_toast("Sem texto", "Tente uma selecao mais nitida"))
            except Exception as e:
                self.root.after(0, lambda: self.show_toast("Erro no OCR", str(e)))

        threading.Thread(target=worker, daemon=True).start()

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
        try:
            self.recorder.start(
                bbox=bbox,
                fps=int(self.cfg.get("record_fps", 30)),
                mic_device=mic,
                system_device=sys_dev,
            )
            self._show_recording_island(mic is not None, sys_dev is not None)
        except Exception as e:
            self.show_toast("Erro ao gravar", str(e))

    def _show_recording_island(self, has_mic: bool, has_sys: bool) -> None:
        """Mini Dynamic Island flutuante no topo durante a gravacao."""
        w, h = 236, 40
        rb = tk.Toplevel(self.root)
        rb.overrideredirect(True)
        rb.attributes("-topmost", True)
        rb.configure(bg=CHROMA_KEY)
        rb.attributes("-transparentcolor", CHROMA_KEY)

        canvas = tk.Canvas(rb, width=w, height=h, bg=CHROMA_KEY, highlightthickness=0)
        canvas.pack()

        bg_img = _make_rounded_island_image(w, h, 20, ISLAND_BG, ISLAND_BORDER, bg_transparent_key=CHROMA_KEY)
        self._rec_bg_photo = ImageTk.PhotoImage(bg_img, master=rb)
        canvas.create_image(0, 0, anchor="nw", image=self._rec_bg_photo)

        inner = tk.Frame(rb, bg=ISLAND_BG)
        tk.Label(inner, text="●", bg=ISLAND_BG, fg=APPLE_RED, font=("Segoe UI", 10, "bold")).pack(side="left", padx=(0, 5))
        self._rec_timer_label = tk.Label(inner, text="00:00", bg=ISLAND_BG, fg=TEXT_LIGHT, font=("Consolas", 10, "bold"))
        self._rec_timer_label.pack(side="left", padx=(0, 8))

        tags = []
        if has_mic:
            tags.append("Mic")
        if has_sys:
            tags.append("Sis")
        if tags:
            tk.Label(inner, text="+".join(tags), bg=ISLAND_BG, fg=TEXT_MUTED, font=("SF Pro Text", 8)).pack(side="left", padx=(0, 8))

        tk.Button(
            inner,
            text="Parar",
            command=self._stop_recording,
            bg=APPLE_RED,
            fg=TEXT_LIGHT,
            activebackground="#d70015",
            activeforeground=TEXT_LIGHT,
            relief="flat",
            bd=0,
            padx=10,
            pady=2,
            font=("SF Pro Text", 8, "bold"),
            cursor="hand2",
        ).pack(side="left")

        inner.place(x=w // 2, y=h // 2, anchor="center")

        screen_w = self.root.winfo_screenwidth()
        rb.geometry(f"{w}x{h}+{max(10, (screen_w - w) // 2)}+14")
        self._rec_bar = rb
        self._tick_timer()

    def _tick_timer(self) -> None:
        if not self.recorder.is_recording or not self._rec_timer_label:
            return
        secs = int(self.recorder.elapsed_seconds)
        mm, ss = divmod(secs, 60)
        self._rec_timer_label.configure(text=f"{mm:02d}:{ss:02d}")
        self._rec_timer_job = self.root.after(250, self._tick_timer)

    def _stop_recording(self) -> None:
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
                self.root.after(
                    0,
                    lambda: self.show_toast(
                        "Video salvo (clique para abrir)",
                        out_path.name,
                        duration_ms=4800,
                        open_path=out_path,
                    ),
                )
            else:
                self.root.after(0, lambda: self.show_toast("Gravacao cancelada", "Nenhum arquivo gerado"))

        threading.Thread(target=worker, daemon=True).start()

    def show_toast(self, title: str, message: str, duration_ms: int = 3200, open_path: Path | None = None) -> None:
        """Notificacao em formato Mini Dynamic Island no topo central da tela."""
        if self._toast is not None:
            try:
                self._toast.destroy()
            except Exception:
                pass
            self._toast = None

        w, h = 320, 48
        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.configure(bg=CHROMA_KEY)
        t.attributes("-transparentcolor", CHROMA_KEY)

        canvas = tk.Canvas(t, width=w, height=h, bg=CHROMA_KEY, highlightthickness=0)
        canvas.pack()

        bg_img = _make_rounded_island_image(w, h, 24, ISLAND_BG, ISLAND_BORDER, bg_transparent_key=CHROMA_KEY)
        self._toast_bg_photo = ImageTk.PhotoImage(bg_img, master=t)
        canvas.create_image(0, 0, anchor="nw", image=self._toast_bg_photo)

        frame = tk.Frame(t, bg=ISLAND_BG)
        tk.Label(frame, text=title, bg=ISLAND_BG, fg=TEXT_LIGHT, font=("SF Pro Text", 9, "bold")).pack()
        tk.Label(frame, text=message, bg=ISLAND_BG, fg=TEXT_MUTED, font=("SF Pro Text", 8)).pack()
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
