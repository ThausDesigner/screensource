from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

SVG_TEMPLATES = {
    "print": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M4 8V6a2 2 0 0 1 2-2h2M4 16v2a2 2 0 0 0 2 2h2m8-16h2a2 2 0 0 1 2 2v2m-4 14h2a2 2 0 0 0 2-2v-2" stroke="{c}" stroke-width="2.2" stroke-linecap="round"/><circle cx="12" cy="12" r="3" fill="{c}"/></svg>',
    "ocr": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M5 7V5h14v2M12 5v14m-4 0h8" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "cam": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><rect x="3" y="6.5" width="13" height="11" rx="2.5" fill="{c}"/><path d="M16.5 10.5 21 7.8v8.4l-4.5-2.7v-3Z" fill="{c}"/></svg>',
    "mic": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><rect x="9" y="3" width="6" height="11" rx="3" fill="{c}"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3m-3.5 0h7" stroke="{c}" stroke-width="2" stroke-linecap="round"/></svg>',
    "speaker": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M11 5.5 6.5 9H3.5v6h3l4.5 3.5v-13Z" fill="{c}"/><path d="M15 9a4.5 4.5 0 0 1 0 6m2.8-8.8a8.5 8.5 0 0 1 0 11.6" stroke="{c}" stroke-width="2" stroke-linecap="round"/></svg>',
    "fullscreen": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3" stroke="{c}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "close": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M18 6 6 18M6 6l12 12" stroke="{c}" stroke-width="2.3" stroke-linecap="round"/></svg>',
    "check": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="m5 12.5 4.5 4.5L19 7.5" stroke="{c}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "copy": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><rect x="9" y="9" width="11" height="11" rx="2" stroke="{c}" stroke-width="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" stroke="{c}" stroke-width="2"/></svg>',
    "gear": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><circle cx="12" cy="12" r="3.5" stroke="{c}" stroke-width="2"/><path d="M12 2v3m0 14v3M4.93 4.93l2.12 2.12m9.9 9.9 2.12 2.12M2 12h3m14 0h3M4.93 19.07l2.12-2.12m9.9-9.9 2.12-2.12" stroke="{c}" stroke-width="2" stroke-linecap="round"/></svg>',
    "folder": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z" stroke="{c}" stroke-width="2"/></svg>',
    "rect": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><rect x="4.5" y="4.5" width="15" height="15" rx="3" stroke="{c}" stroke-width="2.1"/></svg>',
    "crop": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M6 2v14a2 2 0 0 0 2 2h14M18 22V8a2 2 0 0 0-2-2H2" stroke="{c}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "line": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M5 19 19 5" stroke="{c}" stroke-width="2.2" stroke-linecap="round"/></svg>',
    "arrow": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M7 17 17 7m0 0H9m8 0v8" stroke="{c}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "circle": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><circle cx="12" cy="12" r="7.5" stroke="{c}" stroke-width="2.1"/></svg>',
    "undo": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M9 14 4 9l5-5M4 9h10.5a5.5 5.5 0 0 1 0 11H11" stroke="{c}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "chevron": '<svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="m6 9 6 6 6-6" stroke="{c}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "ayvu": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><g fill="{c}" transform="translate(9 9) scale(.82)"><rect x="43" y="2" width="14" height="32" transform="rotate(0 50 50)"/><circle cx="50" cy="10" r="8" transform="rotate(45 50 50)"/><rect x="43" y="2" width="14" height="32" transform="rotate(90 50 50)"/><rect x="43" y="2" width="14" height="32" transform="rotate(135 50 50)"/><rect x="43" y="2" width="14" height="32" transform="rotate(180 50 50)"/><rect x="43" y="2" width="14" height="32" transform="rotate(225 50 50)"/><rect x="43" y="2" width="14" height="32" transform="rotate(270 50 50)"/><rect x="43" y="2" width="14" height="32" transform="rotate(315 50 50)"/></g></svg>',
}


def svg_pixmap(name: str, color: str = "#FFFFFF", size: int = 16) -> QPixmap:
    svg_str = SVG_TEMPLATES[name].replace("{c}", color)
    renderer = QSvgRenderer(QByteArray(svg_str.encode("utf-8")))
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def svg_icon(name: str, color: str = "#FFFFFF", size: int = 16) -> QIcon:
    return QIcon(svg_pixmap(name, color, size))
