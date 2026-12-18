import logging
import math
from datetime import datetime
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QFont, QIcon, QImage, QPainter, QPen, QPixmap, QTransform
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

from . import capture as capture_mod
from .capture import copy_image_to_clipboard
from .config import get_pictures_dir
from .icons import svg_icon, svg_pixmap

log = logging.getLogger("screensource.editor")

_CROP_CURSORS = {
    "nw": Qt.CursorShape.SizeFDiagCursor,
    "se": Qt.CursorShape.SizeFDiagCursor,
    "ne": Qt.CursorShape.SizeBDiagCursor,
    "sw": Qt.CursorShape.SizeBDiagCursor,
    "n": Qt.CursorShape.SizeVerCursor,
    "s": Qt.CursorShape.SizeVerCursor,
    "e": Qt.CursorShape.SizeHorCursor,
    "w": Qt.CursorShape.SizeHorCursor,
    "move": Qt.CursorShape.SizeAllCursor,
}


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


def _redo_icon(color: str, size: int = 16) -> QIcon:
    pm = svg_pixmap("undo", color, size)
    return QIcon(pm.transformed(QTransform().scale(-1, 1)))


def _save_png_to_disk(img: Image.Image, cfg: dict, existing_path: Path | None = None) -> Path:
    if existing_path is not None:
        existing_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(existing_path, "PNG")
        return existing_path

    save_fn = getattr(capture_mod, "save_screenshot_image", None)
    if callable(save_fn):
        return Path(save_fn(img, cfg))

    out_dir = get_pictures_dir(cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    path = out_dir / f"ScreenSource_{ts}.png"
    idx = 1
    while path.exists():
        path = out_dir / f"ScreenSource_{ts}_{idx:02d}.png"
        idx += 1
    img.save(path, "PNG")
    return path


class AnnotationCanvas(QWidget):
    """Canvas com preview do print, recorte ajustável (crop) e desenho vetorial (rect, line, arrow, circle)."""

    size_changed = Signal()
    history_changed = Signal(bool, bool)  # (can_undo, can_redo)
    crop_pending_changed = Signal(bool)

    def __init__(self, pil_img: Image.Image, max_w: int, max_h: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._max_w = max_w
        self._max_h = max_h
        self._orig_qimg = _pil_to_qimage(pil_img)
        self._undo_stack: list[tuple[QImage, list[tuple[str, str, QPoint, QPoint]]]] = []
        self._redo_stack: list[tuple[QImage, list[tuple[str, str, QPoint, QPoint]]]] = []
        self._shapes: list[tuple[str, str, QPoint, QPoint]] = []
        self._rebuild_display()
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        self.tool = "crop"  # crop | rect | line | arrow | circle
        self.color = "#FF3B30"
        self._drawing = False
        self._p1 = QPoint()
        self._p2 = QPoint()

        self._crop_rect: QRect | None = None
        self._crop_mode: str | None = None
        self._crop_drag_start = QPoint()
        self._crop_orig_rect = QRect()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    def has_pending_crop(self) -> bool:
        return (
            self._crop_rect is not None
            and self._crop_rect.width() >= 10
            and self._crop_rect.height() >= 10
        )

    def set_tool(self, tool: str) -> None:
        self.tool = tool
        if tool != "crop" and self._crop_rect is not None:
            self.cancel_crop()
        self.setCursor(Qt.CursorShape.CrossCursor)

    def cancel_crop(self) -> None:
        had_crop = self._crop_rect is not None
        self._crop_rect = None
        self._crop_mode = None
        self._drawing = False
        self.setCursor(Qt.CursorShape.CrossCursor)
        if had_crop:
            self.crop_pending_changed.emit(False)
            self.update()

    def confirm_crop(self) -> bool:
        if not self.has_pending_crop():
            return False
        rect = QRect(self._crop_rect)
        self._crop_rect = None
        self._crop_mode = None
        self._drawing = False
        self.crop_pending_changed.emit(False)
        self._apply_crop(rect)
        return True

    def _rebuild_display(self) -> None:
        ow, oh = self._orig_qimg.width(), self._orig_qimg.height()
        scale = min(1.0, self._max_w / max(1, ow), self._max_h / max(1, oh))
        self._scale = scale
        self._disp_w = max(200, int(ow * scale))
        self._disp_h = max(120, int(oh * scale))
        self._disp_pm = QPixmap.fromImage(self._orig_qimg).scaled(
            self._disp_w,
            self._disp_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setFixedSize(self._disp_pm.width(), self._disp_pm.height())
        self.update()

    def _push_undo_state(self) -> None:
        self._undo_stack.append((self._orig_qimg.copy(), list(self._shapes)))
        self._redo_stack.clear()
        self.history_changed.emit(self.can_undo, self.can_redo)

    def undo(self) -> None:
        if not self._undo_stack:
            return
        self.cancel_crop()
        self._redo_stack.append((self._orig_qimg.copy(), list(self._shapes)))
        prev_img, prev_shapes = self._undo_stack.pop()
        resized = prev_img.size() != self._orig_qimg.size()
        self._orig_qimg = prev_img
        self._shapes = prev_shapes
        if resized:
            self._rebuild_display()
            self.size_changed.emit()
        else:
            self.update()
        self.history_changed.emit(self.can_undo, self.can_redo)

    def redo(self) -> None:
        if not self._redo_stack:
            return
        self.cancel_crop()
        self._undo_stack.append((self._orig_qimg.copy(), list(self._shapes)))
        next_img, next_shapes = self._redo_stack.pop()
        resized = next_img.size() != self._orig_qimg.size()
        self._orig_qimg = next_img
        self._shapes = next_shapes
        if resized:
            self._rebuild_display()
            self.size_changed.emit()
        else:
            self.update()
        self.history_changed.emit(self.can_undo, self.can_redo)

    def _clamp_pt(self, pt: QPoint) -> QPoint:
        x = max(0, min(pt.x(), self._disp_pm.width()))
        y = max(0, min(pt.y(), self._disp_pm.height()))
        return QPoint(x, y)

    def _crop_handle_rects(self, r: QRect, hit_size: int = 12) -> dict[str, QRect]:
        hs = hit_size // 2
        cx = (r.left() + r.right()) // 2
        cy = (r.top() + r.bottom()) // 2
        pts = {
            "nw": QPoint(r.left(), r.top()),
            "n": QPoint(cx, r.top()),
            "ne": QPoint(r.right(), r.top()),
            "e": QPoint(r.right(), cy),
            "se": QPoint(r.right(), r.bottom()),
            "s": QPoint(cx, r.bottom()),
            "sw": QPoint(r.left(), r.bottom()),
            "w": QPoint(r.left(), cy),
        }
        return {k: QRect(p.x() - hs, p.y() - hs, hit_size, hit_size) for k, p in pts.items()}

    def _hit_test_crop(self, pt: QPoint) -> str | None:
        if self._crop_rect is None:
            return None
        for name, hrect in self._crop_handle_rects(self._crop_rect).items():
            if hrect.contains(pt):
                return name
        if self._crop_rect.contains(pt):
            return "move"
        return None

    def _apply_crop(self, disp_rect: QRect) -> None:
        sx = self._orig_qimg.width() / max(1, self._disp_pm.width())
        sy = self._orig_qimg.height() / max(1, self._disp_pm.height())

        # Primeiro consolida eventuais anotações na imagem atual antes do recorte
        baked = self._bake_shapes_onto_qimage()
        self._push_undo_state()

        cx = max(0, int(round(disp_rect.x() * sx)))
        cy = max(0, int(round(disp_rect.y() * sy)))
        cw = max(10, min(baked.width() - cx, int(round(disp_rect.width() * sx))))
        ch = max(10, min(baked.height() - cy, int(round(disp_rect.height() * sy))))

        self._orig_qimg = baked.copy(cx, cy, cw, ch)
        self._shapes.clear()
        self._rebuild_display()
        self.size_changed.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = self._clamp_pt(event.position().toPoint())
        if self.tool == "crop":
            hit = self._hit_test_crop(pt)
            if hit is not None and self._crop_rect is not None:
                self._crop_mode = hit
                self._crop_drag_start = pt
                self._crop_orig_rect = QRect(self._crop_rect)
                self._drawing = True
            else:
                self._crop_mode = "new"
                self._p1 = pt
                self._p2 = pt
                self._crop_rect = QRect(pt, pt)
                self._drawing = True
            self.update()
        else:
            self._drawing = True
            self._p1 = pt
            self._p2 = pt
            self.update()

    def mouseMoveEvent(self, event) -> None:
        pt = self._clamp_pt(event.position().toPoint())
        if self.tool == "crop":
            if self._drawing and self._crop_mode is not None:
                w, h = self._disp_pm.width(), self._disp_pm.height()
                if self._crop_mode == "new":
                    self._p2 = pt
                    self._crop_rect = QRect(self._p1, self._p2).normalized()
                elif self._crop_mode == "move":
                    delta = pt - self._crop_drag_start
                    r = QRect(self._crop_orig_rect)
                    nx = max(0, min(w - r.width(), r.x() + delta.x()))
                    ny = max(0, min(h - r.height(), r.y() + delta.y()))
                    r.moveTopLeft(QPoint(nx, ny))
                    self._crop_rect = r
                else:
                    r = QRect(self._crop_orig_rect)
                    left, top, right, bottom = r.left(), r.top(), r.right(), r.bottom()
                    min_sz = 10
                    if "w" in self._crop_mode:
                        left = max(0, min(right - min_sz, pt.x()))
                    if "e" in self._crop_mode:
                        right = min(w - 1, max(left + min_sz, pt.x()))
                    if "n" in self._crop_mode:
                        top = max(0, min(bottom - min_sz, pt.y()))
                    if "s" in self._crop_mode:
                        bottom = min(h - 1, max(top + min_sz, pt.y()))
                    self._crop_rect = QRect(QPoint(left, top), QPoint(right, bottom)).normalized()
                self.update()
            elif self._crop_rect is not None:
                hit = self._hit_test_crop(pt)
                self.setCursor(_CROP_CURSORS.get(hit, Qt.CursorShape.CrossCursor))
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
        elif self._drawing:
            self._p2 = pt
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if not self._drawing or event.button() != Qt.MouseButton.LeftButton:
            return
        self._drawing = False
        pt = self._clamp_pt(event.position().toPoint())
        if self.tool == "crop":
            self._crop_mode = None
            if self._crop_rect is None or self._crop_rect.width() < 10 or self._crop_rect.height() < 10:
                self.cancel_crop()
            else:
                self.crop_pending_changed.emit(True)
                self.update()
        else:
            self._p2 = pt
            if (self._p2 - self._p1).manhattanLength() > 6:
                self._push_undo_state()
                self._shapes.append((self.tool, self.color, QPoint(self._p1), QPoint(self._p2)))
            self.update()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.tool == "crop" and self.has_pending_crop():
            pt = self._clamp_pt(event.position().toPoint())
            if self._crop_rect is not None and self._crop_rect.contains(pt):
                self.confirm_crop()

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

        if self.tool == "crop" and self._crop_rect is not None:
            r = self._crop_rect.normalized()
            shade = QColor(0, 0, 0, 125)
            w, h = self._disp_pm.width(), self._disp_pm.height()
            p.fillRect(0, 0, w, r.top(), shade)
            p.fillRect(0, r.bottom() + 1, w, h - r.bottom() - 1, shade)
            p.fillRect(0, r.top(), r.left(), r.height(), shade)
            p.fillRect(r.right() + 1, r.top(), w - r.right() - 1, r.height(), shade)
            if r.width() > 2 and r.height() > 2:
                # Linhas sutis da regra dos terços
                grid_pen = QPen(QColor(255, 255, 255, 55), 1)
                p.setPen(grid_pen)
                for i in (1, 2):
                    gx = r.left() + (r.width() * i) // 3
                    gy = r.top() + (r.height() * i) // 3
                    p.drawLine(gx, r.top(), gx, r.bottom())
                    p.drawLine(r.left(), gy, r.right(), gy)

                p.setPen(QPen(QColor("#0A84FF"), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(r)

                # Alças de redimensionamento
                p.setPen(QPen(QColor("#0A84FF"), 1.5))
                p.setBrush(QBrush(QColor("#FFFFFF")))
                for hrect in self._crop_handle_rects(r, hit_size=8).values():
                    p.drawRoundedRect(hrect, 2, 2)

                sx = self._orig_qimg.width() / max(1, w)
                sy = self._orig_qimg.height() / max(1, h)
                dim_txt = f"{int(round(r.width() * sx))} × {int(round(r.height() * sy))}"
                if not self._drawing:
                    dim_txt += " · Enter"
                font = QFont("Consolas", 9, QFont.Weight.Bold)
                p.setFont(font)
                fm = p.fontMetrics()
                tw = fm.horizontalAdvance(dim_txt) + 16
                th = 22
                bx = max(4, min(r.left(), w - tw - 4))
                by = max(4, r.top() - th - 6)
                p.setPen(QPen(QColor("#2C2C30"), 1))
                p.setBrush(QBrush(QColor("#000000")))
                p.drawRoundedRect(bx, by, tw, th, 10, 10)
                p.setPen(QColor("#FFFFFF"))
                p.drawText(QRect(bx, by, tw, th), Qt.AlignmentFlag.AlignCenter, dim_txt)
        elif self._drawing:
            self._draw_shape(p, self.tool, self.color, QPointF(self._p1), QPointF(self._p2), 3.0)
        p.end()

    def _bake_shapes_onto_qimage(self) -> QImage:
        out = self._orig_qimg.copy()
        if not self._shapes:
            return out
        sx = out.width() / max(1, self._disp_pm.width())
        sy = out.height() / max(1, self._disp_pm.height())
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for tool, color, p1, p2 in self._shapes:
            sp1 = QPointF(p1.x() * sx, p1.y() * sy)
            sp2 = QPointF(p2.x() * sx, p2.y() * sy)
            self._draw_shape(p, tool, color, sp1, sp2, max(3.0, 3.0 * sx))
        p.end()
        return out

    def render_final_pil(self) -> Image.Image:
        return _qimage_to_pil(self._bake_shapes_onto_qimage())


class PostPrintEditor(QWidget):
    """Tela 03 do Figma v2: Barra vertical ss. + print anotável + popover branco de cores + ilha inferior."""

    request_ocr = Signal(object)  # PIL.Image
    saved_or_copied = Signal(str, str, object)  # (title, subtitle, Path | None)
    saved = Signal(str)  # str(path)
    copied = Signal(object, object)  # (PIL.Image, Path | None)

    def __init__(self, pil_img: Image.Image, saved_path: Path | None = None, cfg: dict | None = None) -> None:
        super().__init__()
        self._orig_pil = pil_img
        self._saved_path = saved_path
        self._cfg = cfg or {}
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

        brand = QLabel()
        brand.setFixedSize(36, 36)
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.setPixmap(svg_pixmap("ayvu", "#000000", 22))
        brand.setStyleSheet("QLabel { background-color: #FFFFFF; border-radius: 18px; border: none; }")
        dlay.addWidget(brand)

        sep = QFrame()
        sep.setFixedSize(22, 1)
        sep.setStyleSheet("QFrame { background-color: #27272A; border: none; }")
        dlay.addWidget(sep)

        self._tool_btns: dict[str, QPushButton] = {}
        for key, tip in [
            ("crop", "Recortar"),
            ("rect", "Retângulo"),
            ("line", "Linha"),
            ("arrow", "Seta"),
            ("circle", "Círculo"),
        ]:
            b = QPushButton()
            b.setFixedSize(36, 36)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._select_tool(k))
            dlay.addWidget(b)
            self._tool_btns[key] = b

        self._btn_undo = QPushButton()
        self._btn_undo.setFixedSize(36, 36)
        self._btn_undo.setToolTip("Desfazer (Ctrl+Z)")
        self._btn_undo.setIconSize(QSize(16, 16))
        self._btn_undo.setStyleSheet(
            "QPushButton { background-color: transparent; border: none; border-radius: 18px; } "
            "QPushButton:hover:enabled { background-color: #27272A; }"
        )
        self._btn_undo.clicked.connect(lambda: self._canvas.undo())
        dlay.addWidget(self._btn_undo)

        self._btn_redo = QPushButton()
        self._btn_redo.setFixedSize(36, 36)
        self._btn_redo.setToolTip("Refazer (Ctrl+Y)")
        self._btn_redo.setIconSize(QSize(16, 16))
        self._btn_redo.setStyleSheet(
            "QPushButton { background-color: transparent; border: none; border-radius: 18px; } "
            "QPushButton:hover:enabled { background-color: #27272A; }"
        )
        self._btn_redo.clicked.connect(lambda: self._canvas.redo())
        dlay.addWidget(self._btn_redo)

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
        self._canvas.size_changed.connect(self._recenter)
        self._canvas.history_changed.connect(self._update_history_buttons)
        self._canvas.crop_pending_changed.connect(self._on_crop_pending_changed)
        sfl.addWidget(self._canvas)
        right_col.addWidget(shot_frame, 0, Qt.AlignmentFlag.AlignCenter)

        # Linha inferior: Ilha de Ações + Popover Branco de Cores
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)
        bottom_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Ilha Inferior Preta (Aplicar recorte / Copiar / Salvar PNG / Extrair Texto / Fechar)
        act_pill = QFrame()
        act_pill.setObjectName("ActionPill")
        act_pill.setStyleSheet("QFrame#ActionPill { background-color: #000000; border: 1px solid #242428; border-radius: 25px; }")
        _shadow(act_pill, blur=28, y=10, alpha=155)
        ap_lay = QHBoxLayout(act_pill)
        ap_lay.setContentsMargins(10, 8, 10, 8)
        ap_lay.setSpacing(8)

        self._btn_apply_crop = QPushButton("  Aplicar recorte")
        self._btn_apply_crop.setFixedHeight(34)
        self._btn_apply_crop.setIcon(svg_icon("check", "#FFFFFF", 14))
        self._btn_apply_crop.setIconSize(QSize(14, 14))
        self._btn_apply_crop.setToolTip("Confirmar recorte (Enter)")
        self._btn_apply_crop.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_apply_crop.setStyleSheet(
            "QPushButton { background-color: #0A84FF; color: #FFFFFF; border: none; border-radius: 17px; "
            "padding: 0px 14px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 700; } "
            "QPushButton:hover { background-color: #0070E0; }"
        )
        self._btn_apply_crop.clicked.connect(lambda: self._canvas.confirm_crop())
        self._btn_apply_crop.setVisible(False)
        ap_lay.addWidget(self._btn_apply_crop)

        btn_copy = QPushButton("  Copiar (Ctrl+C)")
        btn_copy.setFixedHeight(34)
        btn_copy.setIcon(svg_icon("copy", "#000000", 14))
        btn_copy.setIconSize(QSize(14, 14))
        btn_copy.setToolTip("Copiar para a área de transferência (Ctrl+C)")
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.setStyleSheet(
            "QPushButton { background-color: #FFFFFF; color: #000000; border: none; border-radius: 17px; "
            "padding: 0px 16px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 700; } "
            "QPushButton:hover { background-color: #E4E4E7; }"
        )
        btn_copy.clicked.connect(self._on_copy)
        ap_lay.addWidget(btn_copy)

        btn_save = QPushButton("Salvar PNG")
        btn_save.setFixedHeight(34)
        btn_save.setToolTip("Salvar PNG em disco e copiar (Ctrl+S)")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(
            "QPushButton { background-color: #1C1C1E; color: #FFFFFF; border: none; border-radius: 17px; "
            "padding: 0px 14px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; } "
            "QPushButton:hover { background-color: #2C2C2E; }"
        )
        btn_save.clicked.connect(self._on_save)
        ap_lay.addWidget(btn_save)

        btn_ocr = QPushButton("  Extrair Texto")
        btn_ocr.setFixedHeight(34)
        btn_ocr.setIcon(svg_icon("ocr", "#FFFFFF", 13))
        btn_ocr.setIconSize(QSize(13, 13))
        btn_ocr.setToolTip("Reconhecer texto da imagem (OCR offline)")
        btn_ocr.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ocr.setStyleSheet(
            "QPushButton { background-color: #1C1C1E; color: #FFFFFF; border: none; border-radius: 17px; "
            "padding: 0px 14px; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; } "
            "QPushButton:hover { background-color: #2C2C2E; }"
        )
        btn_ocr.clicked.connect(self._on_ocr)
        ap_lay.addWidget(btn_ocr)

        btn_x = QPushButton()
        btn_x.setFixedSize(34, 34)
        btn_x.setToolTip("Fechar (Esc)")
        btn_x.setIcon(svg_icon("close", "#8E8E93", 12))
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.setStyleSheet(
            "QPushButton { background-color: #1C1C1E; border: none; border-radius: 17px; } "
            "QPushButton:hover { background-color: #FF3B30; }"
        )
        btn_x.clicked.connect(self.close)
        ap_lay.addWidget(btn_x)

        bottom_row.addWidget(act_pill)

        # Popover Branco "Cor do traço" (fiel à Tela 03 do Figma)
        color_pop = QFrame()
        color_pop.setObjectName("ColorPop")
        color_pop.setStyleSheet("QFrame#ColorPop { background-color: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 18px; }")
        _shadow(color_pop, blur=24, y=8, alpha=110)
        cp_lay = QHBoxLayout(color_pop)
        cp_lay.setContentsMargins(12, 8, 12, 8)
        cp_lay.setSpacing(7)

        self._color_btns: dict[str, QPushButton] = {}
        for c_hex in ["#FF3B30", "#0A84FF", "#30D158", "#F59E0B", "#FFFFFF", "#000000"]:
            cb = QPushButton()
            cb.setFixedSize(20, 20)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.clicked.connect(lambda _=False, ch=c_hex: self._select_color(ch))
            cp_lay.addWidget(cb)
            self._color_btns[c_hex] = cb

        bottom_row.addWidget(color_pop)
        right_col.addLayout(bottom_row)
        root_lay.addLayout(right_col)

        self._update_history_buttons(False, False)
        self._select_tool("crop")
        self._select_color("#FF3B30")

        self._sg = sg
        self._recenter()

    def _update_history_buttons(self, can_undo: bool, can_redo: bool) -> None:
        self._btn_undo.setEnabled(can_undo)
        self._btn_undo.setIcon(svg_icon("undo", "#A1A1AA" if can_undo else "#3F3F46", 16))
        self._btn_undo.setCursor(Qt.CursorShape.PointingHandCursor if can_undo else Qt.CursorShape.ArrowCursor)

        self._btn_redo.setEnabled(can_redo)
        self._btn_redo.setIcon(_redo_icon("#A1A1AA" if can_redo else "#3F3F46", 16))
        self._btn_redo.setCursor(Qt.CursorShape.PointingHandCursor if can_redo else Qt.CursorShape.ArrowCursor)

    def _on_crop_pending_changed(self, pending: bool) -> None:
        self._btn_apply_crop.setVisible(pending)

    def _recenter(self) -> None:
        self.adjustSize()
        self.move(
            self._sg.x() + max(10, (self._sg.width() - self.width()) // 2),
            self._sg.y() + max(10, (self._sg.height() - self.height()) // 2),
        )

    def _select_tool(self, tool: str) -> None:
        self._canvas.set_tool(tool)
        for k, b in self._tool_btns.items():
            active = k == tool
            bg = "#27272A" if active else "transparent"
            ic = "#FFFFFF" if active else "#A1A1AA"
            b.setStyleSheet(
                f"QPushButton {{ background-color: {bg}; border: none; border-radius: 18px; }} "
                f"QPushButton:hover {{ background-color: #27272A; }}"
            )
            b.setIcon(svg_icon(k, ic, 16))
            b.setIconSize(QSize(16, 16))

    def _select_color(self, color_hex: str) -> None:
        self._canvas.color = color_hex
        for c, b in self._color_btns.items():
            if c == color_hex:
                border = "2px solid #0A84FF" if c in ("#000000", "#FFFFFF") else "2px solid #000000"
            else:
                border = "1px solid #D4D4D8"
            b.setStyleSheet(f"background-color: {c}; border: {border}; border-radius: 10px;")

    def _on_copy(self) -> None:
        final_img = self._canvas.render_final_pil()
        copy_image_to_clipboard(final_img)
        if self._saved_path is not None or bool(self._cfg.get("save_screenshots", True)):
            try:
                self._saved_path = _save_png_to_disk(final_img, self._cfg, self._saved_path)
                self.saved.emit(str(self._saved_path))
            except Exception:
                log.exception("Falha ao salvar PNG ao copiar print")
        self.copied.emit(final_img, self._saved_path)
        self.saved_or_copied.emit("Print copiado", "Pronto para colar (Ctrl+V)", self._saved_path)
        self.close()

    def _on_save(self) -> None:
        final_img = self._canvas.render_final_pil()
        path = _save_png_to_disk(final_img, self._cfg, self._saved_path)
        self._saved_path = path
        copy_image_to_clipboard(final_img)
        self.saved.emit(str(path))
        self.copied.emit(final_img, path)
        self.saved_or_copied.emit("PNG salvo e copiado", path.name, path)
        self.close()

    def _on_ocr(self) -> None:
        self.request_ocr.emit(self._canvas.render_final_pil())
        self.close()

    def keyPressEvent(self, event) -> None:
        mods = event.modifiers()
        key = event.key()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

        if key == Qt.Key.Key_Escape:
            if self._canvas.has_pending_crop():
                self._canvas.cancel_crop()
            else:
                self.close()
        elif ctrl and key == Qt.Key.Key_Z and shift:
            self._canvas.redo()
        elif ctrl and key == Qt.Key.Key_Y:
            self._canvas.redo()
        elif ctrl and key == Qt.Key.Key_Z:
            self._canvas.undo()
        elif ctrl and key == Qt.Key.Key_C:
            self._on_copy()
        elif ctrl and key == Qt.Key.Key_S:
            self._on_save()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._canvas.has_pending_crop():
                self._canvas.confirm_crop()
            else:
                self._on_copy()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            canvas_rect = QRect(self._canvas.mapTo(self, QPoint(0, 0)), self._canvas.size())
            if not canvas_rect.contains(pos):
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
