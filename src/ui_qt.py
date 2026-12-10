from datetime import datetime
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
    QPushButton,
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
    load_config,
    save_config,
    set_windows_autostart,
)
from .editor_qt import PostPrintEditor
from .icons import svg_icon, svg_pixmap
from .ocr import capture_and_ocr, extract_text_from_image
from .recorder import ScreenRecorder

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


def _active_screen_geo() -> QRect:
    scr = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
    return scr.availableGeometry()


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
    """Botao circular Stop da Dynamic Island (halo #3B1111 + quadrado arredondado #FF3B30)."""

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
    """Regua minimalista de nivel com linha central vermelha (Ref 2 do Figma)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(16, 26)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i in range(7):
            y = 2 + i * 4
            is_mid = i == 3
            w = 14 if is_mid else 7
            x = (16 - w) // 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#FF3B30" if is_mid else "#52525B")))
            p.drawRoundedRect(x, y, w, 2, 1, 1)
        p.end()


class _WorkerSignals(QObject):
    screenshot_done = Signal(object, object)
    ocr_done = Signal(str)
    ocr_empty = Signal()
    recording_done = Signal(object, int)
    error = Signal(str, str)


class CaptureOverlay(QWidget):
    """Overlay fullscreen com tela congelada, recorte iluminado + Dynamic Island v2 no topo."""

    selection_done = Signal(tuple, str)
    cancelled = Signal()

    def __init__(
        self,
        initial_mode: str,
        cfg: dict,
        mics: list[AudioDevice],
        systems: list[AudioDevice],
        on_prefs_change: Callable[[], None],
    ) -> None:
        super().__init__()
        self._mode = initial_mode
        self._cfg = cfg
        self._mics = mics
        self._systems = systems
        self._on_prefs_change = on_prefs_change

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

            main_lay.addWidget(self._build_audio_row(
                "mic",
                "Microfone",
                "mic",
                "record_mic_enabled",
                "selected_mic_name",
                [m.name for m in self._mics] or ["Nenhum microfone"],
            ))
            main_lay.addWidget(self._build_audio_row(
                "sys",
                "Som do Sistema",
                "speaker",
                "record_system_enabled",
                "selected_system_name",
                [s.name for s in self._systems] or ["Nenhuma saida"],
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
        info_btn.setStyleSheet("QPushButton { background: transparent; border: none; border-radius: 10px; } QPushButton:hover { background-color: #1C1C20; }")
        info_lay = QHBoxLayout(info_btn)
        info_lay.setContentsMargins(4, 2, 6, 2)
        info_lay.setSpacing(8)

        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        l1 = QLabel(title)
        l1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }")
        short_dev = saved if len(saved) <= 38 else saved[:38] + "..."
        l2 = QLabel(short_dev if enabled else "Desativado (mudo)")
        l2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10.5px; background: transparent; border: none; }")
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
                opt_btn.setStyleSheet(f"QPushButton {{ background-color: {opt_bg}; border: none; border-radius: 10px; }} QPushButton:hover {{ background-color: #26262A; }}")
                olay = QHBoxLayout(opt_btn)
                olay.setContentsMargins(10, 4, 10, 4)
                olay.setSpacing(8)
                olbl = QLabel(opt if len(opt) <= 44 else opt[:44] + "...")
                olbl.setStyleSheet(f"QLabel {{ color: {'#FFFFFF' if is_sel else '#A1A1AA'}; font-family: 'Segoe UI'; font-size: 11px; font-weight: {'600' if is_sel else '400'}; background: transparent; border: none; }}")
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

    def switch_mode_external(self, mode: str) -> None:
        self._switch_mode(mode)

    def _capture_fullscreen(self) -> None:
        scr = _active_screen_geo()
        bbox = (scr.x(), scr.y(), scr.x() + scr.width(), scr.y() + scr.height())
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
                bbox = (
                    rect.x() + self._v_left,
                    rect.y() + self._v_top,
                    rect.x() + rect.width() + self._v_left,
                    rect.y() + rect.height() + self._v_top,
                )
                self.unsetCursor()
                self.close()
                self.selection_done.emit(bbox, self._mode)
            else:
                self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._dark_pm)

        if self._dragging:
            rect = QRect(self._start_pt, self._curr_pt).normalized()
            if rect.width() > 2 and rect.height() > 2:
                p.drawPixmap(rect, self._raw_pm, rect)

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

                dim_txt = f"{rect.width()} × {rect.height()}"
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
    """Dynamic Island horizontal de gravacao ativa (Ref 2 do Figma)."""

    stop_clicked = Signal()

    def __init__(self, fps: int, has_mic: bool, has_sys: bool) -> None:
        super().__init__()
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
        lay.setContentsMargins(18, 8, 10, 8)
        lay.setSpacing(14)

        dot = QLabel("●")
        dot.setStyleSheet("QLabel { color: #FF3B30; font-size: 13px; border: none; background: transparent; }")
        lay.addWidget(dot)

        self._timer_lbl = QLabel("00:00:00")
        self._timer_lbl.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Consolas'; font-size: 15px; font-weight: 700; border: none; background: transparent; }")
        lay.addWidget(self._timer_lbl)

        lay.addWidget(LevelTicksWidget())

        meta = [f"{fps}fps"]
        if has_mic:
            meta.append("Mic")
        if has_sys:
            meta.append("Sis")
        meta_lbl = QLabel(" · ".join(meta))
        meta_lbl.setStyleSheet("QLabel { color: #A1A1AA; font-family: 'Consolas'; font-size: 11px; border: none; background: transparent; }")
        lay.addWidget(meta_lbl)

        lay.addWidget(LevelTicksWidget())

        stop_btn = StopCircleButton(40)
        stop_btn.clicked.connect(self.stop_clicked.emit)
        lay.addWidget(stop_btn)

        outer.addWidget(pill)
        self.adjustSize()

        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)

    def set_elapsed(self, seconds: int) -> None:
        hh, rem = divmod(seconds, 3600)
        mm, ss = divmod(rem, 60)
        self._timer_lbl.setText(f"{hh:02d}:{mm:02d}:{ss:02d}")


class OcrResultIsland(QWidget):
    """Ilha expandida de texto coletado OCR (Tela 04 do Figma v2)."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text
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
        card.setFixedWidth(460)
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
        t1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 13px; font-weight: 700; border: none; background: transparent; }")
        t2 = QLabel("Windows OCR Offline • pt-BR")
        t2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10.5px; border: none; background: transparent; }")
        tcol.addWidget(t1)
        tcol.addWidget(t2)
        head.addLayout(tcol)
        head.addStretch()

        badge = QLabel("✓ Copiado")
        badge.setStyleSheet("QLabel { background-color: #14331D; color: #30D158; border-radius: 11px; padding: 4px 10px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; border: none; }")
        head.addWidget(badge)
        lay.addLayout(head)

        preview_str = text.strip()
        if len(preview_str) > 220:
            preview_str = preview_str[:220] + "..."
        txt_lbl = QLabel(preview_str)
        txt_lbl.setWordWrap(True)
        txt_lbl.setStyleSheet("QLabel { background-color: #141417; color: #E4E4E7; border: 1px solid #27272A; border-radius: 14px; padding: 12px 14px; font-family: 'Consolas'; font-size: 11.5px; }")
        lay.addWidget(txt_lbl)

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
        QTimer.singleShot(8000, self.close)


