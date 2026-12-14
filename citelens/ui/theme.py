"""Visual theme, color tokens, and crisp SVG vector icon helpers for CiteLens (PyQt6)."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

SVG_PATHS: dict[str, str] = {
    "library": "M4 5H20V19H4Z M9 5V19 M13 9H17 M13 13H17",
    "reader": "M4 4H11A3 3 0 0 1 14 7V20A2 2 0 0 0 12 18H4Z M20 4H13A3 3 0 0 0 10 7V20A2 2 0 0 1 12 18H20Z",
    "folder": "M3 19V5H10L12 7H21V19Z",
    "refresh": "M21 10A9 9 0 1 0 20 16 M21 4V10H15",
    "download": "M12 3V15 M7 10L12 15L17 10 M4 19H20",
    "sparkle": "M12 3Q13 11 21 12Q13 13 12 21Q11 13 3 12Q11 11 12 3Z M19 3V7 M17 5H21",
    "highlight": "M15 4L20 9L10 19H5V14Z M4 21H20",
    "search": "M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10 M15 15L21 21",
    "settings": "M10 2H14L14.6 4.5L17 5.5L19.3 4.2L21.3 7.7L19.5 9.5V14.5L21.3 16.3L19.3 19.8L17 18.5L14.6 19.5L14 22H10L9.4 19.5L7 18.5L4.7 19.8L2.7 16.3L4.5 14.5V9.5L2.7 7.7L4.7 4.2L7 5.5L9.4 4.5Z M15.5 12A3.5 3.5 0 1 1 8.5 12A3.5 3.5 0 1 1 15.5 12",
    "plus": "M12 5V19 M5 12H19",
    "copy": "M9 9H20V20H9Z M5 15H4V4H15V5",
    "export": "M12 15V3 M7 8L12 3L17 8 M4 16V20H20V16",
    "globe": "M12 2A10 10 0 1 0 12 22A10 10 0 1 0 12 2Z M2 12H22 M12 2A15 15 0 0 1 16 12A15 15 0 0 1 12 22A15 15 0 0 1 8 12A15 15 0 0 1 12 2Z",
    "pdf": "M6 2H14L19 7V22H6Z M14 2V7H19 M9 13H15 M9 17H13",
    "star": "M12 2L15 9L22 9.5L16.5 14L18.2 21L12 17.3L5.8 21L7.5 14L2 9.5L9 9Z",
    "back": "M15 18L9 12L15 6",
    "next": "M9 6L15 12L9 18",
    "zoom_in": "M11 4A7 7 0 1 0 11 18A7 7 0 1 0 11 4Z M16 16L21 21 M11 8V14 M8 11H14",
    "zoom_out": "M11 4A7 7 0 1 0 11 18A7 7 0 1 0 11 4Z M16 16L21 21 M8 11H14",
    "outline": "M4 6H20 M4 12H16 M4 18H18",
    "moon": "M20 14.5A8.5 8.5 0 1 1 9.5 4A6.5 6.5 0 0 0 20 14.5Z",
    "chat": "M4 5H20V16H9L4 20Z M8 9H16 M8 12H13",
    "clean": "M3 17L9 11L13 15L21 7 M15 7H21V13",
    "link": "M10 13A4 4 0 0 0 15.6 13L18.4 10.2A4 4 0 0 0 12.8 4.6L11 6.4 M14 11A4 4 0 0 0 8.4 11L5.6 13.8A4 4 0 0 0 11.2 19.4L13 17.6",
    "close": "M6 6L18 18 M18 6L6 18",
    "trash": "M4 7H20 M10 11V17 M14 11V17 M6 7L7 20H17L18 7 M9 7V4H15V7",
    "check": "M4 12L9 17L20 6",
    "bolt": "M13 2L4 14H11L10 22L20 10H13Z",
}


def make_icon(name: str, color: str = "#475569", size: int = 48) -> QIcon:
    if name == "logo":
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<rect width="24" height="24" rx="6" fill="#1d4ed8"/>'
            '<circle cx="11" cy="11" r="5.5" fill="none" stroke="#ffffff" stroke-width="2.1"/>'
            '<path d="M15.2 15.2L19.5 19.5" stroke="#93c5fd" stroke-width="2.4" stroke-linecap="round"/>'
            '<path d="M8.8 11H13.2 M11 8.8V13.2" stroke="#fde68a" stroke-width="1.8" stroke-linecap="round"/>'
            '</svg>'
        )
    else:
        path_d = SVG_PATHS.get(name, SVG_PATHS["pdf"])
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            f'<path d="{path_d}" fill="none" stroke="{color}" stroke-width="1.85" '
            f'stroke-linecap="round" stroke-linejoin="round"/></svg>'
        )
    renderer = QSvgRenderer(svg.encode("utf-8"))
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return QIcon(pm)


def qcolor_with_alpha(hex_color: str, alpha: int) -> QColor:
    c = QColor(hex_color)
    c.setAlpha(alpha)
    return c


APP_STYLESHEET = """
QMainWindow, QWidget {
    font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
    font-size: 13px;
    color: #1e293b;
}

QWidget#centralRoot {
    background: #f8fafc;
}

/* Left Activity Rail */
QWidget#activityRail {
    background: #0f172a;
    border-right: 1px solid #1e293b;
}
QToolButton#railBtn {
    background: transparent;
    color: #94a3b8;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 0px;
    padding: 10px 4px;
    font-size: 11px;
    font-weight: 600;
}
QToolButton#railBtn:hover {
    background: #1e293b;
    color: #e2e8f0;
}
QToolButton#railBtn:checked {
    background: #1e293b;
    color: #ffffff;
    border-left: 3px solid #60a5fa;
}

