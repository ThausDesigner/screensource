import ctypes
from datetime import datetime
import logging
import os
from pathlib import Path
import subprocess
import threading
from typing import Callable

from PIL import Image, ImageEnhance, ImageGrab
from PySide6.QtCore import QMimeData, QObject, QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .audio import AudioDevice, list_audio_devices
from .capture import (
    capture_region,
    copy_file_to_clipboard,
    copy_image_to_clipboard,
    copy_text_to_clipboard,
    get_virtual_screen_rect,
)
from .config import (
    APP_NAME,
    APP_VERSION,
    DOCUMENTS_DIR,
    PICTURES_DIR,
    VIDEOS_DIR,
    get_ocr_history_path,
    load_config,
    save_config,
    set_windows_autostart,
)
from .editor_qt import PostPrintEditor
from .icons import svg_icon, svg_pixmap
from .ocr import append_ocr_history, extract_text_detailed
from .recorder import ScreenRecorder

logger = logging.getLogger("screensource.ui")

WDA_EXCLUDEFROMCAPTURE = 0x00000011

BTN_PRIMARY_CSS = """
QPushButton {
    background-color: #FFFFFF;
    color: #000000;
    border: none;
    border-radius: 16px;
    padding: 0px 16px;
    font-family: "Segoe UI";
    font-size: 12px;
    font-weight: 700;
}
QPushButton:hover {
    background-color: #E4E4E7;
}
"""

BTN_SECONDARY_CSS = """
QPushButton {
    background-color: #1C1C1E;
    color: #F5F5F7;
    border: none;
    border-radius: 16px;
    padding: 0px 15px;
    font-family: "Segoe UI";
    font-size: 12px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #2C2C2E;
}
"""

BTN_MUTED_CSS = """
QPushButton {
    background-color: #1C1C1E;
    color: #A1A1AA;
    border: none;
    border-radius: 16px;
    padding: 0px 15px;
    font-family: "Segoe UI";
    font-size: 12px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #2C2C2E;
    color: #FFFFFF;
}
"""

BTN_DANGER_CSS = """
QPushButton {
    background-color: #2A1212;
    color: #FF453A;
    border: none;
    border-radius: 16px;
    padding: 0px 14px;
    font-family: "Segoe UI";
    font-size: 12px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #FF3B30;
    color: #FFFFFF;
}
"""

BTN_DANGER_CONFIRM_CSS = """
QPushButton {
    background-color: #FF3B30;
    color: #FFFFFF;
    border: none;
    border-radius: 16px;
    padding: 0px 14px;
    font-family: "Segoe UI";
    font-size: 12px;
    font-weight: 700;
}
QPushButton:hover {
    background-color: #D70015;
}
"""

BTN_CLOSE_CSS = """
QPushButton {
    background-color: #1C1C1E;
    border: none;
    border-radius: 15px;
}
QPushButton:hover {
    background-color: #FF3B30;
}
"""


def _active_screen():
    return QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()


def _active_screen_geo() -> QRect:
    scr = _active_screen()
    return scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)


def _active_screen_full_geo() -> QRect:
    scr = _active_screen()
    return scr.geometry() if scr is not None else QRect(0, 0, 1920, 1080)


def _logical_rect_to_physical_bbox(rect: QRect, screen=None) -> tuple[int, int, int, int]:
    scr = screen or QApplication.screenAt(rect.center()) or _active_screen()
    dpr = float(scr.devicePixelRatio() or 1.0) if scr is not None else 1.0
    x1 = int(round(rect.x() * dpr))
    y1 = int(round(rect.y() * dpr))
    x2 = int(round((rect.x() + rect.width()) * dpr))
    y2 = int(round((rect.y() + rect.height()) * dpr))
    return (x1, y1, x2, y2)


def _physical_bbox_to_logical_rect(bbox: tuple[int, int, int, int]) -> QRect:
    x1, y1, x2, y2 = bbox
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    scr = _active_screen()
    for candidate in QApplication.screens():
        g = candidate.geometry()
        dpr = float(candidate.devicePixelRatio() or 1.0)
        px1 = int(round(g.x() * dpr))
        py1 = int(round(g.y() * dpr))
        px2 = int(round((g.x() + g.width()) * dpr))
        py2 = int(round((g.y() + g.height()) * dpr))
        if px1 <= cx <= px2 and py1 <= cy <= py2:
            scr = candidate
            break
    dpr = float(scr.devicePixelRatio() or 1.0) if scr is not None else 1.0
    lx = int(round(x1 / dpr))
    ly = int(round(y1 / dpr))
    lw = max(1, int(round((x2 - x1) / dpr)))
    lh = max(1, int(round((y2 - y1) / dpr)))
    return QRect(lx, ly, lw, lh)


def _active_screen_physical_bbox() -> tuple[int, int, int, int]:
    scr = _active_screen()
    geo = scr.geometry() if scr is not None else QRect(0, 0, 1920, 1080)
    return _logical_rect_to_physical_bbox(geo, screen=scr)


def _exclude_from_capture(widget: QWidget) -> None:
    try:
        hwnd = int(widget.winId())
        if hwnd and hasattr(ctypes, "windll"):
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception as exc:
        logger.debug("SetWindowDisplayAffinity indisponível: %s", exc)


def _pil_to_qpixmap(img: Image.Image) -> QPixmap:
    rgb = img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


def _apply_shadow(widget: QWidget, blur: int = 36, y_offset: int = 12, alpha: int = 150) -> None:
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, y_offset)
    eff.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(eff)


def _format_short_path(path_str: str, default_path: Path) -> str:
    cleaned = path_str.strip()
    if not cleaned:
        text = f"{default_path} (padrão)"
    else:
        text = cleaned
    return text if len(text) <= 46 else "..." + text[-43:]