class VideoResultIsland(QWidget):
    """Caixa pos-gravacao com botao Copy to Clipboard e Abrir pasta."""

    copied = Signal(object)

    def __init__(self, video_path: Path, elapsed: int, size_mb: float) -> None:
        super().__init__()
        self._video_path = Path(video_path)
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
        card.setObjectName("VideoResultCard")
        card.setFixedWidth(460)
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
        t1 = QLabel("Video gravado")
        t1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 13px; font-weight: 700; border: none; background: transparent; }")
        t2 = QLabel(f"{mm:02d}:{ss:02d} • {size_mb} MB • MP4")
        t2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10.5px; border: none; background: transparent; }")
        tcol.addWidget(t1)
        tcol.addWidget(t2)
        head.addLayout(tcol)
        head.addStretch()

        badge = QLabel("✓ Salvo")
        badge.setStyleSheet("QLabel { background-color: #14331D; color: #30D158; border-radius: 11px; padding: 4px 10px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; border: none; }")
        head.addWidget(badge)
        lay.addLayout(head)

        info_box = QFrame()
        info_box.setObjectName("VideoInfoBox")
        info_box.setStyleSheet("QFrame#VideoInfoBox { background-color: #141417; border: 1px solid #27272A; border-radius: 14px; }")
        ib_lay = QVBoxLayout(info_box)
        ib_lay.setContentsMargins(14, 10, 14, 10)
        ib_lay.setSpacing(2)

        name_lbl = QLabel(self._video_path.name)
        name_lbl.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; border: none; background: transparent; }")
        path_lbl = QLabel(str(self._video_path.parent))
        path_lbl.setWordWrap(True)
        path_lbl.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 10.5px; border: none; background: transparent; }")
        ib_lay.addWidget(name_lbl)
        ib_lay.addWidget(path_lbl)
        lay.addWidget(info_box)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        btn_copy = QPushButton("  Copy to Clipboard")
        btn_copy.setFixedHeight(34)
        btn_copy.setIcon(svg_icon("copy", "#000000", 13))
        btn_copy.setIconSize(QSize(13, 13))
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.setStyleSheet(BTN_PRIMARY_CSS)
        btn_copy.clicked.connect(self._on_copy_clicked)
        foot.addWidget(btn_copy)

        btn_folder = QPushButton("Abrir pasta")
        btn_folder.setFixedHeight(34)
        btn_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_folder.setStyleSheet(BTN_SECONDARY_CSS)
        btn_folder.clicked.connect(self._on_open_folder)
        foot.addWidget(btn_folder)

        btn_close = QPushButton("Fechar")
        btn_close.setFixedHeight(34)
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

    def _on_open_folder(self) -> None:
        if self._video_path.exists():
            subprocess.Popen(["explorer", "/select,", str(self._video_path)])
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
    """Mini Dynamic Island de notificacao no topo central."""

    def __init__(self, title: str, subtitle: str, accent: str = "#30D158", icon_name: str = "check", open_path: Path | None = None, duration_ms: int = 3400) -> None:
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
        ic_color = "#000000" if accent in ("#30D158", "#FFFFFF") else "#FFFFFF"
        ic.setPixmap(svg_pixmap(icon_name, ic_color, 15))
        ic.setStyleSheet(f"QLabel {{ background-color: {accent}; border-radius: 16px; border: none; }}")
        lay.addWidget(ic)

        tc = QVBoxLayout()
        tc.setSpacing(1)
        l1 = QLabel(title)
        l1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12.5px; font-weight: 700; border: none; background: transparent; }")
        l2 = QLabel(subtitle)
        l2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 11px; border: none; background: transparent; }")
        tc.addWidget(l1)
        tc.addWidget(l2)
        lay.addLayout(tc)

        outer.addWidget(pill)
        self.adjustSize()

        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)
        QTimer.singleShot(duration_ms, self.close)

    def mousePressEvent(self, event) -> None:
        if self._open_path and self._open_path.exists():
            subprocess.Popen(["explorer", "/select,", str(self._open_path)])
            self.close()


