import math
from datetime import datetime
from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .capture import copy_image_to_clipboard
from .config import get_pictures_dir
from .icons import svg_icon


def _pil_to_qimage(img: Image.Image) -> QImage:
    rgb = img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    return QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888).copy()


def _qimage_to_pil(qimg: QImage) -> Image.Image:
    qimg = qimg.convertToFormat(QImage.Format.Format_RGB888)
    ptr = qimg.constBits()
    return Image.frombytes("RGB", (qimg.width(), qimg.height()), bytes(ptr), "raw", "RGB", qimg.bytesPerLine())


def _shadow(widget: QWidget, blur: int = 34, y: int = 12, alpha: int = 155) -> None:
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, y)
    eff.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(eff)


class AnnotationCanvas(QWidget):
    """Canvas com preview do print e desenho vetorial (rect, line, arrow, circle)."""

    def __init__(self, pil_img: Image.Image, max_w: int, max_h: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._orig_qimg = _pil_to_qimage(pil_img)
        ow, oh = self._orig_qimg.width(), self._orig_qimg.height()
        scale = min(1.0, max_w / max(1, ow), max_h / max(1, oh))
        self._scale = scale
        self._disp_w = max(260, int(ow * scale))
        self._disp_h = max(160, int(oh * scale))
        self._disp_pm = QPixmap.fromImage(self._orig_qimg).scaled(
            self._disp_w,
            self._disp_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setFixedSize(self._disp_pm.width(), self._disp_pm.height())
        self.setCursor(Qt.CursorShape.CrossCursor)

        self.tool = "arrow"  # rect | line | arrow | circle
        self.color = "#FF3B30"
        self._shapes: list[tuple[str, str, QPoint, QPoint]] = []
        self._drawing = False
        self._p1 = QPoint()
        self._p2 = QPoint()

    def undo(self) -> None:
        if self._shapes:
            self._shapes.pop()
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drawing = True
            self._p1 = event.position().toPoint()
            self._p2 = self._p1
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._drawing:
            self._p2 = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._drawing and event.button() == Qt.MouseButton.LeftButton:
            self._drawing = False
            self._p2 = event.position().toPoint()
            if (self._p2 - self._p1).manhattanLength() > 6:
                self._shapes.append((self.tool, self.color, QPoint(self._p1), QPoint(self._p2)))
            self.update()

    def _draw_shape(self, p: QPainter, tool: str, color_hex: str, p1: QPointF, p2: QPointF, stroke_w: float) -> None:
        pen = QPen(QColor(color_hex), stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        if tool == "rect":
            r = QRect(p1.toPoint(), p2.toPoint()).normalized()
            c = QColor(color_hex)
            c.setAlpha(28)
            p.setBrush(QBrush(c))
            p.drawRoundedRect(r, 6, 6)
        elif tool == "circle":
            r = QRect(p1.toPoint(), p2.toPoint()).normalized()
            p.drawEllipse(r)
        elif tool == "line":
            p.drawLine(p1, p2)
        elif tool == "arrow":
            p.drawLine(p1, p2)
            angle = math.atan2(p2.y() - p1.y(), p2.x() - p1.x())
            head = stroke_w * 4.2
            a1 = QPointF(p2.x() - head * math.cos(angle - 0.52), p2.y() - head * math.sin(angle - 0.52))
            a2 = QPointF(p2.x() - head * math.cos(angle + 0.52), p2.y() - head * math.sin(angle + 0.52))
            p.drawLine(p2, a1)
            p.drawLine(p2, a2)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._disp_pm)
        for tool, color, p1, p2 in self._shapes:
            self._draw_shape(p, tool, color, QPointF(p1), QPointF(p2), 3.0)
        if self._drawing:
            self._draw_shape(p, self.tool, self.color, QPointF(self._p1), QPointF(self._p2), 3.0)
        p.end()

    def render_final_pil(self) -> Image.Image:
        out = self._orig_qimg.copy()
        if not self._shapes:
            return _qimage_to_pil(out)
        sx = out.width() / max(1, self._disp_pm.width())
        sy = out.height() / max(1, self._disp_pm.height())
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for tool, color, p1, p2 in self._shapes:
            sp1 = QPointF(p1.x() * sx, p1.y() * sy)
            sp2 = QPointF(p2.x() * sx, p2.y() * sy)
            self._draw_shape(p, tool, color, sp1, sp2, max(3.0, 3.0 * sx))
        p.end()
        return _qimage_to_pil(out)


class PostPrintEditor(QWidget):
    """Tela 03 do Figma v2: Barra vertical ss. + print anotavel + popover branco de cores + ilha inferior."""

    request_ocr = Signal(object)  # PIL.Image
    saved_or_copied = Signal(str, str, object)

    def __init__(self, pil_img: Image.Image, saved_path: Path | None, cfg: dict) -> None:
        super().__init__()
        self._orig_pil = pil_img
        self._saved_path = saved_path
        self._cfg = cfg
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        sg = screen.availableGeometry()
        max_w = int(sg.width() * 0.68)
        max_h = int(sg.height() * 0.68)

        root_lay = QHBoxLayout(self)
        root_lay.setContentsMargins(18, 18, 18, 22)
        root_lay.setSpacing(14)

        # 1. Barra Vertical Flutuante "ss." (Tela 03 do Figma)
        dock = QFrame()
        dock.setObjectName("AnnoDock")
        dock.setFixedWidth(56)
        dock.setStyleSheet("QFrame#AnnoDock { background-color: #0D0D12; border: 1px solid #242428; border-radius: 28px; }")
        _shadow(dock, blur=30, y=10, alpha=160)
        dlay = QVBoxLayout(dock)
        dlay.setContentsMargins(10, 12, 10, 12)
        dlay.setSpacing(10)
        dlay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        brand = QLabel("ss.")
        brand.setFixedSize(36, 36)
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.setStyleSheet("QLabel { background-color: #FFFFFF; color: #000000; border-radius: 18px; font-family: 'Segoe UI'; font-size: 13px; font-weight: 800; border: none; }")
        dlay.addWidget(brand)

        sep = QFrame()
        sep.setFixedSize(22, 1)
        sep.setStyleSheet("QFrame { background-color: #27272A; border: none; }")
        dlay.addWidget(sep)

        self._tool_btns: dict[str, QPushButton] = {}
        for key, tip in [("rect", "Retangulo"), ("line", "Linha"), ("arrow", "Seta"), ("circle", "Circulo")]:
            b = QPushButton()
            b.setFixedSize(36, 36)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._select_tool(k))
            dlay.addWidget(b)
            self._tool_btns[key] = b

        btn_undo = QPushButton()
        btn_undo.setFixedSize(36, 36)
        btn_undo.setToolTip("Desfazer (Ctrl+Z)")
        btn_undo.setIcon(svg_icon("undo", "#A1A1AA", 16))
        btn_undo.setIconSize(QSize(16, 16))
        btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_undo.setStyleSheet("QPushButton { background-color: transparent; border: none; border-radius: 18px; } QPushButton:hover { background-color: #27272A; }")
        btn_undo.clicked.connect(lambda: self._canvas.undo())
        dlay.addWidget(btn_undo)

        root_lay.addWidget(dock, 0, Qt.AlignmentFlag.AlignTop)

        # 2. Coluna Direita: Print Card + Popover Branco de Cores + Ilha Inferior
        right_col = QVBoxLayout()
        right_col.setSpacing(12)

        shot_frame = QFrame()
        shot_frame.setObjectName("ShotFrame")
        shot_frame.setStyleSheet("QFrame#ShotFrame { background-color: #0A0A0C; border: 1px solid #2C2C30; border-radius: 16px; }")
        _shadow(shot_frame, blur=36, y=14, alpha=170)
        sfl = QVBoxLayout(shot_frame)
        sfl.setContentsMargins(6, 6, 6, 6)

        self._canvas = AnnotationCanvas(pil_img, max_w, max_h)
        sfl.addWidget(self._canvas)
        right_col.addWidget(shot_frame, 0, Qt.AlignmentFlag.AlignCenter)

        # Linha inferior: Ilha de Acoes + Popover Branco de Cores
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)
        bottom_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Ilha Inferior Preta (Copiar / Salvar PNG / Extrair Texto / Fechar)
        act_pill = QFrame()
        act_pill.setObjectName("ActionPill")
        act_pill.setStyleSheet("QFrame#ActionPill { background-color: #000000; border: 1px solid #242428; border-radius: 25px; }")
        _shadow(act_pill, blur=28, y=10, alpha=155)
        ap_lay = QHBoxLayout(act_pill)
        ap_lay.setContentsMargins(10, 8, 10, 8)
        ap_lay.setSpacing(8)

        btn_copy = QPushButton("  Copiar (Ctrl+V)")
        btn_copy.setFixedHeight(34)
        btn_copy.setIcon(svg_icon("copy", "#000000", 14))
        btn_copy.setIconSize(QSize(14, 14))
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.setStyleSheet("QPushButton { background-color: #FFFFFF; color: #000000; border: none; border-radius: 17px; padding: 0px 16px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 700; } QPushButton:hover { background-color: #E4E4E7; }")
        btn_copy.clicked.connect(self._on_copy)
        ap_lay.addWidget(btn_copy)

        btn_save = QPushButton("Salvar PNG")
        btn_save.setFixedHeight(34)
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet("QPushButton { background-color: #1C1C1E; color: #FFFFFF; border: none; border-radius: 17px; padding: 0px 14px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; } QPushButton:hover { background-color: #2C2C2E; }")
        btn_save.clicked.connect(self._on_save)
        ap_lay.addWidget(btn_save)

        btn_ocr = QPushButton("  Extrair Texto")
        btn_ocr.setFixedHeight(34)
        btn_ocr.setIcon(svg_icon("ocr", "#FFFFFF", 13))
        btn_ocr.setIconSize(QSize(13, 13))
        btn_ocr.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ocr.setStyleSheet("QPushButton { background-color: #1C1C1E; color: #FFFFFF; border: none; border-radius: 17px; padding: 0px 14px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; } QPushButton:hover { background-color: #2C2C2E; }")
        btn_ocr.clicked.connect(self._on_ocr)
        ap_lay.addWidget(btn_ocr)

        btn_x = QPushButton()
        btn_x.setFixedSize(34, 34)
        btn_x.setIcon(svg_icon("close", "#8E8E93", 12))
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.setStyleSheet("QPushButton { background-color: #1C1C1E; border: none; border-radius: 17px; } QPushButton:hover { background-color: #FF3B30; }")
        btn_x.clicked.connect(self.close)
        ap_lay.addWidget(btn_x)

        bottom_row.addWidget(act_pill)

        # Popover Branco "Cor do traco" (fiel a Tela 03 do Figma!)
        color_pop = QFrame()
        color_pop.setObjectName("ColorPop")
        color_pop.setStyleSheet("QFrame#ColorPop { background-color: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 18px; }")
        _shadow(color_pop, blur=24, y=8, alpha=110)
        cp_lay = QHBoxLayout(color_pop)
        cp_lay.setContentsMargins(12, 8, 12, 8)
        cp_lay.setSpacing(7)

        self._color_btns: dict[str, QPushButton] = {}
        for c_hex in ["#FF3B30", "#0A84FF", "#30D158", "#F59E0B", "#000000"]:
            cb = QPushButton()
            cb.setFixedSize(20, 20)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.clicked.connect(lambda _=False, ch=c_hex: self._select_color(ch))
            cp_lay.addWidget(cb)
            self._color_btns[c_hex] = cb

        bottom_row.addWidget(color_pop)
        right_col.addLayout(bottom_row)
        root_lay.addLayout(right_col)

        self._select_tool("arrow")
        self._select_color("#FF3B30")

        self.adjustSize()
        self.move(
            sg.x() + max(10, (sg.width() - self.width()) // 2),
            sg.y() + max(10, (sg.height() - self.height()) // 2),
        )

    def _select_tool(self, tool: str) -> None:
        self._canvas.tool = tool
        for k, b in self._tool_btns.items():
            active = k == tool
            bg = "#27272A" if active else "transparent"
            ic = "#FFFFFF" if active else "#A1A1AA"
            b.setStyleSheet(f"QPushButton {{ background-color: {bg}; border: none; border-radius: 18px; }} QPushButton:hover {{ background-color: #27272A; }}")
            b.setIcon(svg_icon(k, ic, 16))
            b.setIconSize(QSize(16, 16))

    def _select_color(self, color_hex: str) -> None:
        self._canvas.color = color_hex
        for c, b in self._color_btns.items():
            border = "2px solid #000000" if (c == color_hex and c != "#000000") else ("2px solid #0A84FF" if c == color_hex else "1px solid #D4D4D8")
            b.setStyleSheet(f"background-color: {c}; border: {border}; border-radius: 10px;")

    def _on_copy(self) -> None:
        final_img = self._canvas.render_final_pil()
        copy_image_to_clipboard(final_img)
        if self._saved_path:
            try:
                final_img.save(self._saved_path, "PNG")
            except Exception:
                pass
        self.saved_or_copied.emit("Print copiado", "Pronto para colar (Ctrl+V)", self._saved_path)
        self.close()

    def _on_save(self) -> None:
        final_img = self._canvas.render_final_pil()
        out_dir = get_pictures_dir(self._cfg)
        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = self._saved_path or (out_dir / f"ScreenSource_{ts}.png")
        final_img.save(path, "PNG")
        copy_image_to_clipboard(final_img)
        self.saved_or_copied.emit("PNG salvo e copiado", path.name, path)
        self.close()

    def _on_ocr(self) -> None:
        self.request_ocr.emit(self._orig_pil)
        self.close()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        elif event.key() == Qt.Key.Key_Z and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._canvas.undo()
        elif event.key() == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._on_copy()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if not self._canvas.geometry().contains(self._canvas.mapFromParent(pos)):
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