/* Top Header Bar */
QWidget#topBar {
    background: #ffffff;
    border-bottom: 1px solid #e2e8f0;
}
QLabel#brandTitle {
    font-size: 15px;
    font-weight: 700;
    color: #0f172a;
}
QLabel#brandSub {
    font-size: 11px;
    color: #64748b;
}
QLabel#sectionHeader {
    font-size: 12px;
    font-weight: 700;
    color: #334155;
    letter-spacing: 0.2px;
}
QLabel#mutedLabel {
    font-size: 12px;
    color: #64748b;
}
QLabel#pillBadge {
    background: #eff6ff;
    color: #1d4ed8;
    border: 1px solid #bfdbfe;
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}

/* Panels & Cards */
QWidget#sidebarPane {
    background: #f1f5f9;
    border-right: 1px solid #e2e8f0;
}
QWidget#whitePane {
    background: #ffffff;
}
QFrame#card {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
}
QFrame#softCard {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 9px;
}
QFrame#evidenceDrawer {
    background: #fffbeb;
    border: 1px solid #fcd34d;
    border-radius: 10px;
}
QFrame#pdfToolbar {
    background: #ffffff;
    border-bottom: 1px solid #e2e8f0;
}

/* Buttons */
QPushButton {
    border: 1px solid #cbd5e1;
    border-radius: 7px;
    background: #ffffff;
    color: #1e293b;
    padding: 6px 12px;
    font-weight: 500;
}
QPushButton:hover {
    background: #f1f5f9;
    border-color: #94a3b8;
}
QPushButton:pressed {
    background: #e2e8f0;
}
QPushButton:disabled {
    background: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}
QPushButton#primaryBtn {
    background: #2563eb;
    color: #ffffff;
    border: 1px solid #1d4ed8;
    font-weight: 600;
    padding: 7px 14px;
}
QPushButton#primaryBtn:hover {
    background: #1d4ed8;
}
QPushButton#primaryBtn:disabled {
    background: #93c5fd;
    border-color: #93c5fd;
    color: #ffffff;
}
QPushButton#accentBtn {
    background: #7c3aed;
    color: #ffffff;
    border: 1px solid #6d28d9;
    font-weight: 600;
    padding: 7px 14px;
}
QPushButton#accentBtn:hover {
    background: #6d28d9;
}
QPushButton#ghostBtn {
    background: transparent;
    border: 1px solid transparent;
    color: #334155;
    padding: 5px 9px;
}
QPushButton#ghostBtn:hover {
    background: #e2e8f0;
}
QPushButton#ghostBtn:checked {
    background: #dbeafe;
    color: #1d4ed8;
    border-color: #93c5fd;
}
QPushButton#chipBtn {
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
    border: 1px solid #cbd5e1;
    background: #ffffff;
}
QPushButton#chipBtn:checked {
    background: #1e293b;
    color: #ffffff;
    border-color: #0f172a;
}

/* Inputs & Combos */
QLineEdit, QComboBox, QSpinBox, QTextEdit, QPlainTextEdit {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 7px;
    padding: 5px 9px;
    color: #0f172a;
    selection-background-color: #bfdbfe;
    selection-color: #0f172a;
}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border: 1.5px solid #2563eb;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}

/* Tables & Trees */
QTreeWidget {
    background: transparent;
    border: none;
    outline: 0;
    color: #334155;
}
QTreeWidget::item {
    padding: 5px 6px;
    border-radius: 6px;
    margin: 1px 4px;
}
QTreeWidget::item:hover {
    background: #e2e8f0;
}
QTreeWidget::item:selected {
    background: #dbeafe;
    color: #1d4ed8;
    font-weight: 600;
}

QTableWidget {
    background: #ffffff;
    border: none;
    gridline-color: #f1f5f9;
    selection-background-color: #eff6ff;
    selection-color: #0f172a;
    outline: 0;
}
QTableWidget::item {
    padding: 6px 8px;
    border-bottom: 1px solid #f1f5f9;
}
QTableWidget::item:selected {
    background: #dbeafe;
    color: #0f172a;
}
QHeaderView::section {
    background: #f8fafc;
    color: #475569;
    font-weight: 700;
    font-size: 12px;
    border: none;
    border-bottom: 1px solid #e2e8f0;
    border-right: 1px solid #f1f5f9;
    padding: 7px 8px;
}

/* Tabs */
QTabWidget::pane {
    border: none;
    background: #ffffff;
}
QTabBar::tab {
    background: #f1f5f9;
    color: #475569;
    padding: 7px 14px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 600;
    font-size: 12px;
}
QTabBar::tab:hover {
    color: #1e293b;
    background: #e2e8f0;
}
QTabBar::tab:selected {
    background: #ffffff;
    color: #1d4ed8;
    border-bottom: 2px solid #2563eb;
}

/* Splitter & Scrollbars */
QSplitter::handle {
    background: #e2e8f0;
}
QSplitter::handle:hover {
    background: #60a5fa;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #cbd5e1;
    border-radius: 5px;
    min-height: 32px;
}
QScrollBar::handle:vertical:hover {
    background: #94a3b8;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: #cbd5e1;
    border-radius: 5px;
    min-width: 32px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}

/* Status bar */
QStatusBar {
    background: #0f172a;
    color: #e2e8f0;
    font-size: 12px;
}
QStatusBar QLabel {
    color: #e2e8f0;
    padding: 2px 8px;
}
"""