class SettingsDialog(QWidget):
    """Janela de Configuracoes fiel a Tela 05 do Figma v2."""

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
        card.setFixedWidth(480)
        card.setStyleSheet("QFrame#SettingsCard { background-color: #000000; border: 1px solid #242428; border-radius: 28px; }")
        _apply_shadow(card, blur=42, y_offset=14, alpha=180)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        ic = QLabel()
        ic.setFixedSize(30, 30)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(svg_pixmap("gear", "#FFFFFF", 15))
        ic.setStyleSheet("QLabel { background-color: #1C1C1E; border-radius: 15px; border: none; }")
        head.addWidget(ic)

        title = QLabel("Configuracoes")
        title.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 16px; font-weight: 700; border: none; background: transparent; }")
        head.addWidget(title)
        head.addStretch()

        ver = QLabel(f"v{APP_VERSION}")
        ver.setStyleSheet("QLabel { background-color: #1C1C1E; color: #8E8E93; border-radius: 10px; padding: 3px 9px; font-family: 'Consolas'; font-size: 10px; font-weight: 700; border: none; }")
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
        sc_lay.setContentsMargins(14, 12, 14, 12)
        sc_lay.setSpacing(8)

        sh = QHBoxLayout()
        sh_l = QLabel("ATALHOS POR FERRAMENTA")
        sh_l.setStyleSheet("QLabel { color: #636366; font-family: 'Consolas'; font-size: 10px; font-weight: 700; background: transparent; border: none; }")
        sh_r = QLabel("Win + Shift + tecla")
        sh_r.setStyleSheet("QLabel { color: #636366; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }")
        sh.addWidget(sh_l)
        sh.addStretch()
        sh.addWidget(sh_r)
        sc_lay.addLayout(sh)

        self._key_inputs: dict[str, QLineEdit] = {}
        for cfg_key, label, icon_name, ic_color, ic_bg in [
            ("hotkey_screenshot", "Print (Captura)", "print", "#FFFFFF", "#26262A"),
            ("hotkey_ocr", "Texto (OCR)", "ocr", "#FFFFFF", "#26262A"),
            ("hotkey_record", "Gravar tela", "cam", "#FF3B30", "#2A1212"),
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
            lbl.setStyleSheet("QLabel { color: #F4F4F5; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }")
            r.addWidget(lbl)
            r.addStretch()

            prefix = QLabel("Win + Shift +")
            prefix.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 11px; background: transparent; border: none; }")
            r.addWidget(prefix)

            inp = QLineEdit(str(self._cfg.get(cfg_key, "S")))
            inp.setMaxLength(1)
            inp.setFixedSize(34, 26)
            inp.setAlignment(Qt.AlignmentFlag.AlignCenter)
            inp.setStyleSheet("QLineEdit { background-color: #26262A; color: #FFFFFF; border: 1px solid #3A3A3F; border-radius: 8px; font-family: 'Consolas'; font-size: 11.5px; font-weight: 700; }")
            r.addWidget(inp)
            self._key_inputs[cfg_key] = inp
            sc_lay.addLayout(r)

        lay.addWidget(sc_card)

        self._fps = int(self._cfg.get("record_fps", 30))
        fps_card = QFrame()
        fps_card.setObjectName("FpsCard")
        fps_card.setStyleSheet("QFrame#FpsCard { background-color: #141417; border-radius: 15px; border: none; }")
        fps_lay = QHBoxLayout(fps_card)
        fps_lay.setContentsMargins(14, 10, 14, 10)

        ft = QVBoxLayout()
        ft.setSpacing(1)
        ft1 = QLabel("Qualidade de gravacao")
        ft1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }")
        ft2 = QLabel("MP4 H.264 • Ultrafast (leve em 8 GB)")
        ft2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }")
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
        lay.addWidget(self._make_switch_row("Salvar prints automaticamente", "Copia para clipboard + salva PNG", self._sw_autosave))

        self._output_dir = str(self._cfg.get("output_dir", "")).strip()
        dir_card = QFrame()
        dir_card.setObjectName("DirCard")
        dir_card.setStyleSheet("QFrame#DirCard { background-color: #141417; border-radius: 15px; border: none; }")
        dir_lay = QHBoxLayout(dir_card)
        dir_lay.setContentsMargins(14, 10, 14, 10)
        dc = QVBoxLayout()
        dc.setSpacing(1)
        dl1 = QLabel("Pasta de destino")
        dl1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }")
        self._dir_sub = QLabel(self._output_dir if self._output_dir else "Imagens & Videos\\ScreenSource (padrao)")
        self._dir_sub.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }")
        dc.addWidget(dl1)
        dc.addWidget(self._dir_sub)
        dir_lay.addLayout(dc)
        dir_lay.addStretch()

        btn_dir = QPushButton("  Alterar")
        btn_dir.setFixedHeight(28)
        btn_dir.setIcon(svg_icon("folder", "#FFFFFF", 13))
        btn_dir.setIconSize(QSize(13, 13))
        btn_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dir.setStyleSheet("QPushButton { background-color: #26262A; color: #FFFFFF; border: none; border-radius: 10px; padding: 0px 12px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; } QPushButton:hover { background-color: #3A3A3F; }")
        btn_dir.clicked.connect(self._pick_output_dir)
        dir_lay.addWidget(btn_dir)
        lay.addWidget(dir_card)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        btn_save = QPushButton("Salvar alteracoes")
        btn_save.setFixedHeight(34)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(BTN_PRIMARY_CSS.replace("16px", "17px"))
        btn_save.clicked.connect(self._on_save)
        foot.addWidget(btn_save)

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
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + (scr.height() - self.height()) // 2)

    def _make_switch_row(self, title: str, sub: str, sw: AppleSwitch) -> QFrame:
        card = QFrame()
        card.setObjectName("SwitchCard")
        card.setStyleSheet("QFrame#SwitchCard { background-color: #141417; border-radius: 15px; border: none; }")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        tc = QVBoxLayout()
        tc.setSpacing(1)
        l1 = QLabel(title)
        l1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }")
        l2 = QLabel(sub)
        l2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }")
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
        active_css = "QPushButton { background-color: #FFFFFF; color: #000000; border: none; border-radius: 12px; padding: 0px 12px; font-family: 'Consolas'; font-size: 10.5px; font-weight: 700; }"
        idle_css = "QPushButton { background-color: transparent; color: #A1A1AA; border: none; border-radius: 12px; padding: 0px 12px; font-family: 'Consolas'; font-size: 10.5px; font-weight: 600; }"
        self._b30.setStyleSheet(active_css if self._fps == 30 else idle_css)
        self._b60.setStyleSheet(active_css if self._fps == 60 else idle_css)

    def _pick_output_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Escolher pasta para capturas", self._output_dir or str(Path.home()))
        if chosen:
            self._output_dir = chosen
            short = chosen if len(chosen) <= 38 else "..." + chosen[-35:]
            self._dir_sub.setText(short)

    def _on_save(self) -> None:
        ks = (self._key_inputs["hotkey_screenshot"].text() or "S").strip().upper()[:1]
        kt = (self._key_inputs["hotkey_ocr"].text() or "T").strip().upper()[:1]
        kr = (self._key_inputs["hotkey_record"].text() or "R").strip().upper()[:1]
        self._cfg["hotkey_screenshot"] = ks
        self._cfg["hotkey_ocr"] = kt
        self._cfg["hotkey_record"] = kr
        self._cfg["record_fps"] = self._fps
        self._cfg["save_screenshots"] = self._sw_autosave.isChecked()
        self._cfg["start_with_windows"] = self._sw_autostart.isChecked()
        self._cfg["output_dir"] = self._output_dir
        set_windows_autostart(self._sw_autostart.isChecked())
        save_config(self._cfg)
        self.saved.emit(ks, kt, kr)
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
    """Janela de Historico Rapido fiel a Tela 06 do Figma v2."""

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
        card.setFixedWidth(390)
        card.setStyleSheet("QFrame#HistoryCard { background-color: #000000; border: 1px solid #242428; border-radius: 26px; }")
        _apply_shadow(card, blur=38, y_offset=12, alpha=175)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("Recentes")
        t.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 15px; font-weight: 700; border: none; background: transparent; }")
        head.addWidget(t)
        head.addStretch()
        cnt = QLabel(f"{len(history)} itens")
        cnt.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Consolas'; font-size: 10.5px; border: none; background: transparent; }")
        head.addWidget(cnt)

        bx = QPushButton()
        bx.setFixedSize(28, 28)
        bx.setIcon(svg_icon("close", "#8E8E93", 11))
        bx.setCursor(Qt.CursorShape.PointingHandCursor)
        bx.setStyleSheet("QPushButton { background-color: #1C1C1E; border: none; border-radius: 14px; } QPushButton:hover { background-color: #FF3B30; }")
        bx.clicked.connect(self.close)
        head.addWidget(bx)
        lay.addLayout(head)

        if not history:
            empty = QLabel("Nenhuma captura nesta sessao.\nUse Win+Shift+S, T ou R para comecar.")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("QLabel { background-color: #141417; color: #8E8E93; border-radius: 16px; padding: 22px; font-family: 'Segoe UI'; font-size: 11.5px; border: none; }")
            lay.addWidget(empty)
        else:
            for item in history[:6]:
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
                l1.setStyleSheet("QLabel { color: #FFFFFF; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; background: transparent; border: none; }")
                l2 = QLabel(item["meta"])
                l2.setStyleSheet("QLabel { color: #8E8E93; font-family: 'Segoe UI'; font-size: 10px; background: transparent; border: none; }")
                tc.addWidget(l1)
                tc.addWidget(l2)
                rl.addLayout(tc)
                rl.addStretch()

                def make_act(it=item):
                    if it["kind"] == "ocr" and it.get("text"):
                        copy_text_to_clipboard(it["text"])
                        on_toast("Texto recopiado", it["meta"], None)
                    elif it.get("path") and Path(it["path"]).exists():
                        if it["kind"] == "print":
                            copy_image_to_clipboard(Image.open(it["path"]))
                            on_toast("Print recopiado", it["title"], it["path"])
                        else:
                            subprocess.Popen(["explorer", "/select,", str(it["path"])])

                btn = QPushButton("Abrir" if kind == "video" else "Copiar")
                btn.setFixedHeight(28)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet("QPushButton { background-color: #26262A; color: #FFFFFF; border: none; border-radius: 14px; padding: 0px 14px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; } QPushButton:hover { background-color: #FFFFFF; color: #000000; }")
                btn.clicked.connect(make_act)
                rl.addWidget(btn)
                lay.addWidget(row)

        outer.addWidget(card)
        self.adjustSize()
        scr = _active_screen_geo()
        self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + (scr.height() - self.height()) // 2)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class ScreenSourceController(QObject):
    """Orquestra Overlay, Editor, OCR, Gravacao, Configuracoes, Historico e Toasts em Qt 6."""

    def __init__(self, on_hotkeys_changed: Callable[[str, str, str], None] | None = None) -> None:
        super().__init__()
        self._on_hotkeys_changed = on_hotkeys_changed
        self.cfg = load_config()
        self.recorder = ScreenRecorder()
        self.history: list[dict] = []

        self._overlay: CaptureOverlay | None = None
        self._editor: PostPrintEditor | None = None
        self._rec_island: RecordingIsland | None = None
        self._ocr_island: OcrResultIsland | None = None
        self._video_island: VideoResultIsland | None = None
        self._toast: ToastIsland | None = None
        self._settings_dlg: SettingsDialog | None = None
        self._history_dlg: HistoryDialog | None = None

        self._mics: list[AudioDevice] = []
        self._systems: list[AudioDevice] = []

        self._rec_timer = QTimer(self)
        self._rec_timer.setInterval(250)
        self._rec_timer.timeout.connect(self._tick_recording)

        self._signals = _WorkerSignals()
        self._signals.screenshot_done.connect(self._on_screenshot_done)
        self._signals.ocr_done.connect(self._on_ocr_done)
        self._signals.ocr_empty.connect(lambda: self.show_toast("Sem texto detectado", "Selecione uma area mais nitida", "#8E8E93", "ocr"))
        self._signals.recording_done.connect(self._on_recording_done)
        self._signals.error.connect(lambda t, m: self.show_toast(t, m, "#FF3B30", "close"))

    def open_selector(self, initial_mode: str | None = None) -> None:
        if self.recorder.is_recording:
            self.stop_recording()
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

        # Print instantaneo: captura a tela ativa imediatamente e abre direto no editor com recorte
        if mode == "screenshot":
            scr = _active_screen_geo()
            bbox = (scr.x(), scr.y(), scr.x() + scr.width(), scr.y() + scr.height())
            self._do_screenshot(bbox)
            return

        self._mics, self._systems = list_audio_devices()
        ov = CaptureOverlay(mode, self.cfg, self._mics, self._systems, lambda: save_config(self.cfg))
        ov.selection_done.connect(self._handle_selection)
        ov.cancelled.connect(self._clear_overlay)
        self._overlay = ov
        ov.show()
        ov.activateWindow()
        ov.raise_()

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
                img, path = capture_region(bbox, save_to_disk=bool(self.cfg.get("save_screenshots", True)), cfg=self.cfg)
                w, h = img.size
                self._add_history("print", f"Print • {datetime.now().strftime('%H:%M')}", f"{w}×{h} PNG", path=path)
                self._signals.screenshot_done.emit(img, path)
            except Exception as e:
                self._signals.error.emit("Erro no Print", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_screenshot_done(self, pil_img, path) -> None:
        if self._editor is not None:
            self._editor.close()
        ed = PostPrintEditor(pil_img, path, self.cfg)
        ed.saved_or_copied.connect(lambda t, m, p: self.show_toast(t, m, "#30D158", "check", open_path=p))
        ed.request_ocr.connect(self._run_ocr_on_image)
        self._editor = ed
        ed.show()
        ed.activateWindow()

    def _run_ocr_on_image(self, pil_img) -> None:
        self.show_toast("Extraindo texto...", "Windows OCR offline (pt-BR)", "#FFFFFF", "ocr", duration_ms=1800)

        def worker():
            try:
                text = extract_text_from_image(pil_img)
                if text:
                    copy_text_to_clipboard(text)
                    short = text.replace("\n", " ")[:40]
                    self._add_history("ocr", f"OCR • {datetime.now().strftime('%H:%M')}", short, text=text)
                    self._signals.ocr_done.emit(text)
                else:
                    self._signals.ocr_empty.emit()
            except Exception as e:
                self._signals.error.emit("Erro no OCR", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _do_ocr(self, bbox: tuple[int, int, int, int]) -> None:
        self.show_toast("Extraindo texto...", "Windows OCR offline (pt-BR)", "#FFFFFF", "ocr", duration_ms=1800)

        def worker():
            try:
                text = capture_and_ocr(bbox)
                if text:
                    short = text.replace("\n", " ")[:40]
                    self._add_history("ocr", f"OCR • {datetime.now().strftime('%H:%M')}", short, text=text)
                    self._signals.ocr_done.emit(text)
                else:
                    self._signals.ocr_empty.emit()
            except Exception as e:
                self._signals.error.emit("Erro no OCR", str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ocr_done(self, text: str) -> None:
        if self._ocr_island is not None:
            self._ocr_island.close()
        self._ocr_island = OcrResultIsland(text)
        self._ocr_island.show()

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
        mic, sys_dev = self._resolve_devices()
        fps = int(self.cfg.get("record_fps", 30))
        try:
            self.recorder.start(bbox=bbox, fps=fps, mic_device=mic, system_device=sys_dev, cfg=self.cfg)
            self._rec_island = RecordingIsland(fps, mic is not None, sys_dev is not None)
            self._rec_island.stop_clicked.connect(self.stop_recording)
            self._rec_island.show()
            self._rec_timer.start()
        except Exception as e:
            self.show_toast("Erro ao gravar", str(e), "#FF3B30", "close", duration_ms=6000)

    def _tick_recording(self) -> None:
        if not self.recorder.is_recording:
            return
        if not self.recorder.is_alive():
            self.stop_recording()
            return
        if self._rec_island is not None:
            self._rec_island.set_elapsed(int(self.recorder.elapsed_seconds))

    def stop_recording(self) -> None:
        elapsed = int(self.recorder.elapsed_seconds)
        self._rec_timer.stop()
        if self._rec_island is not None:
            self._rec_island.close()
            self._rec_island = None
        self.show_toast("Salvando MP4...", "Mixando audio e video", "#FF3B30", "cam", duration_ms=2200)

        def worker():
            out_path = self.recorder.stop()
            self._signals.recording_done.emit(out_path, elapsed)

        threading.Thread(target=worker, daemon=True).start()

    def _on_recording_done(self, out_path, elapsed: int) -> None:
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
                except Exception:
                    pass
            size_mb = round(p.stat().st_size / (1024 * 1024), 1)
            mm, ss = divmod(elapsed, 60)
            self._add_history("video", f"Video • {datetime.now().strftime('%H:%M')}", f"{mm:02d}:{ss:02d} • {size_mb} MB MP4", path=p)
            if self._toast is not None:
                self._toast.close()
                self._toast = None
            if self._video_island is not None:
                self._video_island.close()
            vi = VideoResultIsland(p, elapsed, size_mb)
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
            self._video_island = vi
            vi.show()
            vi.activateWindow()
            vi.raise_()
        else:
            err = self.recorder.last_error or "Nenhum arquivo gerado"
            self.show_toast("Falha na gravacao", err[:140], "#FF3B30", "close", duration_ms=6000)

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
        self.show_toast("Configuracoes salvas", f"Atalhos: Win+Shift+{ks} / {kt} / {kr}", "#30D158", "check")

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

    def show_toast(self, title: str, message: str, accent: str = "#30D158", icon_name: str = "check", open_path: Path | None = None, duration_ms: int = 3200) -> None:
        if self._toast is not None:
            self._toast.close()
        self._toast = ToastIsland(title, message, accent=accent, icon_name=icon_name, open_path=open_path, duration_ms=duration_ms)
        self._toast.show()