class AppleSwitch(QWidget):
    """Toggle switch arredondado estilo Apple (#30D158 ON / #3A3A3C OFF)."""

    toggled = Signal(bool)

    def __init__(self, checked: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = checked
        self.setFixedSize(44, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, val: bool) -> None:
        self._checked = bool(val)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._checked = not self._checked
            self.update()
            self.toggled.emit(self._checked)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor("#30D158") if self._checked else QColor("#3A3A3C")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(0, 0, 44, 24, 12, 12)

        knob_x = 22 if self._checked else 2
        p.setBrush(QBrush(QColor("#FFFFFF")))
        p.drawEllipse(knob_x, 2, 20, 20)
        p.end()


class StopCircleButton(QPushButton):
    """Botão circular Stop da Dynamic Island (halo #3B1111 + quadrado arredondado #FF3B30)."""

    def __init__(self, size: int = 40, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self._hovered = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QPushButton { background: transparent; border: none; }")

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        halo = QColor("#541616") if self._hovered else QColor("#3B1111")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(0, 0, self._size, self._size)

        sq = int(self._size * 0.36)
        off = (self._size - sq) // 2
        p.setBrush(QBrush(QColor("#FF3B30")))
        p.drawRoundedRect(off, off, sq, sq, 4, 4)
        p.end()


class LevelTicksWidget(QWidget):
    """Medidor minimalista de nível de áudio RMS com 7 barras."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level = 0.0
        self._enabled = True
        self.setFixedSize(18, 28)

    def set_enabled_state(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._level = 0.0
        self.update()

    def set_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        if abs(clamped - self._level) > 0.01 or (clamped == 0.0 and self._level != 0.0):
            self._level = clamped
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active_bars = int(round(self._level * 7)) if self._enabled else 0
        for i in range(7):
            # Barra 0 = topo (pico), barra 6 = base
            rank_from_bottom = 6 - i
            y = 2 + i * 4
            is_lit = rank_from_bottom < active_bars
            if is_lit:
                if rank_from_bottom >= 6:
                    color = QColor("#FF3B30")
                elif rank_from_bottom >= 4:
                    color = QColor("#FF9F0A")
                else:
                    color = QColor("#30D158")
                w = 14 if rank_from_bottom == active_bars - 1 else 11
            else:
                color = QColor("#3A3A3F" if self._enabled else "#26262A")
                w = 9 if i == 3 else 6
            x = (self.width() - w) // 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(color))
            p.drawRoundedRect(x, y, w, 2, 1, 1)
        p.end()


class RecordingRegionOverlay(QWidget):
    """Borda click-through delimitando a região ativa de gravação (excluída da captura)."""

    def __init__(self, bbox: tuple[int, int, int, int]) -> None:
        super().__init__()
        self._paused = False
        self._border_w = 3
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        logical_rect = _physical_bbox_to_logical_rect(bbox)
        scr = QApplication.screenAt(logical_rect.center()) or _active_screen()
        scr_geo = scr.geometry() if scr is not None else QRect(0, 0, 1920, 1080)

        # Se for tela cheia, desenha dentro dos limites; se região, desenha ao redor
        is_full = (
            abs(logical_rect.width() - scr_geo.width()) <= 4
            and abs(logical_rect.height() - scr_geo.height()) <= 4
        )
        if is_full:
            self.setGeometry(logical_rect)
        else:
            pad = self._border_w + 1
            self.setGeometry(
                logical_rect.x() - pad,
                logical_rect.y() - pad,
                logical_rect.width() + pad * 2,
                logical_rect.height() + pad * 2,
            )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _exclude_from_capture(self)

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor("#FF9F0A") if self._paused else QColor("#FF3B30")
        pen = QPen(color, self._border_w)
        if self._paused:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        m = self._border_w // 2 + 1
        p.drawRoundedRect(m, m, max(1, self.width() - m * 2), max(1, self.height() - m * 2), 6, 6)
        p.end()


class CountdownOverlay(QWidget):
    """Contagem regressiva 3-2-1 opcional antes de iniciar gravação."""

    finished = Signal()
    cancelled = Signal()

    def __init__(self, bbox: tuple[int, int, int, int], start_from: int = 3) -> None:
        super().__init__()
        self._count = max(1, int(start_from))
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(8)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        circle = QFrame()
        circle.setObjectName("CountdownCircle")
        circle.setFixedSize(116, 116)
        circle.setStyleSheet("""
            QFrame#CountdownCircle {
                background-color: rgba(0, 0, 0, 232);
                border: 3px solid #FF3B30;
                border-radius: 58px;
            }
        """)
        _apply_shadow(circle, blur=36, y_offset=10, alpha=170)
        clay = QVBoxLayout(circle)
        clay.setContentsMargins(0, 0, 0, 0)
        self._num_lbl = QLabel(str(self._count))
        self._num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._num_lbl.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 52px; font-weight: 800; background: transparent; border: none; }"
        )
        clay.addWidget(self._num_lbl)
        outer.addWidget(circle, 0, Qt.AlignmentFlag.AlignCenter)

        hint = QLabel("Esc para cancelar")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet(
            "QLabel { background-color: rgba(0, 0, 0, 210); color: #A1A1AA; border: 1px solid #242428; border-radius: 11px; padding: 3px 10px; font-family: 'Segoe UI'; font-size: 10.5px; font-weight: 600; }"
        )
        outer.addWidget(hint, 0, Qt.AlignmentFlag.AlignCenter)

        self.adjustSize()
        logical_rect = _physical_bbox_to_logical_rect(bbox)
        cx = logical_rect.x() + (logical_rect.width() - self.width()) // 2
        cy = logical_rect.y() + (logical_rect.height() - self.height()) // 2
        self.move(cx, cy)

        self._timer = QTimer(self)
        self._timer.setInterval(850)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _exclude_from_capture(self)

    def _tick(self) -> None:
        self._count -= 1
        if self._count <= 0:
            self._timer.stop()
            self.close()
            self.finished.emit()
        else:
            self._num_lbl.setText(str(self._count))

    def cancel(self) -> None:
        self._timer.stop()
        self.close()
        self.cancelled.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()


class _WorkerSignals(QObject):
    screenshot_done = Signal(object, object)
    ocr_done = Signal(str, str)
    ocr_empty = Signal()
    recording_done = Signal(object, int)
    audio_devices_loaded = Signal(object, object)
    error = Signal(str, str)


class CaptureOverlay(QWidget):
    """Overlay fullscreen com tela congelada, recorte iluminado + Dynamic Island v2 no topo."""

    selection_done = Signal(tuple, str)
    cancelled = Signal()
    mode_changed = Signal(str)

    def __init__(
        self,
        initial_mode: str,
        cfg: dict,
        mics: list[AudioDevice],
        systems: list[AudioDevice],
        on_prefs_change: Callable[[], None],
        audio_loading: bool = False,
    ) -> None:
        super().__init__()
        self._mode = initial_mode
        self._cfg = cfg
        self._mics = mics
        self._systems = systems
        self._on_prefs_change = on_prefs_change
        self._audio_loading = audio_loading

        screens = QApplication.screens()
        if screens:
            virt = screens[0].geometry()
            for s in screens[1:]:
                virt = virt.united(s.geometry())
            self._v_left, self._v_top, self._v_w, self._v_h = virt.x(), virt.y(), virt.width(), virt.height()
        else:
            self._v_left, self._v_top, self._v_w, self._v_h = get_virtual_screen_rect()

        raw_img = ImageGrab.grab(all_screens=True)
        dark_img = ImageEnhance.Brightness(raw_img).enhance(0.54)
        self._raw_pm = _pil_to_qpixmap(raw_img)
        self._dark_pm = _pil_to_qpixmap(dark_img)

        self._dragging = False
        self._start_pt = QPoint()
        self._curr_pt = QPoint()
        self._expanded_picker: str | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setGeometry(self._v_left, self._v_top, self._v_w, self._v_h)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        self._island = QFrame(self)
        self._island.setObjectName("DynamicIsland")
        self._island.setCursor(Qt.CursorShape.ArrowCursor)
        _apply_shadow(self._island, blur=40, y_offset=14, alpha=170)

        self._build_island_ui()

    def set_audio_devices(self, mics: list[AudioDevice], systems: list[AudioDevice]) -> None:
        self._mics = mics
        self._systems = systems
        self._audio_loading = False
        if self._mode == "record":
            self._build_island_ui()

    def _build_island_ui(self) -> None:
        old_layout = self._island.layout()
        if old_layout is not None:
            while old_layout.count():
                item = old_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            QWidget().setLayout(old_layout)

        is_rec = self._mode == "record"
        radius = 28 if is_rec else 27

        self._island.setStyleSheet(f"""
            QFrame#DynamicIsland {{
                background-color: #000000;
                border: 1px solid #242428;
                border-radius: {radius}px;
            }}
        """)

        main_lay = QVBoxLayout(self._island)
        main_lay.setContentsMargins(12, 9, 12, 12 if is_rec else 9)
        main_lay.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(7)

        modes = [
            ("screenshot", "Print", "print", "#FFFFFF"),
            ("ocr", "Texto", "ocr", "#FFFFFF"),
            ("record", "Gravar", "cam", "#FF3B30"),
        ]
        for key, label, icon_name, idle_icon_color in modes:
            active = self._mode == key
            btn = QPushButton(f"  {label}")
            btn.setFixedHeight(34)
            btn.setStyleSheet("""
                QPushButton {
                    background-color: #FFFFFF; color: #000000; border: none; border-radius: 17px;
                    padding: 0px 15px; font-family: "Segoe UI"; font-size: 12px; font-weight: 700;
                }
            """ if active else """
                QPushButton {
                    background-color: #1C1C1E; color: #F5F5F7; border: none; border-radius: 17px;
                    padding: 0px 15px; font-family: "Segoe UI"; font-size: 12px; font-weight: 600;
                }
                QPushButton:hover { background-color: #2C2C2E; }
            """)
            btn.setIcon(svg_icon(icon_name, "#000000" if active else idle_icon_color, 15))
            btn.setIconSize(QSize(15, 15))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self._switch_mode(k))
            top_row.addWidget(btn)

        sep = QFrame()
        sep.setFixedSize(1, 20)
        sep.setStyleSheet("QFrame { background-color: #2C2C30; border: none; }")
        top_row.addWidget(sep)

        btn_full = QPushButton("  Tela cheia")
        btn_full.setFixedHeight(34)
        btn_full.setStyleSheet("""
            QPushButton {
                background-color: #1C1C1E; color: #F5F5F7; border: none; border-radius: 17px;
                padding: 0px 14px; font-family: "Segoe UI"; font-size: 12px; font-weight: 600;
            }
            QPushButton:hover { background-color: #2C2C2E; }
        """)
        btn_full.setIcon(svg_icon("fullscreen", "#F5F5F7", 14))
        btn_full.setIconSize(QSize(14, 14))
        btn_full.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_full.clicked.connect(self._capture_fullscreen)
        top_row.addWidget(btn_full)

        btn_close = QPushButton()
        btn_close.setFixedSize(34, 34)
        btn_close.setStyleSheet("""
            QPushButton { background-color: #1C1C1E; border: none; border-radius: 17px; }
            QPushButton:hover { background-color: #FF3B30; }
        """)
        btn_close.setIcon(svg_icon("close", "#8E8E93", 13))
        btn_close.setIconSize(QSize(13, 13))
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self._cancel)
        top_row.addWidget(btn_close)

        main_lay.addLayout(top_row)

        if is_rec:
            hsep = QFrame()
            hsep.setFixedHeight(1)
            hsep.setStyleSheet("QFrame { background-color: #1F1F24; border: none; }")
            main_lay.addWidget(hsep)

            mic_opts = (
                [m.name for m in self._mics]
                if self._mics
                else (["Carregando dispositivos..."] if self._audio_loading else ["Nenhum microfone"])
            )
            sys_opts = (
                [s.name for s in self._systems]
                if self._systems
                else (["Carregando dispositivos..."] if self._audio_loading else ["Nenhuma saída"])
            )

            main_lay.addWidget(self._build_audio_row(
                "mic",
                "Microfone",
                "mic",
                "record_mic_enabled",
                "selected_mic_name",
                mic_opts,
            ))
            main_lay.addWidget(self._build_audio_row(
                "sys",
                "Som do Sistema",
                "speaker",
                "record_system_enabled",
                "selected_system_name",
                sys_opts,
            ))

        self._island.adjustSize()
        scr = _active_screen_geo()
        ix = (scr.x() - self._v_left) + (scr.width() - self._island.width()) // 2
        iy = (scr.y() - self._v_top) + 14
        self._island.move(ix, iy)
        self._island.raise_()

    def _build_audio_row(
        self,
        picker_id: str,
        title: str,
        icon_name: str,
        enabled_key: str,
        selected_key: str,
        options: list[str],
    ) -> QFrame:
        wrap = QFrame()
        wrap.setObjectName("AudioCard")
        wrap.setStyleSheet("QFrame#AudioCard { background-color: #141417; border-radius: 16px; border: none; }")
        wlay = QVBoxLayout(wrap)
        wlay.setContentsMargins(10, 8, 10, 8)
        wlay.setSpacing(6)

        row_lay = QHBoxLayout()
        row_lay.setSpacing(10)

        enabled = bool(self._cfg.get(enabled_key, True))
        saved = self._cfg.get(selected_key, "")
        if saved not in options:
            saved = options[0]
            if not self._audio_loading and options[0] not in ("Nenhum microfone", "Nenhuma saída"):
                self._cfg[selected_key] = saved

        tog_btn = QPushButton()
        tog_btn.setFixedSize(34, 34)
        tog_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bg = "#30D158" if enabled else "#2C2C2E"
        ic = "#000000" if enabled else "#8E8E93"
        tog_btn.setStyleSheet(f"QPushButton {{ background-color: {bg}; border: none; border-radius: 17px; }}")
        tog_btn.setIcon(svg_icon(icon_name, ic, 16))
        tog_btn.setIconSize(QSize(16, 16))
        tog_btn.clicked.connect(lambda _=False: self._toggle_audio_flag(enabled_key))
        row_lay.addWidget(tog_btn)

        info_btn = QPushButton()
        info_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        info_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 10px; } "
            "QPushButton:hover { background-color: #1C1C20; }"
        )
        info_lay = QHBoxLayout(info_btn)
        info_lay.setContentsMargins(4, 2, 6, 2)
        info_lay.setSpacing(8)

        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        l1 = QLabel(title)
        l1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }"
        )
        short_dev = saved if len(saved) <= 38 else saved[:38] + "..."
        l2 = QLabel(short_dev if enabled else "Desativado (mudo)")
        l2.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10.5px; background: transparent; border: none; }"
        )
        tcol.addWidget(l1)
        tcol.addWidget(l2)
        info_lay.addLayout(tcol)
        info_lay.addStretch()

        chev = QLabel()
        chev.setPixmap(svg_pixmap("chevron", "#8E8E93", 14))
        chev.setStyleSheet("QLabel { background: transparent; border: none; }")
        info_lay.addWidget(chev)

        info_btn.setMinimumWidth(370)
        info_btn.setFixedHeight(38)
        info_btn.clicked.connect(lambda _=False, pid=picker_id: self._toggle_picker(pid))
        row_lay.addWidget(info_btn, 1)
        wlay.addLayout(row_lay)

        if self._expanded_picker == picker_id:
            sep = QFrame()
            sep.setFixedHeight(1)
            sep.setStyleSheet("QFrame { background-color: #242428; border: none; }")
            wlay.addWidget(sep)

            for opt in options:
                is_sel = opt == saved and enabled
                opt_btn = QPushButton()
                opt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                opt_btn.setFixedHeight(34)
                opt_bg = "#1C1C20" if is_sel else "transparent"
                opt_btn.setStyleSheet(
                    f"QPushButton {{ background-color: {opt_bg}; border: none; border-radius: 10px; }} "
                    "QPushButton:hover { background-color: #26262A; }"
                )
                olay = QHBoxLayout(opt_btn)
                olay.setContentsMargins(10, 4, 10, 4)
                olay.setSpacing(8)
                olbl = QLabel(opt if len(opt) <= 44 else opt[:44] + "...")
                olbl.setStyleSheet(
                    f"QLabel {{ color: {'#FFFFFF' if is_sel else '#A1A1AA'}; font-family: 'Segoe UI'; font-size: 11px; "
                    f"font-weight: {'600' if is_sel else '400'}; background: transparent; border: none; }}"
                )
                olay.addWidget(olbl)
                olay.addStretch()
                if is_sel:
                    chk = QLabel()
                    chk.setPixmap(svg_pixmap("check", "#30D158", 14))
                    chk.setStyleSheet("QLabel { background: transparent; border: none; }")
                    olay.addWidget(chk)
                opt_btn.clicked.connect(lambda _=False, k=selected_key, ek=enabled_key, v=opt: self._pick_device(k, ek, v))
                wlay.addWidget(opt_btn)

        return wrap

    def _toggle_audio_flag(self, enabled_key: str) -> None:
        self._cfg[enabled_key] = not bool(self._cfg.get(enabled_key, True))
        self._on_prefs_change()
        self._build_island_ui()

    def _toggle_picker(self, picker_id: str) -> None:
        self._expanded_picker = None if self._expanded_picker == picker_id else picker_id
        self._build_island_ui()

    def _pick_device(self, selected_key: str, enabled_key: str, value: str) -> None:
        if value in ("Carregando dispositivos...", "Nenhum microfone", "Nenhuma saída"):
            self._expanded_picker = None
            self._build_island_ui()
            return
        self._cfg[selected_key] = value
        self._cfg[enabled_key] = True
        self._expanded_picker = None
        self._on_prefs_change()
        self._build_island_ui()

    def _switch_mode(self, mode: str) -> None:
        if mode == self._mode:
            return
        self._mode = mode
        self._expanded_picker = None
        self._cfg["last_mode"] = mode
        self._on_prefs_change()
        self._build_island_ui()
        self.mode_changed.emit(mode)

    def switch_mode_external(self, mode: str) -> None:
        self._switch_mode(mode)

    def _capture_fullscreen(self) -> None:
        bbox = _active_screen_physical_bbox()
        self.unsetCursor()
        self.close()
        self.selection_done.emit(bbox, self._mode)

    def _cancel(self) -> None:
        self.unsetCursor()
        self.close()
        self.cancelled.emit()

    def keyPressEvent(self, event) -> None:
        k = event.key()
        if k == Qt.Key.Key_Escape:
            self._cancel()
        elif k == Qt.Key.Key_1:
            self._switch_mode("screenshot")
        elif k == Qt.Key.Key_2:
            self._switch_mode("ocr")
        elif k == Qt.Key.Key_3:
            self._switch_mode("record")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if self._island.geometry().contains(pos):
                return
            self._dragging = True
            self._start_pt = pos
            self._curr_pt = pos
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._curr_pt = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            rect = QRect(self._start_pt, self._curr_pt).normalized()
            if rect.width() >= 10 and rect.height() >= 10:
                global_logical = QRect(
                    rect.x() + self._v_left,
                    rect.y() + self._v_top,
                    rect.width(),
                    rect.height(),
                )
                bbox = _logical_rect_to_physical_bbox(global_logical)
                self.unsetCursor()
                self.close()
                self.selection_done.emit(bbox, self._mode)
            else:
                self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        target_rect = self.rect()
        p.drawPixmap(target_rect, self._dark_pm)

        if self._dragging:
            rect = QRect(self._start_pt, self._curr_pt).normalized()
            if rect.width() > 2 and rect.height() > 2:
                sx = self._raw_pm.width() / max(1, self.width())
                sy = self._raw_pm.height() / max(1, self.height())
                src_rect = QRect(
                    int(round(rect.x() * sx)),
                    int(round(rect.y() * sy)),
                    max(1, int(round(rect.width() * sx))),
                    max(1, int(round(rect.height() * sy))),
                )
                p.drawPixmap(rect, self._raw_pm, src_rect)

                p.setPen(QPen(QColor("#0A84FF"), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(rect)

                p.setPen(QPen(QColor("#0A84FF"), 1.5))
                p.setBrush(QBrush(QColor("#FFFFFF")))
                for cx, cy in [
                    (rect.left(), rect.top()),
                    (rect.right(), rect.top()),
                    (rect.left(), rect.bottom()),
                    (rect.right(), rect.bottom()),
                ]:
                    p.drawEllipse(QPoint(cx, cy), 4, 4)

                dim_txt = f"{src_rect.width()} × {src_rect.height()}"
                font = QFont("Consolas", 9, QFont.Weight.Bold)
                p.setFont(font)
                fm = p.fontMetrics()
                tw = fm.horizontalAdvance(dim_txt) + 18
                th = 24
                bx = rect.left()
                by = max(12, rect.top() - th - 8)
                p.setPen(QPen(QColor("#2C2C30"), 1))
                p.setBrush(QBrush(QColor("#000000")))
                p.drawRoundedRect(bx, by, tw, th, 12, 12)
                p.setPen(QColor("#FFFFFF"))
                p.drawText(QRect(bx, by, tw, th), Qt.AlignmentFlag.AlignCenter, dim_txt)
        p.end()


class RecordingIsland(QWidget):
    """Dynamic Island horizontal de gravação ativa (excluída da captura, arrastável, pause/cancel)."""

    stop_clicked = Signal()
    pause_toggled = Signal()
    cancel_clicked = Signal()

    def __init__(self, fps: int, has_mic: bool, has_sys: bool) -> None:
        super().__init__()
        self._drag_pos: QPoint | None = None
        self._paused = False
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 22)

        pill = QFrame()
        pill.setObjectName("RecPill")
        pill.setStyleSheet("QFrame#RecPill { background-color: #000000; border: 1px solid #242428; border-radius: 28px; }")
        _apply_shadow(pill, blur=30, y_offset=10, alpha=150)

        lay = QHBoxLayout(pill)
        lay.setContentsMargins(16, 8, 10, 8)
        lay.setSpacing(10)

        self._dot = QLabel("●")
        self._dot.setStyleSheet("QLabel { color: #FF3B30; font-size: 13px; border: none; background: transparent; }")
        lay.addWidget(self._dot)

        self._timer_lbl = QLabel("00:00:00")
        self._timer_lbl.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Consolas'; font-size: 15px; font-weight: 700; border: none; background: transparent; }"
        )
        lay.addWidget(self._timer_lbl)

        self._mic_ticks = LevelTicksWidget()
        self._mic_ticks.set_enabled_state(has_mic)
        self._mic_ticks.setToolTip("Nível do microfone" if has_mic else "Microfone desativado")
        lay.addWidget(self._mic_ticks)

        meta = [f"{fps}fps"]
        if has_mic:
            meta.append("Mic")
        if has_sys:
            meta.append("Sis")
        self._meta_text = " · ".join(meta)
        self._meta_lbl = QLabel(self._meta_text)
        self._meta_lbl.setStyleSheet(
            "QLabel { color: #A1A1AA; font-family: 'Consolas'; font-size: 11px; border: none; background: transparent; }"
        )
        lay.addWidget(self._meta_lbl)

        self._sys_ticks = LevelTicksWidget()
        self._sys_ticks.set_enabled_state(has_sys)
        self._sys_ticks.setToolTip("Nível do som do sistema" if has_sys else "Som do sistema desativado")
        lay.addWidget(self._sys_ticks)

        self._pause_btn = QPushButton("❚❚")
        self._pause_btn.setFixedSize(34, 34)
        self._pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pause_btn.setToolTip("Pausar gravação")
        self._pause_btn.setStyleSheet("""
            QPushButton {
                background-color: #1C1C1E; color: #FFFFFF; border: none; border-radius: 17px;
                font-family: "Segoe UI"; font-size: 11px; font-weight: 700;
            }
            QPushButton:hover { background-color: #2C2C2E; }
        """)
        self._pause_btn.clicked.connect(self.pause_toggled.emit)
        lay.addWidget(self._pause_btn)

        self._cancel_btn = QPushButton()
        self._cancel_btn.setFixedSize(34, 34)
        self._cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel_btn.setToolTip("Cancelar e descartar gravação")
        self._cancel_btn.setIcon(svg_icon("close", "#A1A1AA", 12))
        self._cancel_btn.setIconSize(QSize(12, 12))
        self._cancel_btn.setStyleSheet("""
            QPushButton { background-color: #1C1C1E; border: none; border-radius: 17px; }
            QPushButton:hover { background-color: #3A1A1A; }
        """)
        self._cancel_btn.clicked.connect(self.cancel_clicked.emit)
        lay.addWidget(self._cancel_btn)

        stop_btn = StopCircleButton(40)
        stop_btn.setToolTip("Parar e salvar MP4")
        stop_btn.clicked.connect(self.stop_clicked.emit)
        lay.addWidget(stop_btn)

        outer.addWidget(pill)
        self.adjustSize()

        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _exclude_from_capture(self)

    def set_elapsed(self, seconds: int | float) -> None:
        total = max(0, int(seconds))
        hh, rem = divmod(total, 3600)
        mm, ss = divmod(rem, 60)
        self._timer_lbl.setText(f"{hh:02d}:{mm:02d}:{ss:02d}")

    def set_audio_levels(self, mic_level: float, sys_level: float) -> None:
        self._mic_ticks.set_level(mic_level)
        self._sys_ticks.set_level(sys_level)

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        if self._paused:
            self._dot.setStyleSheet("QLabel { color: #FF9F0A; font-size: 13px; border: none; background: transparent; }")
            self._meta_lbl.setText("Pausado")
            self._pause_btn.setText("▶")
            self._pause_btn.setToolTip("Retomar gravação")
            self._pause_btn.setStyleSheet("""
                QPushButton {
                    background-color: #30D158; color: #000000; border: none; border-radius: 17px;
                    font-family: "Segoe UI"; font-size: 12px; font-weight: 700;
                }
                QPushButton:hover { background-color: #34E060; }
            """)
            self.set_audio_levels(0.0, 0.0)
        else:
            self._dot.setStyleSheet("QLabel { color: #FF3B30; font-size: 13px; border: none; background: transparent; }")
            self._meta_lbl.setText(self._meta_text)
            self._pause_btn.setText("❚❚")
            self._pause_btn.setToolTip("Pausar gravação")
            self._pause_btn.setStyleSheet("""
                QPushButton {
                    background-color: #1C1C1E; color: #FFFFFF; border: none; border-radius: 17px;
                    font-family: "Segoe UI"; font-size: 11px; font-weight: 700;
                }
                QPushButton:hover { background-color: #2C2C2E; }
            """)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class OcrResultIsland(QWidget):
    """Ilha expandida de texto coletado OCR com visualização completa, hover-pause e histórico."""

    def __init__(
        self,
        text: str,
        language_tag: str = "",
        history_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._text = text
        self._history_path = Path(history_path) if history_path is not None else None
        self._drag_pos: QPoint | None = None
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 22)

        card = QFrame()
        card.setObjectName("OcrCard")
        card.setFixedWidth(480)
        card.setStyleSheet("QFrame#OcrCard { background-color: #000000; border: 1px solid #242428; border-radius: 26px; }")
        _apply_shadow(card, blur=36, y_offset=12, alpha=165)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        ic = QLabel()
        ic.setFixedSize(32, 32)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(svg_pixmap("ocr", "#000000", 15))
        ic.setStyleSheet("QLabel { background-color: #FFFFFF; border-radius: 16px; border: none; }")
        head.addWidget(ic)

        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        t1 = QLabel("Texto coletado (OCR)")
        t1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 13px; font-weight: 700; border: none; background: transparent; }"
        )
        lang_suffix = f" • {language_tag}" if language_tag else ""
        t2 = QLabel(f"Windows OCR Offline{lang_suffix}")
        t2.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10.5px; border: none; background: transparent; }"
        )
        tcol.addWidget(t1)
        tcol.addWidget(t2)
        head.addLayout(tcol)
        head.addStretch()

        badge = QLabel("✓ Copiado")
        badge.setStyleSheet(
            "QLabel { background-color: #14331D; color: #30D158; border-radius: 11px; padding: 4px 10px; "
            "font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; border: none; }"
        )
        head.addWidget(badge)
        lay.addLayout(head)

        self._text_edit = QPlainTextEdit(text.strip())
        self._text_edit.setReadOnly(True)
        self._text_edit.setMinimumHeight(88)
        self._text_edit.setMaximumHeight(230)
        self._text_edit.setStyleSheet("""
            QPlainTextEdit {
                background-color: #141417;
                color: #E4E4E7;
                border: 1px solid #27272A;
                border-radius: 14px;
                padding: 10px 12px;
                font-family: 'Consolas';
                font-size: 11.5px;
                selection-background-color: #0A84FF;
                selection-color: #FFFFFF;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 4px 2px 4px 0px;
            }
            QScrollBar::handle:vertical {
                background: #3A3A3F;
                border-radius: 3px;
                min-height: 20px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
        """)
        lay.addWidget(self._text_edit)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        btn_copy = QPushButton("  Copiar novamente")
        btn_copy.setFixedHeight(32)
        btn_copy.setIcon(svg_icon("copy", "#000000", 13))
        btn_copy.setIconSize(QSize(13, 13))
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.setStyleSheet(BTN_PRIMARY_CSS)
        btn_copy.clicked.connect(lambda: (copy_text_to_clipboard(self._text), self.close()))
        foot.addWidget(btn_copy)

        if self._history_path is not None:
            btn_hist = QPushButton("Abrir histórico")
            btn_hist.setFixedHeight(32)
            btn_hist.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_hist.setStyleSheet(BTN_SECONDARY_CSS)
            btn_hist.clicked.connect(self._open_history)
            foot.addWidget(btn_hist)

        btn_close = QPushButton("Fechar")
        btn_close.setFixedHeight(32)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(BTN_MUTED_CSS)
        btn_close.clicked.connect(self.close)
        foot.addWidget(btn_close)
        foot.addStretch()
        lay.addLayout(foot)

        outer.addWidget(card)
        self.adjustSize()

        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)

        self._auto_close_timer = QTimer(self)
        self._auto_close_timer.setSingleShot(True)
        self._auto_close_timer.timeout.connect(self.close)
        self._auto_close_timer.start(8000)

    def _open_history(self) -> None:
        if self._history_path is None:
            return
        try:
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            target = self._history_path if self._history_path.exists() else self._history_path.parent
            os.startfile(str(target))
        except Exception as exc:
            logger.warning("Falha ao abrir histórico OCR: %s", exc)
        self.close()

    def enterEvent(self, event) -> None:
        self._auto_close_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._auto_close_timer.start(5000)
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class VideoResultIsland(QWidget):
    """Caixa pós-gravação com Copiar arquivo, Reproduzir, Abrir pasta e Excluir."""

    copied = Signal(object)
    deleted = Signal(object)

    def __init__(self, video_path: Path, elapsed: int, size_mb: float, auto_copied: bool = True) -> None:
        super().__init__()
        self._video_path = Path(video_path)
        self._drag_pos: QPoint | None = None
        self._delete_armed = False
        self._delete_reset_timer = QTimer(self)
        self._delete_reset_timer.setSingleShot(True)
        self._delete_reset_timer.timeout.connect(self._disarm_delete)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 22)

        card = QFrame()
        card.setObjectName("VideoResultCard")
        card.setFixedWidth(500)
        card.setStyleSheet("QFrame#VideoResultCard { background-color: #000000; border: 1px solid #242428; border-radius: 26px; }")
        _apply_shadow(card, blur=36, y_offset=12, alpha=165)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        ic = QLabel()
        ic.setFixedSize(32, 32)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(svg_pixmap("cam", "#FFFFFF", 15))
        ic.setStyleSheet("QLabel { background-color: #FF3B30; border-radius: 16px; border: none; }")
        head.addWidget(ic)

        mm, ss = divmod(max(0, int(elapsed)), 60)
        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        t1 = QLabel("Vídeo gravado")
        t1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 13px; font-weight: 700; border: none; background: transparent; }"
        )
        t2 = QLabel(f"{mm:02d}:{ss:02d} • {size_mb} MB • MP4")
        t2.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10.5px; border: none; background: transparent; }"
        )
        tcol.addWidget(t1)
        tcol.addWidget(t2)
        head.addLayout(tcol)
        head.addStretch()

        badge_text = "✓ Copiado automaticamente" if auto_copied else "✓ Salvo"
        badge = QLabel(badge_text)
        badge.setStyleSheet(
            "QLabel { background-color: #14331D; color: #30D158; border-radius: 11px; padding: 4px 10px; "
            "font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; border: none; }"
        )
        head.addWidget(badge)
        lay.addLayout(head)

        info_box = QFrame()
        info_box.setObjectName("VideoInfoBox")
        info_box.setStyleSheet("QFrame#VideoInfoBox { background-color: #141417; border: 1px solid #27272A; border-radius: 14px; }")
        ib_lay = QVBoxLayout(info_box)
        ib_lay.setContentsMargins(14, 10, 14, 10)
        ib_lay.setSpacing(2)

        name_lbl = QLabel(self._video_path.name)
        name_lbl.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; border: none; background: transparent; }"
        )
        path_lbl = QLabel(str(self._video_path.parent))
        path_lbl.setWordWrap(True)
        path_lbl.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 10.5px; border: none; background: transparent; }"
        )
        ib_lay.addWidget(name_lbl)
        ib_lay.addWidget(path_lbl)
        lay.addWidget(info_box)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        btn_copy = QPushButton("  Copiar arquivo")
        btn_copy.setFixedHeight(34)
        btn_copy.setIcon(svg_icon("copy", "#000000", 13))
        btn_copy.setIconSize(QSize(13, 13))
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.setStyleSheet(BTN_PRIMARY_CSS)
        btn_copy.clicked.connect(self._on_copy_clicked)
        foot.addWidget(btn_copy)

        btn_play = QPushButton("Reproduzir")
        btn_play.setFixedHeight(34)
        btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_play.setStyleSheet(BTN_SECONDARY_CSS)
        btn_play.clicked.connect(self._on_play_clicked)
        foot.addWidget(btn_play)

        btn_folder = QPushButton("Abrir pasta")
        btn_folder.setFixedHeight(34)
        btn_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_folder.setStyleSheet(BTN_SECONDARY_CSS)
        btn_folder.clicked.connect(self._on_open_folder)
        foot.addWidget(btn_folder)

        self._btn_delete = QPushButton("Excluir")
        self._btn_delete.setFixedHeight(34)
        self._btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_delete.setStyleSheet(BTN_DANGER_CSS)
        self._btn_delete.clicked.connect(self._on_delete_clicked)
        foot.addWidget(self._btn_delete)

        btn_close = QPushButton()
        btn_close.setFixedSize(34, 34)
        btn_close.setIcon(svg_icon("close", "#8E8E93", 12))
        btn_close.setIconSize(QSize(12, 12))
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setToolTip("Fechar")
        btn_close.setStyleSheet("""
            QPushButton { background-color: #1C1C1E; border: none; border-radius: 17px; }
            QPushButton:hover { background-color: #2C2C2E; }
        """)
        btn_close.clicked.connect(self.close)
        foot.addWidget(btn_close)
        lay.addLayout(foot)

        outer.addWidget(card)
        self.adjustSize()

        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)

    def _copy_video(self) -> bool:
        ok = False
        try:
            ok = copy_file_to_clipboard(self._video_path)
        except Exception:
            ok = False
        if not ok:
            try:
                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(str(self._video_path.resolve()))])
                QApplication.clipboard().setMimeData(mime)
                ok = True
            except Exception:
                ok = False
        return ok

    def _on_copy_clicked(self) -> None:
        self._copy_video()
        self.copied.emit(self._video_path)
        self.close()

    def _on_play_clicked(self) -> None:
        if self._video_path.exists():
            try:
                os.startfile(str(self._video_path))
            except Exception as exc:
                logger.warning("Falha ao reproduzir vídeo: %s", exc)
        self.close()

    def _on_open_folder(self) -> None:
        if self._video_path.exists():
            subprocess.Popen(["explorer", "/select,", str(self._video_path)])
        self.close()

    def _disarm_delete(self) -> None:
        self._delete_armed = False
        self._btn_delete.setText("Excluir")
        self._btn_delete.setStyleSheet(BTN_DANGER_CSS)

    def _on_delete_clicked(self) -> None:
        if not self._delete_armed:
            self._delete_armed = True
            self._btn_delete.setText("Confirmar?")
            self._btn_delete.setStyleSheet(BTN_DANGER_CONFIRM_CSS)
            self._delete_reset_timer.start(4000)
            return
        self._delete_reset_timer.stop()
        try:
            if self._video_path.exists():
                self._video_path.unlink()
        except Exception as exc:
            logger.warning("Falha ao excluir vídeo %s: %s", self._video_path, exc)
        self.deleted.emit(self._video_path)
        self.close()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._on_copy_clicked()
        elif event.key() == Qt.Key.Key_C and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._on_copy_clicked()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class ToastIsland(QWidget):
    """Mini Dynamic Island de notificação no topo central."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        accent: str = "#30D158",
        icon_name: str = "check",
        open_path: Path | None = None,
        duration_ms: int = 3400,
    ) -> None:
        super().__init__()
        self._open_path = open_path
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 22)

        pill = QFrame()
        pill.setObjectName("ToastPill")
        pill.setStyleSheet("QFrame#ToastPill { background-color: #000000; border: 1px solid #242428; border-radius: 26px; }")
        _apply_shadow(pill, blur=30, y_offset=10, alpha=150)
        if open_path and open_path.exists():
            pill.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(pill)
        lay.setContentsMargins(10, 9, 18, 9)
        lay.setSpacing(12)

        ic = QLabel()
        ic.setFixedSize(32, 32)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic_color = "#000000" if accent in ("#30D158", "#FFFFFF", "#FF9F0A") else "#FFFFFF"
        ic.setPixmap(svg_pixmap(icon_name, ic_color, 15))
        ic.setStyleSheet(f"QLabel {{ background-color: {accent}; border-radius: 16px; border: none; }}")
        lay.addWidget(ic)

        tc = QVBoxLayout()
        tc.setSpacing(1)
        l1 = QLabel(title)
        l1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12.5px; font-weight: 700; border: none; background: transparent; }"
        )
        l2 = QLabel(subtitle)
        l2.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 11px; border: none; background: transparent; }"
        )
        tc.addWidget(l1)
        tc.addWidget(l2)
        lay.addLayout(tc)

        outer.addWidget(pill)
        self.adjustSize()

        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)
        if duration_ms > 0:
            QTimer.singleShot(duration_ms, self.close)

    def mousePressEvent(self, event) -> None:
        if self._open_path and self._open_path.exists():
            subprocess.Popen(["explorer", "/select,", str(self._open_path)])
        self.close()


class SettingsDialog(QWidget):
    """Janela de Configurações com pastas separadas, validação de atalhos e restaurar padrão."""

    saved = Signal(str, str, str)

    def __init__(self, cfg: dict) -> None:
        super().__init__()
        self._cfg = cfg
        self._drag_pos: QPoint | None = None
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 24)

        card = QFrame()
        card.setObjectName("SettingsCard")
        card.setFixedWidth(500)
        card.setStyleSheet("QFrame#SettingsCard { background-color: #000000; border: 1px solid #242428; border-radius: 28px; }")
        _apply_shadow(card, blur=42, y_offset=14, alpha=180)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(10)
        ic = QLabel()
        ic.setFixedSize(30, 30)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(svg_pixmap("gear", "#FFFFFF", 15))
        ic.setStyleSheet("QLabel { background-color: #1C1C1E; border-radius: 15px; border: none; }")
        head.addWidget(ic)

        title = QLabel("Configurações")
        title.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 16px; font-weight: 700; border: none; background: transparent; }"
        )
        head.addWidget(title)
        head.addStretch()

        ver = QLabel(f"v{APP_VERSION}")
        ver.setStyleSheet(
            "QLabel { background-color: #1C1C1E; color: #8E8E93; border-radius: 10px; padding: 3px 9px; "
            "font-family: 'Consolas'; font-size: 10px; font-weight: 700; border: none; }"
        )
        head.addWidget(ver)

        btn_x = QPushButton()
        btn_x.setFixedSize(30, 30)
        btn_x.setIcon(svg_icon("close", "#8E8E93", 12))
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.setStyleSheet(BTN_CLOSE_CSS)
        btn_x.clicked.connect(self.close)
        head.addWidget(btn_x)
        lay.addLayout(head)

        sc_card = QFrame()
        sc_card.setObjectName("ShortcutsCard")
        sc_card.setStyleSheet("QFrame#ShortcutsCard { background-color: #141417; border-radius: 16px; border: none; }")
        sc_lay = QVBoxLayout(sc_card)
        sc_lay.setContentsMargins(14, 10, 14, 10)
        sc_lay.setSpacing(6)

        sh = QHBoxLayout()
        sh_l = QLabel("ATALHOS POR FERRAMENTA")
        sh_l.setStyleSheet(
            "QLabel { color: #636366; font-family: 'Consolas'; font-size: 10px; font-weight: 700; background: transparent; border: none; }"
        )
        sh_r = QLabel("Win + Shift + letra")
        sh_r.setStyleSheet(
            "QLabel { color: #636366; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }"
        )
        sh.addWidget(sh_l)
        sh.addStretch()
        sh.addWidget(sh_r)
        sc_lay.addLayout(sh)

        self._key_inputs: dict[str, QLineEdit] = {}
        for cfg_key, default_key, label, icon_name, ic_color, ic_bg in [
            ("hotkey_screenshot", "S", "Print (Captura)", "print", "#FFFFFF", "#26262A"),
            ("hotkey_ocr", "T", "Texto (OCR)", "ocr", "#FFFFFF", "#26262A"),
            ("hotkey_record", "R", "Gravar tela", "cam", "#FF3B30", "#2A1212"),
        ]:
            r = QHBoxLayout()
            r.setSpacing(8)
            badge_ic = QLabel()
            badge_ic.setFixedSize(24, 24)
            badge_ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge_ic.setPixmap(svg_pixmap(icon_name, ic_color, 12))
            badge_ic.setStyleSheet(f"QLabel {{ background-color: {ic_bg}; border-radius: 12px; border: none; }}")
            r.addWidget(badge_ic)

            lbl = QLabel(label)
            lbl.setStyleSheet(
                "QLabel { color: #F4F4F5; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }"
            )
            r.addWidget(lbl)
            r.addStretch()

            prefix = QLabel("Win + Shift +")
            prefix.setStyleSheet(
                "QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 11px; background: transparent; border: none; }"
            )
            r.addWidget(prefix)

            inp = QLineEdit(str(self._cfg.get(cfg_key, default_key)))
            inp.setMaxLength(1)
            inp.setFixedSize(34, 26)
            inp.setAlignment(Qt.AlignmentFlag.AlignCenter)
            inp.setStyleSheet(
                "QLineEdit { background-color: #26262A; color: #FFFFFF; border: 1px solid #3A3A3F; border-radius: 8px; "
                "font-family: 'Consolas'; font-size: 11.5px; font-weight: 700; }"
            )
            r.addWidget(inp)
            self._key_inputs[cfg_key] = inp
            sc_lay.addLayout(r)

        lay.addWidget(sc_card)

        self._fps = int(self._cfg.get("record_fps", 30))
        fps_card = QFrame()
        fps_card.setObjectName("FpsCard")
        fps_card.setStyleSheet("QFrame#FpsCard { background-color: #141417; border-radius: 15px; border: none; }")
        fps_lay = QHBoxLayout(fps_card)
        fps_lay.setContentsMargins(14, 9, 14, 9)

        ft = QVBoxLayout()
        ft.setSpacing(1)
        ft1 = QLabel("Qualidade de gravação")
        ft1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }"
        )
        ft2 = QLabel("MP4 H.264 • Ultrafast (leve em 8 GB)")
        ft2.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }"
        )
        ft.addWidget(ft1)
        ft.addWidget(ft2)
        fps_lay.addLayout(ft)
        fps_lay.addStretch()

        seg_box = QFrame()
        seg_box.setObjectName("SegBox")
        seg_box.setStyleSheet("QFrame#SegBox { background-color: #26262A; border-radius: 15px; border: none; }")
        seg_lay = QHBoxLayout(seg_box)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(4)
        self._b30 = QPushButton("30fps")
        self._b60 = QPushButton("60fps")
        self._b30.setFixedHeight(24)
        self._b60.setFixedHeight(24)
        self._b30.setCursor(Qt.CursorShape.PointingHandCursor)
        self._b60.setCursor(Qt.CursorShape.PointingHandCursor)
        self._b30.clicked.connect(lambda: self._set_fps(30))
        self._b60.clicked.connect(lambda: self._set_fps(60))
        seg_lay.addWidget(self._b30)
        seg_lay.addWidget(self._b60)
        self._refresh_fps_btns()
        fps_lay.addWidget(seg_box)
        lay.addWidget(fps_card)

        self._sw_autostart = AppleSwitch(bool(self._cfg.get("start_with_windows", False)))
        lay.addWidget(self._make_switch_row("Iniciar com o Windows", "Roda silencioso na bandeja", self._sw_autostart))

        self._sw_autosave = AppleSwitch(bool(self._cfg.get("save_screenshots", True)))
        lay.addWidget(self._make_switch_row("Salvar prints automaticamente", "Salva PNG ao copiar ou confirmar no editor", self._sw_autosave))

        self._sw_ocr_history = AppleSwitch(bool(self._cfg.get("save_ocr_history", True)))
        lay.addWidget(self._make_switch_row("Salvar histórico de textos (OCR)", "Registra textos extraídos em ocr_history.md", self._sw_ocr_history))

        self._sw_countdown = AppleSwitch(bool(self._cfg.get("record_countdown", False)))
        lay.addWidget(self._make_switch_row("Contagem regressiva (3-2-1)", "Exibe contagem antes de iniciar a gravação", self._sw_countdown))

        # Pastas separadas: Prints, Vídeos, Histórico OCR
        self._dir_values: dict[str, str] = {
            "pictures_dir": str(self._cfg.get("pictures_dir", "")).strip(),
            "videos_dir": str(self._cfg.get("videos_dir", "")).strip(),
            "documents_dir": str(self._cfg.get("documents_dir", "")).strip(),
        }
        self._dir_labels: dict[str, QLabel] = {}
        self._dir_defaults: dict[str, Path] = {
            "pictures_dir": PICTURES_DIR,
            "videos_dir": VIDEOS_DIR,
            "documents_dir": DOCUMENTS_DIR,
        }

        dirs_card = QFrame()
        dirs_card.setObjectName("DirsCard")
        dirs_card.setStyleSheet("QFrame#DirsCard { background-color: #141417; border-radius: 16px; border: none; }")
        dirs_lay = QVBoxLayout(dirs_card)
        dirs_lay.setContentsMargins(14, 10, 14, 10)
        dirs_lay.setSpacing(8)

        dh = QLabel("PASTAS DE ARMAZENAMENTO")
        dh.setStyleSheet(
            "QLabel { color: #636366; font-family: 'Consolas'; font-size: 10px; font-weight: 700; background: transparent; border: none; }"
        )
        dirs_lay.addWidget(dh)

        for cfg_key, title_txt in [
            ("pictures_dir", "Prints (PNG)"),
            ("videos_dir", "Vídeos (MP4)"),
            ("documents_dir", "Histórico OCR (.md)"),
        ]:
            dirs_lay.addLayout(self._make_dir_row(cfg_key, title_txt, self._dir_defaults[cfg_key]))

        lay.addWidget(dirs_card)

        self._err_lbl = QLabel("")
        self._err_lbl.setWordWrap(True)
        self._err_lbl.setVisible(False)
        self._err_lbl.setStyleSheet(
            "QLabel { color: #FF453A; background-color: #2A1212; border: 1px solid #541616; border-radius: 10px; "
            "padding: 6px 10px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; }"
        )
        lay.addWidget(self._err_lbl)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        btn_save = QPushButton("Salvar alterações")
        btn_save.setFixedHeight(34)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(BTN_PRIMARY_CSS.replace("16px", "17px"))
        btn_save.clicked.connect(self._on_save)
        foot.addWidget(btn_save)

        btn_reset = QPushButton("Restaurar padrão")
        btn_reset.setFixedHeight(34)
        btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset.setStyleSheet(BTN_SECONDARY_CSS.replace("16px", "17px"))
        btn_reset.clicked.connect(self._on_restore_defaults)
        foot.addWidget(btn_reset)

        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(34)
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(BTN_MUTED_CSS.replace("16px", "17px"))
        btn_cancel.clicked.connect(self.close)
        foot.addWidget(btn_cancel)
        foot.addStretch()
        lay.addLayout(foot)

        outer.addWidget(card)
        self.adjustSize()
        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + max(8, (scr.height() - self.height()) // 2))

    def _make_dir_row(self, cfg_key: str, title: str, default_path: Path) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        dc = QVBoxLayout()
        dc.setSpacing(1)
        dl1 = QLabel(title)
        dl1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 11.5px; font-weight: 600; background: transparent; border: none; }"
        )
        sub = QLabel(_format_short_path(self._dir_values[cfg_key], default_path))
        sub.setToolTip(self._dir_values[cfg_key] or str(default_path))
        sub.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 9.5px; background: transparent; border: none; }"
        )
        dc.addWidget(dl1)
        dc.addWidget(sub)
        self._dir_labels[cfg_key] = sub
        row.addLayout(dc, 1)

        btn = QPushButton("  Alterar")
        btn.setFixedHeight(26)
        btn.setIcon(svg_icon("folder", "#FFFFFF", 12))
        btn.setIconSize(QSize(12, 12))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            "QPushButton { background-color: #26262A; color: #FFFFFF; border: none; border-radius: 10px; "
            "padding: 0px 10px; font-family: 'Segoe UI'; font-size: 10.5px; font-weight: 600; } "
            "QPushButton:hover { background-color: #3A3A3F; }"
        )
        btn.clicked.connect(lambda _=False, k=cfg_key, t=title: self._pick_dir(k, t))
        row.addWidget(btn)
        return row

    def _make_switch_row(self, title: str, sub: str, sw: AppleSwitch) -> QFrame:
        card = QFrame()
        card.setObjectName("SwitchCard")
        card.setStyleSheet("QFrame#SwitchCard { background-color: #141417; border-radius: 15px; border: none; }")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 8, 14, 8)
        tc = QVBoxLayout()
        tc.setSpacing(1)
        l1 = QLabel(title)
        l1.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }"
        )
        l2 = QLabel(sub)
        l2.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }"
        )
        tc.addWidget(l1)
        tc.addWidget(l2)
        lay.addLayout(tc)
        lay.addStretch()
        lay.addWidget(sw)
        return card

    def _set_fps(self, val: int) -> None:
        self._fps = val
        self._refresh_fps_btns()

    def _refresh_fps_btns(self) -> None:
        active_css = (
            "QPushButton { background-color: #FFFFFF; color: #000000; border: none; border-radius: 12px; "
            "padding: 0px 12px; font-family: 'Consolas'; font-size: 10.5px; font-weight: 700; }"
        )
        idle_css = (
            "QPushButton { background-color: transparent; color: #A1A1AA; border: none; border-radius: 12px; "
            "padding: 0px 12px; font-family: 'Consolas'; font-size: 10.5px; font-weight: 600; }"
        )
        self._b30.setStyleSheet(active_css if self._fps == 30 else idle_css)
        self._b60.setStyleSheet(active_css if self._fps == 60 else idle_css)

    def _pick_dir(self, cfg_key: str, title: str) -> None:
        initial = self._dir_values[cfg_key] or str(self._dir_defaults[cfg_key])
        chosen = QFileDialog.getExistingDirectory(self, f"Escolher pasta — {title}", initial)
        if chosen:
            self._dir_values[cfg_key] = chosen
            lbl = self._dir_labels[cfg_key]
            lbl.setText(_format_short_path(chosen, self._dir_defaults[cfg_key]))
            lbl.setToolTip(chosen)

    def _on_restore_defaults(self) -> None:
        self._key_inputs["hotkey_screenshot"].setText("S")
        self._key_inputs["hotkey_ocr"].setText("T")
        self._key_inputs["hotkey_record"].setText("R")
        self._set_fps(30)
        self._sw_autostart.setChecked(False)
        self._sw_autosave.setChecked(True)
        self._sw_ocr_history.setChecked(True)
        self._sw_countdown.setChecked(False)
        for cfg_key, default_path in self._dir_defaults.items():
            self._dir_values[cfg_key] = ""
            lbl = self._dir_labels[cfg_key]
            lbl.setText(_format_short_path("", default_path))
            lbl.setToolTip(str(default_path))
        self._err_lbl.setVisible(False)
        self._err_lbl.setText("")

    def _validate_hotkeys(self) -> tuple[bool, str, tuple[str, str, str]]:
        ks = self._key_inputs["hotkey_screenshot"].text().strip().upper()
        kt = self._key_inputs["hotkey_ocr"].text().strip().upper()
        kr = self._key_inputs["hotkey_record"].text().strip().upper()
        keys = (ks, kt, kr)
        for ch in keys:
            if len(ch) != 1 or not (ch.isascii() and ch.isalpha()):
                return False, "Use apenas letras de A a Z nos atalhos (uma letra por ferramenta).", keys
        if len(set(keys)) != 3:
            return False, "Os atalhos de Print, Texto (OCR) e Gravar precisam usar letras diferentes.", keys
        return True, "", keys

    def _on_save(self) -> None:
        ok, err_msg, (ks, kt, kr) = self._validate_hotkeys()
        if not ok:
            self._err_lbl.setText(err_msg)
            self._err_lbl.setVisible(True)
            self.adjustSize()
            return
        self._err_lbl.setVisible(False)
        self._cfg["hotkey_screenshot"] = ks
        self._cfg["hotkey_ocr"] = kt
        self._cfg["hotkey_record"] = kr
        self._cfg["record_fps"] = self._fps
        self._cfg["save_screenshots"] = self._sw_autosave.isChecked()
        self._cfg["start_with_windows"] = self._sw_autostart.isChecked()
        self._cfg["save_ocr_history"] = self._sw_ocr_history.isChecked()
        self._cfg["record_countdown"] = self._sw_countdown.isChecked()
        self._cfg["pictures_dir"] = self._dir_values["pictures_dir"]
        self._cfg["videos_dir"] = self._dir_values["videos_dir"]
        self._cfg["documents_dir"] = self._dir_values["documents_dir"]
        self._cfg.pop("output_dir", None)
        set_windows_autostart(self._sw_autostart.isChecked())
        save_config(self._cfg)
        self.saved.emit(ks, kt, kr)
        self.close()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class HistoryDialog(QWidget):
    """Janela de Histórico Rápido com scroll para todos os itens e fechamento por Esc."""

    def __init__(self, history: list[dict], on_toast: Callable[[str, str, Path | None], None]) -> None:
        super().__init__()
        self._drag_pos: QPoint | None = None
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 24)

        card = QFrame()
        card.setObjectName("HistoryCard")
        card.setFixedWidth(410)
        card.setStyleSheet("QFrame#HistoryCard { background-color: #000000; border: 1px solid #242428; border-radius: 26px; }")
        _apply_shadow(card, blur=38, y_offset=12, alpha=175)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("Histórico recente")
        t.setStyleSheet(
            "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 15px; font-weight: 700; border: none; background: transparent; }"
        )
        head.addWidget(t)
        head.addStretch()
        cnt_lbl = "1 item" if len(history) == 1 else f"{len(history)} itens"
        cnt = QLabel(cnt_lbl)
        cnt.setStyleSheet(
            "QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 10.5px; border: none; background: transparent; }"
        )
        head.addWidget(cnt)

        bx = QPushButton()
        bx.setFixedSize(28, 28)
        bx.setIcon(svg_icon("close", "#8E8E93", 11))
        bx.setCursor(Qt.CursorShape.PointingHandCursor)
        bx.setStyleSheet(
            "QPushButton { background-color: #1C1C1E; border: none; border-radius: 14px; } "
            "QPushButton:hover { background-color: #FF3B30; }"
        )
        bx.clicked.connect(self.close)
        head.addWidget(bx)
        lay.addLayout(head)

        if not history:
            empty = QLabel("Nenhuma captura nesta sessão.\nUse Win+Shift+S, T ou R para começar.")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(
                "QLabel { background-color: #141417; color: #8E8E93; border-radius: 16px; padding: 22px; "
                "font-family: 'Segoe UI'; font-size: 11.5px; border: none; }"
            )
            lay.addWidget(empty)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setStyleSheet("""
                QScrollArea { background: transparent; border: none; }
                QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0px; }
                QScrollBar::handle:vertical { background: #3A3A3F; border-radius: 3px; min-height: 24px; }
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            """)

            list_container = QWidget()
            list_container.setStyleSheet("background: transparent;")
            list_lay = QVBoxLayout(list_container)
            list_lay.setContentsMargins(0, 0, 4, 0)
            list_lay.setSpacing(8)

            for item in history:
                row = QFrame()
                row.setObjectName("HistoryRow")
                row.setStyleSheet("QFrame#HistoryRow { background-color: #141417; border-radius: 16px; border: none; }")
                rl = QHBoxLayout(row)
                rl.setContentsMargins(10, 10, 10, 10)
                rl.setSpacing(10)

                kind = item["kind"]
                ic_bg = "#FFFFFF" if kind == "ocr" else ("#FF3B30" if kind == "video" else "#26262A")
                ic_fg = "#000000" if kind == "ocr" else "#FFFFFF"
                ic_key = "ocr" if kind == "ocr" else ("cam" if kind == "video" else "print")

                ic = QLabel()
                ic.setFixedSize(32, 32)
                ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ic.setPixmap(svg_pixmap(ic_key, ic_fg, 14))
                ic.setStyleSheet(f"QLabel {{ background-color: {ic_bg}; border-radius: 16px; border: none; }}")
                rl.addWidget(ic)

                tc = QVBoxLayout()
                tc.setSpacing(1)
                l1 = QLabel(item["title"])
                l1.setStyleSheet(
                    "QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }"
                )
                l2 = QLabel(item["meta"])
                l2.setStyleSheet(
                    "QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }"
                )
                tc.addWidget(l1)
                tc.addWidget(l2)
                rl.addLayout(tc)
                rl.addStretch()

                def make_act(_checked=False, it=item):
                    try:
                        if it["kind"] == "ocr" and it.get("text"):
                            copy_text_to_clipboard(it["text"])
                            on_toast("Texto recopiado", it["meta"], None)
                        elif it.get("path") and Path(it["path"]).exists():
                            if it["kind"] == "print":
                                with Image.open(it["path"]) as im:
                                    copy_image_to_clipboard(im.copy())
                                on_toast("Print recopiado", it["title"], Path(it["path"]))
                            else:
                                subprocess.Popen(["explorer", "/select,", str(it["path"])])
                    except Exception as exc:
                        logger.warning("Erro ao executar ação do histórico: %s", exc)

                btn = QPushButton("Abrir" if kind == "video" else "Copiar")
                btn.setFixedHeight(28)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet(
                    "QPushButton { background-color: #26262A; color: #FFFFFF; border: none; border-radius: 14px; "
                    "padding: 0px 14px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; } "
                    "QPushButton:hover { background-color: #FFFFFF; color: #000000; }"
                )
                btn.clicked.connect(make_act)
                rl.addWidget(btn)
                list_lay.addWidget(row)

            list_lay.addStretch()
            scroll.setWidget(list_container)
            visible_rows = min(len(history), 6)
            scroll.setFixedHeight(min(420, visible_rows * 62 + 8))
            lay.addWidget(scroll)

        outer.addWidget(card)
        self.adjustSize()
        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + (scr.height() - self.height()) // 2)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class ScreenSourceController(QObject):
    """Orquestra Overlay, Editor, OCR, Gravação, Configurações, Histórico e Toasts em Qt 6."""

    def __init__(self, on_hotkeys_changed: Callable[[str, str, str], None] | None = None) -> None:
        super().__init__()
        self._on_hotkeys_changed = on_hotkeys_changed
        self.cfg = load_config()
        self.recorder = ScreenRecorder()
        self.history: list[dict] = []

        self._overlay: CaptureOverlay | None = None
        self._editor: PostPrintEditor | None = None
        self._rec_island: RecordingIsland | None = None
        self._region_overlay: RecordingRegionOverlay | None = None
        self._countdown_overlay: CountdownOverlay | None = None
        self._ocr_island: OcrResultIsland | None = None
        self._video_island: VideoResultIsland | None = None
        self._toast: ToastIsland | None = None
        self._settings_dlg: SettingsDialog | None = None
        self._history_dlg: HistoryDialog | None = None

        self._mics: list[AudioDevice] = []
        self._systems: list[AudioDevice] = []
        self._audio_loaded = False
        self._audio_loading = False

        self._rec_timer = QTimer(self)
        self._rec_timer.setInterval(100)
        self._rec_timer.timeout.connect(self._tick_recording)

        self._signals = _WorkerSignals()
        self._signals.screenshot_done.connect(self._on_screenshot_done)
        self._signals.ocr_done.connect(self._on_ocr_done)
        self._signals.ocr_empty.connect(self._on_ocr_empty)
        self._signals.recording_done.connect(self._on_recording_done)
        self._signals.audio_devices_loaded.connect(self._on_audio_devices_loaded)
        self._signals.error.connect(self._on_worker_error)

    def _close_toast(self) -> None:
        if self._toast is not None:
            self._toast.close()
            self._toast = None

    def _on_worker_error(self, title: str, message: str) -> None:
        logger.error("%s: %s", title, message)
        self.show_toast(title, message, kind="error", duration_ms=5000)

    def _load_audio_devices_async(self) -> None:
        if self._audio_loading:
            return
        self._audio_loading = True

        def worker():
            try:
                mics, systems = list_audio_devices()
            except Exception as exc:
                logger.warning("Falha ao listar dispositivos de áudio: %s", exc)
                mics, systems = [], []
            self._signals.audio_devices_loaded.emit(mics, systems)

        threading.Thread(target=worker, daemon=True).start()

    def _on_audio_devices_loaded(self, mics: list[AudioDevice], systems: list[AudioDevice]) -> None:
        self._mics = mics
        self._systems = systems
        self._audio_loaded = True
        self._audio_loading = False
        if self._overlay is not None and self._overlay.isVisible():
            self._overlay.set_audio_devices(mics, systems)

    def open_selector(self, initial_mode: str | None = None) -> None:
        if self._countdown_overlay is not None and self._countdown_overlay.isVisible():
            if initial_mode in (None, "record"):
                self._countdown_overlay.cancel()
            return

        if self.recorder.is_recording:
            if initial_mode in (None, "record"):
                self.stop_recording()
            else:
                rec_key = self.cfg.get("hotkey_record", "R")
                self.show_toast(
                    "Gravação em andamento",
                    f"Use Win+Shift+{rec_key} ou o botão Stop para encerrar",
                    kind="info",
                    duration_ms=2600,
                )
            return

        if self._overlay is not None and self._overlay.isVisible():
            if initial_mode:
                self._overlay.switch_mode_external(initial_mode)
                return
            self._overlay.close()
            self._overlay = None
            return

        mode = initial_mode if initial_mode in ("screenshot", "ocr", "record") else self.cfg.get("last_mode", "screenshot")
        self.cfg["last_mode"] = mode
        save_config(self.cfg)

        # Print instantâneo: captura a tela ativa inteira (com DPI físico) e abre no editor sem salvar antes de confirmar
        if mode == "screenshot":
            bbox = _active_screen_physical_bbox()
            self._do_screenshot(bbox)
            return

        need_audio_refresh = (mode == "record") or (not self._audio_loaded)
        ov = CaptureOverlay(
            mode,
            self.cfg,
            self._mics,
            self._systems,
            lambda: save_config(self.cfg),
            audio_loading=(mode == "record" and not self._audio_loaded),
        )
        ov.selection_done.connect(self._handle_selection)
        ov.cancelled.connect(self._clear_overlay)
        ov.mode_changed.connect(self._on_overlay_mode_changed)
        self._overlay = ov
        ov.show()
        ov.activateWindow()
        ov.raise_()

        if need_audio_refresh:
            self._load_audio_devices_async()

    def _on_overlay_mode_changed(self, mode: str) -> None:
        if mode == "record":
            self._load_audio_devices_async()

    def _clear_overlay(self) -> None:
        self._overlay = None

    def _handle_selection(self, bbox: tuple[int, int, int, int], mode: str) -> None:
        self._overlay = None
        QTimer.singleShot(110, lambda: self._run_action(bbox, mode))

    def _run_action(self, bbox: tuple[int, int, int, int], mode: str) -> None:
        if mode == "screenshot":
            self._do_screenshot(bbox)
        elif mode == "ocr":
            self._do_ocr(bbox)
        elif mode == "record":
            self._start_recording(bbox)

    def _add_history(self, kind: str, title: str, meta: str, path: Path | None = None, text: str | None = None) -> None:
        self.history.insert(0, {"kind": kind, "title": title, "meta": meta, "path": path, "text": text})
        if len(self.history) > 12:
            self.history.pop()

    def _do_screenshot(self, bbox: tuple[int, int, int, int]) -> None:
        def worker():
            try:
                # P0.6: auto_save=False para não deixar PNG órfão se o usuário cancelar com Esc/X
                img, path = capture_region(bbox, auto_save=False, cfg=self.cfg)
                self._signals.screenshot_done.emit(img, path)
            except Exception as e:
                logger.exception("Erro ao capturar print")
                self._signals.error.emit("Erro no Print", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_editor_confirmed(self, pil_img, saved_path) -> None:
        try:
            w, h = pil_img.size
            p = Path(saved_path) if saved_path else None
            self._add_history("print", f"Print • {datetime.now().strftime('%H:%M')}", f"{w}×{h} PNG", path=p)
        except Exception as exc:
            logger.debug("Falha ao registrar print no histórico: %s", exc)

    def _on_screenshot_done(self, pil_img, path) -> None:
        if self._editor is not None:
            self._editor.close()
        ed = PostPrintEditor(pil_img, path, self.cfg)
        ed.saved_or_copied.connect(lambda t, m, p: self.show_toast(t, m, "#30D158", "check", open_path=p))
        if hasattr(ed, "copied"):
            ed.copied.connect(self._on_editor_confirmed)
        ed.request_ocr.connect(self._run_ocr_on_image)
        self._editor = ed
        ed.show()
        ed.activateWindow()

    def _run_ocr_on_image(self, pil_img) -> None:
        self.show_toast("Extraindo texto...", "Windows OCR offline", "#FFFFFF", "ocr", duration_ms=0)

        def worker():
            try:
                text, err, lang = extract_text_detailed(pil_img)
                if err:
                    self._signals.error.emit("Erro no OCR", err)
                    return
                if text:
                    copy_text_to_clipboard(text)
                    if self.cfg.get("save_ocr_history", True):
                        append_ocr_history(text, self.cfg, source="Editor")
                    short = text.replace("\n", " ")[:40]
                    self._add_history("ocr", f"OCR • {datetime.now().strftime('%H:%M')}", short, text=text)
                    self._signals.ocr_done.emit(text, lang)
                else:
                    self._signals.ocr_empty.emit()
            except Exception as e:
                logger.exception("Erro no OCR a partir do editor")
                self._signals.error.emit("Erro no OCR", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _do_ocr(self, bbox: tuple[int, int, int, int]) -> None:
        self.show_toast("Extraindo texto...", "Windows OCR offline", "#FFFFFF", "ocr", duration_ms=0)

        def worker():
            try:
                img = ImageGrab.grab(bbox=bbox, all_screens=True)
                text, err, lang = extract_text_detailed(img)
                if err:
                    self._signals.error.emit("Erro no OCR", err)
                    return
                if text:
                    copy_text_to_clipboard(text)
                    if self.cfg.get("save_ocr_history", True):
                        append_ocr_history(text, self.cfg, source="OCR")
                    short = text.replace("\n", " ")[:40]
                    self._add_history("ocr", f"OCR • {datetime.now().strftime('%H:%M')}", short, text=text)
                    self._signals.ocr_done.emit(text, lang)
                else:
                    self._signals.ocr_empty.emit()
            except Exception as e:
                logger.exception("Erro no OCR de região")
                self._signals.error.emit("Erro no OCR", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ocr_done(self, text: str, lang: str) -> None:
        self._close_toast()
        if self._ocr_island is not None:
            self._ocr_island.close()
        self._ocr_island = OcrResultIsland(
            text,
            language_tag=lang,
            history_path=get_ocr_history_path(self.cfg),
        )
        self._ocr_island.show()

    def _on_ocr_empty(self) -> None:
        self.show_toast("Sem texto detectado", "Selecione uma área mais nítida", "#8E8E93", "ocr", duration_ms=3200)

    def _resolve_devices(self) -> tuple[AudioDevice | None, AudioDevice | None]:
        mic = None
        sys_dev = None
        if self.cfg.get("record_mic_enabled", True) and self._mics:
            target = self.cfg.get("selected_mic_name", "")
            for m in self._mics:
                if m.name == target:
                    mic = m
                    break
            if mic is None:
                mic = self._mics[0]
        if self.cfg.get("record_system_enabled", True) and self._systems:
            target = self.cfg.get("selected_system_name", "")
            for s in self._systems:
                if s.name == target:
                    sys_dev = s
                    break
            if sys_dev is None:
                sys_dev = self._systems[0]
        return mic, sys_dev

    def _start_recording(self, bbox: tuple[int, int, int, int]) -> None:
        if self.cfg.get("record_countdown", False):
            if self._countdown_overlay is not None:
                self._countdown_overlay.close()
            cd = CountdownOverlay(bbox, start_from=3)
            cd.finished.connect(lambda: self._begin_recording_now(bbox))
            cd.cancelled.connect(self._on_countdown_cancelled)
            self._countdown_overlay = cd
            cd.show()
            cd.activateWindow()
            cd.raise_()
            return
        self._begin_recording_now(bbox)

    def _on_countdown_cancelled(self) -> None:
        self._countdown_overlay = None
        self.show_toast("Gravação cancelada", "Contagem regressiva interrompida", kind="info", duration_ms=2200)

    def _begin_recording_now(self, bbox: tuple[int, int, int, int]) -> None:
        self._countdown_overlay = None
        mic, sys_dev = self._resolve_devices()
        fps = int(self.cfg.get("record_fps", 30))
        try:
            self.recorder.start(bbox=bbox, fps=fps, mic_device=mic, system_device=sys_dev, cfg=self.cfg)
            self._region_overlay = RecordingRegionOverlay(bbox)
            self._region_overlay.show()

            self._rec_island = RecordingIsland(fps, mic is not None, sys_dev is not None)
            self._rec_island.stop_clicked.connect(self.stop_recording)
            self._rec_island.pause_toggled.connect(self.toggle_pause_recording)
            self._rec_island.cancel_clicked.connect(self.cancel_recording)
            self._rec_island.show()
            self._rec_timer.start()

            if getattr(self.recorder, "last_warning", None):
                self.show_toast("Aviso de áudio", str(self.recorder.last_warning)[:140], kind="warning", duration_ms=4500)
        except Exception as e:
            logger.exception("Erro ao iniciar gravação")
            self._close_recording_overlays()
            self.show_toast("Erro ao gravar", str(e), kind="error", duration_ms=6000)

    def _close_recording_overlays(self) -> None:
        if self._rec_island is not None:
            self._rec_island.close()
            self._rec_island = None
        if self._region_overlay is not None:
            self._region_overlay.close()
            self._region_overlay = None

    def toggle_pause_recording(self) -> None:
        if not self.recorder.is_recording:
            return
        try:
            if self.recorder.is_paused:
                self.recorder.resume()
                if self._rec_island is not None:
                    self._rec_island.set_paused(False)
                if self._region_overlay is not None:
                    self._region_overlay.set_paused(False)
            else:
                self.recorder.pause()
                if self._rec_island is not None:
                    self._rec_island.set_paused(True)
                if self._region_overlay is not None:
                    self._region_overlay.set_paused(True)
        except Exception as exc:
            logger.exception("Erro ao pausar/retomar gravação")
            self.show_toast("Erro na gravação", str(exc)[:140], kind="error", duration_ms=4500)

    def cancel_recording(self) -> None:
        self._rec_timer.stop()
        self._close_recording_overlays()

        def worker():
            try:
                self.recorder.cancel()
            except Exception as exc:
                logger.warning("Erro ao cancelar gravação: %s", exc)

        threading.Thread(target=worker, daemon=True).start()
        self.show_toast("Gravação cancelada", "O arquivo temporário foi descartado", kind="info", duration_ms=2600)

    def _tick_recording(self) -> None:
        if not self.recorder.is_recording:
            return
        if not self.recorder.is_alive():
            self.stop_recording()
            return
        if self._rec_island is not None:
            self._rec_island.set_elapsed(self.recorder.elapsed_seconds)
            if not self.recorder.is_paused:
                try:
                    mic_lvl, sys_lvl = self.recorder.get_audio_levels()
                    self._rec_island.set_audio_levels(mic_lvl, sys_lvl)
                except Exception:
                    pass

    def stop_recording(self) -> None:
        elapsed = int(self.recorder.elapsed_seconds)
        self._rec_timer.stop()
        self._close_recording_overlays()
        self.show_toast("Salvando MP4...", "Mixando áudio e vídeo", "#FF3B30", "cam", duration_ms=0)

        def worker():
            out_path = self.recorder.stop()
            self._signals.recording_done.emit(out_path, elapsed)

        threading.Thread(target=worker, daemon=True).start()

    def _on_video_deleted(self, video_path) -> None:
        vp = Path(video_path)
        self.history = [h for h in self.history if h.get("path") != vp]
        self.show_toast("Vídeo excluído", vp.name, kind="info", duration_ms=2600)

    def _on_recording_done(self, out_path, elapsed: int) -> None:
        self._close_toast()
        if out_path and Path(out_path).exists():
            p = Path(out_path)
            copied_ok = False
            try:
                copied_ok = copy_file_to_clipboard(p)
            except Exception:
                copied_ok = False
            if not copied_ok:
                try:
                    mime = QMimeData()
                    mime.setUrls([QUrl.fromLocalFile(str(p.resolve()))])
                    QApplication.clipboard().setMimeData(mime)
                    copied_ok = True
                except Exception:
                    copied_ok = False
            size_mb = round(p.stat().st_size / (1024 * 1024), 1)
            mm, ss = divmod(elapsed, 60)
            self._add_history("video", f"Vídeo • {datetime.now().strftime('%H:%M')}", f"{mm:02d}:{ss:02d} • {size_mb} MB MP4", path=p)

            if self._video_island is not None:
                self._video_island.close()
            vi = VideoResultIsland(p, elapsed, size_mb, auto_copied=copied_ok)
            vi.copied.connect(
                lambda vp: self.show_toast(
                    "Copiado para o clipboard",
                    f"{Path(vp).name} · Ctrl+V para colar",
                    "#30D158",
                    "check",
                    open_path=Path(vp),
                    duration_ms=3600,
                )
            )
            vi.deleted.connect(self._on_video_deleted)
            self._video_island = vi
            vi.show()
            vi.activateWindow()
            vi.raise_()

            if getattr(self.recorder, "last_warning", None):
                self.show_toast("Aviso na gravação", str(self.recorder.last_warning)[:140], kind="warning", duration_ms=5000)
        else:
            err = self.recorder.last_error or "Nenhum arquivo gerado"
            self.show_toast("Falha na gravação", err[:140], kind="error", duration_ms=6000)

    def open_settings(self) -> None:
        self.cfg = load_config()
        if self._settings_dlg is not None:
            self._settings_dlg.close()
        dlg = SettingsDialog(self.cfg)
        dlg.saved.connect(self._on_settings_saved)
        self._settings_dlg = dlg
        dlg.show()
        dlg.activateWindow()

    def _on_settings_saved(self, ks: str, kt: str, kr: str) -> None:
        if self._on_hotkeys_changed:
            self._on_hotkeys_changed(ks, kt, kr)
        self.show_toast("Configurações salvas", f"Atalhos: Win+Shift+{ks} / {kt} / {kr}", "#30D158", "check")

    def open_history(self) -> None:
        if self._history_dlg is not None:
            self._history_dlg.close()
        dlg = HistoryDialog(
            self.history,
            lambda t, m, p: self.show_toast(t, m, "#30D158", "check", open_path=p),
        )
        self._history_dlg = dlg
        dlg.show()
        dlg.activateWindow()

    def show_toast(
        self,
        title: str,
        message: str,
        accent: str = "#30D158",
        icon_name: str = "check",
        open_path: Path | None = None,
        duration_ms: int = 3200,
        kind: str | None = None,
    ) -> None:
        if kind is not None:
            kind_map = {
                "success": ("#30D158", "check"),
                "warning": ("#FF9F0A", "close"),
                "error": ("#FF3B30", "close"),
                "info": ("#0A84FF", "check"),
            }
            if kind in kind_map:
                accent, icon_name = kind_map[kind]
        self._close_toast()
        self._toast = ToastIsland(
            title,
            message,
            accent=accent,
            icon_name=icon_name,
            open_path=open_path,
            duration_ms=duration_ms,
        )
        self._toast.show()
