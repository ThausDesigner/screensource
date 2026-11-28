import os
import subprocess
import threading
import tkinter as tk
from tkinter import ttk
from pathlib import Path

from .audio import AudioDevice, list_audio_devices
from .capture import capture_region, get_virtual_screen_rect
from .config import APP_NAME, load_config, save_config
from .ocr import capture_and_ocr
from .recorder import ScreenRecorder

BG_DARK = "#18181b"
BG_PANEL = "#222228"
BG_BTN = "#2b2b33"
BG_ACTIVE = "#2563eb"
BG_DANGER = "#dc2626"
FG_TEXT = "#f4f4f5"
FG_MUTED = "#a1a1aa"
BORDER_COLOR = "#3f3f46"


class ScreenSourceUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.cfg = load_config()
        self.recorder = ScreenRecorder()

        self._overlay: tk.Toplevel | None = None
        self._toolbar: tk.Toplevel | None = None
        self._audio_panel: tk.Toplevel | None = None
        self._rec_bar: tk.Toplevel | None = None
        self._toast: tk.Toplevel | None = None

        self._mode = self.cfg.get("last_mode", "screenshot")
        self._mics: list[AudioDevice] = []
        self._systems: list[AudioDevice] = []

        self._mic_enabled_var = tk.BooleanVar(value=bool(self.cfg.get("record_mic_enabled", True)))
        self._sys_enabled_var = tk.BooleanVar(value=bool(self.cfg.get("record_system_enabled", True)))
        self._mic_choice_var = tk.StringVar(value=self.cfg.get("selected_mic_name", ""))
        self._sys_choice_var = tk.StringVar(value=self.cfg.get("selected_system_name", ""))

        self._canvas: tk.Canvas | None = None
        self._rect_id = None
        self._dim_text_id = None
        self._start_x = 0
        self._start_y = 0
        self._v_left = 0
        self._v_top = 0
        self._v_w = 0
        self._v_h = 0

        self._mode_buttons: dict[str, tk.Button] = {}
        self._rec_timer_label: tk.Label | None = None
        self._rec_timer_job = None

    def open_selector(self) -> None:
        if self.recorder.is_recording:
            self._stop_recording()
            return
        if self._overlay is not None:
            self.close_selector()
            return

        self._mics, self._systems = list_audio_devices()
        self._sync_audio_defaults()

        self._v_left, self._v_top, self._v_w, self._v_h = get_virtual_screen_rect()

        # 1. Overlay escuro translúcido cobrindo a tela
        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.attributes("-alpha", 0.28)
        ov.geometry(f"{self._v_w}x{self._v_h}+{self._v_left}+{self._v_top}")
        ov.configure(bg="black", cursor="crosshair")

        canvas = tk.Canvas(ov, bg="black", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        canvas.bind("<ButtonPress-1>", self._on_drag_start)
        canvas.bind("<B1-Motion>", self._on_drag_move)
        canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        ov.bind("<Escape>", lambda e: self.close_selector())
        ov.bind("1", lambda e: self._set_mode("screenshot"))
        ov.bind("2", lambda e: self._set_mode("ocr"))
        ov.bind("3", lambda e: self._set_mode("record"))

        self._overlay = ov
        self._canvas = canvas

        # 2. Barra flutuante no topo (seletor Print / Texto OCR / Gravar)
        self._build_toolbar()
        self.root.after(50, self._raise_panels)

    def _raise_panels(self) -> None:
        if self._toolbar is not None:
            try:
                self._toolbar.lift()
                self._toolbar.attributes("-topmost", True)
                self._toolbar.focus_force()
            except Exception:
                pass
        if self._audio_panel is not None:
            try:
                self._audio_panel.lift()
                self._audio_panel.attributes("-topmost", True)
            except Exception:
                pass

    def _sync_audio_defaults(self) -> None:
        mic_names = [m.name for m in self._mics]
        sys_names = [s.name for s in self._systems]
        if self._mic_choice_var.get() not in mic_names:
            self._mic_choice_var.set(mic_names[0] if mic_names else "Nenhum microfone")
        if self._sys_choice_var.get() not in sys_names:
            self._sys_choice_var.set(sys_names[0] if sys_names else "Nenhuma saida")

    def _build_toolbar(self) -> None:
        tb = tk.Toplevel(self._overlay or self.root)
        tb.overrideredirect(True)
        if self._overlay is not None:
            tb.transient(self._overlay)
        tb.attributes("-topmost", True)
        tb.configure(bg=BORDER_COLOR)
        tb.bind("<Escape>", lambda e: self.close_selector())
        tb.bind("1", lambda e: self._set_mode("screenshot"))
        tb.bind("2", lambda e: self._set_mode("ocr"))
        tb.bind("3", lambda e: self._set_mode("record"))

        inner = tk.Frame(tb, bg=BG_DARK, padx=10, pady=8)
        inner.pack(padx=1, pady=1)

        brand = tk.Label(inner, text=APP_NAME, bg=BG_DARK, fg=FG_MUTED, font=("Segoe UI", 9, "bold"))
        brand.pack(side="left", padx=(2, 10))

        self._mode_buttons.clear()
        modes = [
            ("screenshot", "Print"),
            ("ocr", "Texto (OCR)"),
            ("record", "Gravar"),
        ]
        for key, label in modes:
            btn = tk.Button(
                inner,
                text=label,
                command=lambda k=key: self._set_mode(k),
                bg=BG_ACTIVE if self._mode == key else BG_BTN,
                fg=FG_TEXT,
                activebackground=BG_ACTIVE,
                activeforeground=FG_TEXT,
                relief="flat",
                bd=0,
                padx=12,
                pady=5,
                font=("Segoe UI", 9, "bold"),
                cursor="hand2",
            )
            btn.pack(side="left", padx=3)
            self._mode_buttons[key] = btn

        sep = tk.Frame(inner, bg=BORDER_COLOR, width=1, height=22)
        sep.pack(side="left", padx=8, fill="y")

        full_btn = tk.Button(
            inner,
            text="Tela inteira",
            command=self._execute_fullscreen,
            bg=BG_BTN,
            fg=FG_TEXT,
            activebackground="#3f3f46",
            activeforeground=FG_TEXT,
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        full_btn.pack(side="left", padx=3)

        close_btn = tk.Button(
            inner,
            text="X",
            command=self.close_selector,
            bg=BG_DARK,
            fg=FG_MUTED,
            activebackground=BG_DANGER,
            activeforeground=FG_TEXT,
            relief="flat",
            bd=0,
            padx=8,
            pady=5,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        close_btn.pack(side="left", padx=(6, 0))

        tb.update_idletasks()
        tw = tb.winfo_reqwidth()
        screen_w = self.root.winfo_screenwidth()
        tx = max(10, (screen_w - tw) // 2)
        tb.geometry(f"+{tx}+18")
        tb.lift()
        self._toolbar = tb

        if self._mode == "record":
            self._build_audio_panel()

    def _build_audio_panel(self) -> None:
        if self._audio_panel is not None:
            self._audio_panel.destroy()
            self._audio_panel = None

        ap = tk.Toplevel(self._toolbar or self._overlay or self.root)
        ap.overrideredirect(True)
        if self._toolbar is not None:
            ap.transient(self._toolbar)
        ap.attributes("-topmost", True)
        ap.configure(bg=BORDER_COLOR)
        ap.bind("<Escape>", lambda e: self.close_selector())

        box = tk.Frame(ap, bg=BG_PANEL, padx=12, pady=10)
        box.pack(padx=1, pady=1)

        style = ttk.Style(ap)
        style.theme_use("clam")
        style.configure(
            "SS.TCombobox",
            fieldbackground=BG_BTN,
            background=BG_BTN,
            foreground=FG_TEXT,
            bordercolor=BORDER_COLOR,
            arrowcolor=FG_TEXT,
        )

        # Linha 1: Microfone
        row1 = tk.Frame(box, bg=BG_PANEL)
        row1.pack(fill="x", pady=(0, 6))
        tk.Checkbutton(
            row1,
            text="Microfone",
            variable=self._mic_enabled_var,
            command=self._persist_audio_prefs,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_DARK,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            font=("Segoe UI", 9),
            width=14,
            anchor="w",
        ).pack(side="left")

        mic_combo = ttk.Combobox(
            row1,
            textvariable=self._mic_choice_var,
            values=[m.name for m in self._mics] or ["Nenhum microfone"],
            state="readonly",
            width=36,
            style="SS.TCombobox",
        )
        mic_combo.pack(side="left", padx=(6, 0))
        mic_combo.bind("<<ComboboxSelected>>", lambda e: self._persist_audio_prefs())

        # Linha 2: Som do sistema
        row2 = tk.Frame(box, bg=BG_PANEL)
        row2.pack(fill="x")
        tk.Checkbutton(
            row2,
            text="Som do sistema",
            variable=self._sys_enabled_var,
            command=self._persist_audio_prefs,
            bg=BG_PANEL,
            fg=FG_TEXT,
            selectcolor=BG_DARK,
            activebackground=BG_PANEL,
            activeforeground=FG_TEXT,
            font=("Segoe UI", 9),
            width=14,
            anchor="w",
        ).pack(side="left")

        sys_combo = ttk.Combobox(
            row2,
            textvariable=self._sys_choice_var,
            values=[s.name for s in self._systems] or ["Nenhuma saida"],
            state="readonly",
            width=36,
            style="SS.TCombobox",
        )
        sys_combo.pack(side="left", padx=(6, 0))
        sys_combo.bind("<<ComboboxSelected>>", lambda e: self._persist_audio_prefs())

        hint = tk.Label(
            box,
            text="Arraste na tela para gravar uma regiao ou clique em 'Tela inteira'.",
            bg=BG_PANEL,
            fg=FG_MUTED,
            font=("Segoe UI", 8),
        )
        hint.pack(anchor="w", pady=(8, 0))

        ap.update_idletasks()
        aw = ap.winfo_reqwidth()
        screen_w = self.root.winfo_screenwidth()
        ax = max(10, (screen_w - aw) // 2)
        ap.geometry(f"+{ax}+66")
        ap.lift()
        self._audio_panel = ap

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        self.cfg["last_mode"] = mode
        save_config(self.cfg)
        for key, btn in self._mode_buttons.items():
            btn.configure(bg=BG_ACTIVE if key == mode else BG_BTN)
        if mode == "record":
            self._build_audio_panel()
        elif self._audio_panel is not None:
            self._audio_panel.destroy()
            self._audio_panel = None

    def _persist_audio_prefs(self) -> None:
        self.cfg["record_mic_enabled"] = bool(self._mic_enabled_var.get())
        self.cfg["record_system_enabled"] = bool(self._sys_enabled_var.get())
        self.cfg["selected_mic_name"] = self._mic_choice_var.get()
        self.cfg["selected_system_name"] = self._sys_choice_var.get()
        save_config(self.cfg)

    def close_selector(self) -> None:
        for w in (self._audio_panel, self._toolbar, self._overlay):
            if w is not None:
                try:
                    w.destroy()
                except Exception:
                    pass
        self._audio_panel = None
        self._toolbar = None
        self._overlay = None
        self._canvas = None
        self._rect_id = None
        self._dim_text_id = None

    def _on_drag_start(self, event) -> None:
        self._start_x = event.x
        self._start_y = event.y
        if self._canvas:
            if self._rect_id:
                self._canvas.delete(self._rect_id)
            if self._dim_text_id:
                self._canvas.delete(self._dim_text_id)
            self._rect_id = self._canvas.create_rectangle(
                event.x, event.y, event.x, event.y,
                outline="#60a5fa", width=2, fill="#1d4ed8", stipple="gray12"
            )
            self._dim_text_id = self._canvas.create_text(
                event.x + 8, max(14, event.y - 14),
                text="", fill="#ffffff", anchor="w", font=("Segoe UI", 9, "bold")
            )

    def _on_drag_move(self, event) -> None:
        if self._canvas and self._rect_id:
            self._canvas.coords(self._rect_id, self._start_x, self._start_y, event.x, event.y)
            w = abs(event.x - self._start_x)
            h = abs(event.y - self._start_y)
            if self._dim_text_id:
                self._canvas.coords(
                    self._dim_text_id,
                    min(self._start_x, event.x) + 4,
                    max(14, min(self._start_y, event.y) - 14),
                )
                self._canvas.itemconfig(self._dim_text_id, text=f"{w} x {h}")

    def _on_drag_end(self, event) -> None:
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
                msg = "Print copiado para a area de transferencia."
                self.root.after(0, lambda: self.show_toast("Print salvo", msg, open_path=path))
            except Exception as e:
                self.root.after(0, lambda: self.show_toast("Erro no Print", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _do_ocr(self, bbox: tuple[int, int, int, int]) -> None:
        self.show_toast("ScreenSource OCR", "Extraindo texto da imagem...", duration_ms=2000)

        def worker():
            try:
                text = capture_and_ocr(bbox)
                if text:
                    preview = text.replace("\n", " ")[:75]
                    if len(text) > 75:
                        preview += "..."
                    self.root.after(0, lambda: self.show_toast("Texto copiado (Ctrl+V)", preview))
                else:
                    self.root.after(0, lambda: self.show_toast("Nenhum texto detectado", "Tente selecionar uma area mais nitida."))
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
            self._show_recording_bar(mic is not None, sys_dev is not None)
        except Exception as e:
            self.show_toast("Erro ao gravar", str(e))

    def _show_recording_bar(self, has_mic: bool, has_sys: bool) -> None:
        rb = tk.Toplevel(self.root)
        rb.overrideredirect(True)
        rb.attributes("-topmost", True)
        rb.configure(bg=BORDER_COLOR)

        inner = tk.Frame(rb, bg=BG_DARK, padx=10, pady=6)
        inner.pack(padx=1, pady=1)

        tk.Label(inner, text="●", bg=BG_DARK, fg="#ef4444", font=("Segoe UI", 11, "bold")).pack(side="left", padx=(0, 6))
        self._rec_timer_label = tk.Label(inner, text="00:00", bg=BG_DARK, fg=FG_TEXT, font=("Consolas", 10, "bold"))
        self._rec_timer_label.pack(side="left", padx=(0, 8))

        tags = []
        if has_mic:
            tags.append("Mic")
        if has_sys:
            tags.append("Sistema")
        if tags:
            tk.Label(inner, text="+".join(tags), bg=BG_DARK, fg=FG_MUTED, font=("Segoe UI", 8)).pack(side="left", padx=(0, 10))

        tk.Button(
            inner,
            text="Parar",
            command=self._stop_recording,
            bg=BG_DANGER,
            fg=FG_TEXT,
            activebackground="#b91c1c",
            activeforeground=FG_TEXT,
            relief="flat",
            bd=0,
            padx=12,
            pady=3,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left")

        rb.update_idletasks()
        rw = rb.winfo_reqwidth()
        screen_w = self.root.winfo_screenwidth()
        rb.geometry(f"+{max(10, (screen_w - rw) // 2)}+14")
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

        self.show_toast("Finalizando video...", "Mixando audio e salvando MP4...", duration_ms=2500)

        def worker():
            out_path = self.recorder.stop()
            if out_path:
                self.root.after(
                    0,
                    lambda: self.show_toast(
                        "Gravacao salva (clique para abrir)",
                        out_path.name,
                        duration_ms=5000,
                        open_path=out_path,
                    ),
                )
            else:
                self.root.after(0, lambda: self.show_toast("Gravacao cancelada", "Nenhum arquivo gerado."))

        threading.Thread(target=worker, daemon=True).start()

    def show_toast(self, title: str, message: str, duration_ms: int = 3500, open_path: Path | None = None) -> None:
        if self._toast is not None:
            try:
                self._toast.destroy()
            except Exception:
                pass
            self._toast = None

        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.configure(bg=BORDER_COLOR)

        frame = tk.Frame(t, bg=BG_DARK, padx=14, pady=10)
        frame.pack(padx=1, pady=1)

        tk.Label(frame, text=title, bg=BG_DARK, fg=FG_TEXT, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
        tk.Label(frame, text=message, bg=BG_DARK, fg=FG_MUTED, font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(2, 0))

        if open_path and open_path.exists():
            def open_folder(_e=None):
                subprocess.Popen(["explorer", "/select,", str(open_path)])
                try:
                    t.destroy()
                except Exception:
                    pass

            frame.configure(cursor="hand2")
            for w in (frame, *frame.winfo_children()):
                w.bind("<Button-1>", open_folder)

        t.update_idletasks()
        tw = t.winfo_reqwidth()
        th = t.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        t.geometry(f"+{sw - tw - 20}+{sh - th - 64}")
        self._toast = t

        def auto_close():
            if self._toast is t:
                try:
                    t.destroy()
                except Exception:
                    pass
                self._toast = None

        self.root.after(duration_ms, auto_close)
