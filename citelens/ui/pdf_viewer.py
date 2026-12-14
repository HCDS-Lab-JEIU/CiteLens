"""High-performance PyQt6 + PyMuPDF continuous PDF viewer with interactive semantic highlight overlays."""
from __future__ import annotations

from collections import OrderedDict
import math
import os
import subprocess
import sys

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from citelens.core.pdf_engine import PDFDocumentEngine
from citelens.models import CATEGORY_ORDER, HIGHLIGHT_CATEGORIES, HighlightSpan
from citelens.ui.theme import make_icon, qcolor_with_alpha


class PDFPageWidget(QWidget):
    """Renders a single PDF page lazily with interactive semantic highlight overlays and drag selection."""

    highlight_clicked = pyqtSignal(str)  # highlight_id
    selection_created = pyqtSignal(int, list)  # page_num, [x0, y0, x1, y1] in PDF points

    def __init__(self, viewer: "SmartPDFViewer", page_num: int, width_pt: float, height_pt: float):
        super().__init__()
        self.viewer = viewer
        self.page_num = page_num  # 1-indexed
        self.width_pt = width_pt
        self.height_pt = height_pt
        self.zoom = 1.25
        self.highlights: list[HighlightSpan] = []
        self.search_rects: list[list[float]] = []
        self.temp_rects: list[list[float]] = []
        self._hovered_hl_id: str = ""
        self._drag_start: QPointF | None = None
        self._drag_end: QPointF | None = None
        self.setMouseTracking(True)
        self._update_pixel_size()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = zoom
        self._update_pixel_size()
        self.update()

    def _update_pixel_size(self) -> None:
        w = max(120, int(round(self.width_pt * self.zoom)))
        h = max(160, int(round(self.height_pt * self.zoom)))
        self.setFixedSize(QSize(w, h))

    def _pdf_to_widget_rect(self, r: list[float]) -> QRectF:
        return QRectF(
            r[0] * self.zoom,
            r[1] * self.zoom,
            max(2.0, (r[2] - r[0]) * self.zoom),
            max(2.0, (r[3] - r[1]) * self.zoom),
        )

    def _visible_highlights(self) -> list[HighlightSpan]:
        enabled = self.viewer.visible_categories
        return [h for h in self.highlights if h.category in enabled]

    def _hit_test_highlight(self, pos: QPointF) -> HighlightSpan | None:
        # Prefer smaller / more specific or active highlights on overlap
        for hl in reversed(self._visible_highlights()):
            for r in hl.rects:
                wr = self._pdf_to_widget_rect(r).adjusted(-2, -2, 2, 2)
                if wr.contains(pos):
                    return hl
        return None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Page card background & subtle shadow border
        page_rect = QRectF(0, 0, self.width(), self.height())
        painter.fillRect(page_rect, QColor("#1e293b" if self.viewer.dark_mode else "#ffffff"))

        pm = self.viewer.get_rendered_pixmap(self.page_num)
        if pm is not None:
            painter.drawPixmap(self.rect(), pm)
        else:
            painter.setPen(QColor("#94a3b8"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"Page {self.page_num} 렌더링 중...")

        # 1. Search match overlays
        for sr in self.search_rects:
            wr = self._pdf_to_widget_rect(sr)
            painter.fillRect(wr, QColor(250, 204, 21, 130))
            painter.setPen(QPen(QColor("#ca8a04"), 1.2))
            painter.drawRect(wr)

        # 2. Semantic highlights (AI Must-Read + User)
        active_id = self.viewer.active_highlight_id
        pulse_phase = self.viewer.pulse_strength

        for hl in self._visible_highlights():
            cat_meta = HIGHLIGHT_CATEGORIES.get(hl.category, HIGHLIGHT_CATEGORIES["core"])
            base_hex = cat_meta[3]
            dark_hex = cat_meta[1]
            is_active = hl.id == active_id
            is_hover = hl.id == self._hovered_hl_id

            alpha = 115 if is_active else (96 if is_hover else 68)
            fill_col = qcolor_with_alpha(base_hex, alpha)

            union_rect: QRectF | None = None
            widget_rects: list[QRectF] = []
            for r in hl.rects:
                wr = self._pdf_to_widget_rect(r)
                widget_rects.append(wr)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill_col)
                painter.drawRoundedRect(wr, 2.5, 2.5)
                union_rect = wr if union_rect is None else union_rect.united(wr)

            if union_rect is not None:
                # Subtle left accent pill at the start of the highlighted sentence (never crosses mid-paragraph!)
                first_r = widget_rects[0]
                bar_x = max(1.0, first_r.left() - 4.0)
                bar_rect = QRectF(bar_x, first_r.top(), 2.8, first_r.height())
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(dark_hex))
                painter.drawRoundedRect(bar_rect, 1.4, 1.4)

                if is_active:
                    pad = 1.5 + 2.5 * pulse_phase
                    pen = QPen(QColor(dark_hex), 2.0)
                    painter.setPen(pen)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    for wr in widget_rects:
                        painter.drawRoundedRect(wr.adjusted(-pad, -pad * 0.6, pad, pad * 0.6), 3.5, 3.5)

                    # Crisp floating badge above first line of active highlight
                    badge_txt = f"★ {cat_meta[0]}"
                    badge_font = QFont("Segoe UI", 8)
                    badge_font.setBold(True)
                    painter.setFont(badge_font)
                    fm = painter.fontMetrics()
                    bw = fm.horizontalAdvance(badge_txt) + 12
                    bh = fm.height() + 4
                    bx = max(4.0, min(self.width() - bw - 4.0, first_r.left()))
                    by = max(2.0, first_r.top() - bh - 5.0)
                    badge_rect = QRectF(bx, by, bw, bh)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(dark_hex))
                    painter.drawRoundedRect(badge_rect, 4.0, 4.0)
                    painter.setPen(QColor("#ffffff"))
                    painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_txt)
                elif is_hover:
                    painter.setPen(QPen(QColor(dark_hex), 1.2))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    for wr in widget_rects:
                        painter.drawRoundedRect(wr.adjusted(-1.0, -1.0, 1.0, 1.0), 3.0, 3.0)

        # 3. Temporary Q&A citation flash highlights
        if self.temp_rects:
            for tr in self.temp_rects:
                wr = self._pdf_to_widget_rect(tr)
                painter.fillRect(wr, QColor(59, 130, 246, 95))
                painter.setPen(QPen(QColor("#1d4ed8"), 2.0))
                painter.drawRoundedRect(wr.adjusted(-2, -2, 2, 2), 4.0, 4.0)

        # 4. Live user drag selection marquee
        if self._drag_start is not None and self._drag_end is not None:
            sel = QRectF(self._drag_start, self._drag_end).normalized()
            painter.fillRect(sel, QColor(251, 146, 60, 75))
            painter.setPen(QPen(QColor("#ea580c"), 1.5, Qt.PenStyle.DashLine))
            painter.drawRect(sel)

        # Thin page border
        painter.setPen(QPen(QColor("#cbd5e1"), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(0, 0, self.width() - 1, self.height() - 1)
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._drag_start is not None:
            self._drag_end = pos
            self.update()
            return

        if self.viewer.drag_highlight_mode:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return

        hit = self._hit_test_highlight(pos)
        new_id = hit.id if hit else ""
        if new_id != self._hovered_hl_id:
            self._hovered_hl_id = new_id
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
            self.update()
        if hit:
            cat_name = HIGHLIGHT_CATEGORIES.get(hit.category, ("하이라이트",))[0]
            tip = f"<b>[{cat_name}] {hit.summary_title}</b>"
            if hit.derivation_note:
                note = hit.derivation_note[:160] + ("..." if len(hit.derivation_note) > 160 else "")
                tip += f"<br><span style='color:#475569'>{note}</span>"
            tip += "<br><i>클릭하여 요약 근거 상세 보기</i>"
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self.viewer.drag_highlight_mode:
            self._drag_start = pos
            self._drag_end = pos
            self.update()
            return

        hit = self._hit_test_highlight(pos)
        if hit:
            self.highlight_clicked.emit(hit.id)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start is not None:
            end_pos = event.position()
            rect = QRectF(self._drag_start, end_pos).normalized()
            self._drag_start = None
            self._drag_end = None
            self.update()
            if rect.width() >= 10 and rect.height() >= 6:
                pdf_rect = [
                    rect.left() / self.zoom,
                    rect.top() / self.zoom,
                    rect.right() / self.zoom,
                    rect.bottom() / self.zoom,
                ]
                self.selection_created.emit(self.page_num, pdf_rect)


class SmartPDFViewer(QWidget):
    """Continuous multi-page PDF reader with semantic highlight overlays, search, outline, and sync."""

    highlight_clicked = pyqtSignal(str)  # highlight_id
    manual_highlight_requested = pyqtSignal(int, str, list)  # page, quote, rects
    page_changed = pyqtSignal(int, int)  # current_page, total_pages
    export_pdf_requested = pyqtSignal()
    back_to_library_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.engine: PDFDocumentEngine | None = None
        self.page_widgets: list[PDFPageWidget] = []
        self._pixmap_cache: OrderedDict[tuple[int, int, bool], QPixmap] = OrderedDict()
        self._cache_limit = 16
        self.zoom: float = 1.25
        self.dark_mode: bool = False
        self.drag_highlight_mode: bool = False
        self.visible_categories: set[str] = set(CATEGORY_ORDER)
        self.active_highlight_id: str = ""
        self.pulse_strength: float = 0.0
        self._pulse_ticks: int = 0
        self._all_highlights: list[HighlightSpan] = []
        self._search_hits: list[dict] = []
        self._search_idx: int = -1

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(45)
        self._pulse_timer.timeout.connect(self._tick_pulse)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Top Toolbar Row 1: Navigation, Zoom, Mode, Tools ----
        tb1 = QFrame()
        tb1.setObjectName("pdfToolbar")
        h1 = QHBoxLayout(tb1)
        h1.setContentsMargins(8, 6, 8, 6)
        h1.setSpacing(5)

        btn_back = QPushButton(make_icon("back", "#334155"), " 라이브러리")
        btn_back.setObjectName("ghostBtn")
        btn_back.clicked.connect(self.back_to_library_requested.emit)
        h1.addWidget(btn_back)

        self.btn_outline = QPushButton(make_icon("outline", "#334155"), "")
        self.btn_outline.setObjectName("ghostBtn")
        self.btn_outline.setCheckable(True)
        self.btn_outline.setToolTip("목차 (Outline) 열기/닫기")
        self.btn_outline.toggled.connect(self._toggle_outline)
        h1.addWidget(self.btn_outline)

        self.page_spin = QSpinBox()
        self.page_spin.setMinimum(1)
        self.page_spin.setMaximum(1)
        self.page_spin.setFixedWidth(64)
        self.page_spin.valueChanged.connect(self._on_spin_page)
        self.page_total_lbl = QLabel("/ 0")
        self.page_total_lbl.setObjectName("mutedLabel")
        btn_prev = QPushButton(make_icon("back", "#334155"), "")
        btn_prev.setObjectName("ghostBtn")
        btn_prev.setFixedWidth(28)
        btn_prev.clicked.connect(lambda: self.go_to_page(self.page_spin.value() - 1))
        btn_next = QPushButton(make_icon("next", "#334155"), "")
        btn_next.setObjectName("ghostBtn")
        btn_next.setFixedWidth(28)
        btn_next.clicked.connect(lambda: self.go_to_page(self.page_spin.value() + 1))

        h1.addWidget(btn_prev)
        h1.addWidget(self.page_spin)
        h1.addWidget(self.page_total_lbl)
        h1.addWidget(btn_next)

        h1.addSpacing(6)
        btn_zout = QPushButton(make_icon("zoom_out", "#334155"), "")
        btn_zout.setObjectName("ghostBtn")
        btn_zout.setFixedWidth(30)
        btn_zout.clicked.connect(lambda: self.set_zoom(self.zoom - 0.15))
        self.zoom_lbl = QLabel("125%")
        self.zoom_lbl.setFixedWidth(44)
        self.zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn_zin = QPushButton(make_icon("zoom_in", "#334155"), "")
        btn_zin.setObjectName("ghostBtn")
        btn_zin.setFixedWidth(30)
        btn_zin.clicked.connect(lambda: self.set_zoom(self.zoom + 0.15))
        btn_fit_w = QPushButton("폭 맞춤")
        btn_fit_w.setObjectName("ghostBtn")
        btn_fit_w.clicked.connect(self.fit_width)

        h1.addWidget(btn_zout)
        h1.addWidget(self.zoom_lbl)
        h1.addWidget(btn_zin)
        h1.addWidget(btn_fit_w)

        h1.addStretch(1)

        self.btn_hl_mode = QPushButton(make_icon("highlight", "#c2410c"), " 드래그 하이라이트")
        self.btn_hl_mode.setObjectName("ghostBtn")
        self.btn_hl_mode.setCheckable(True)
        self.btn_hl_mode.setToolTip("켜면 PDF 위 텍스트를 드래그해 직접 하이라이트와 메모를 추가할 수 있습니다.")
        self.btn_hl_mode.toggled.connect(self._toggle_drag_mode)
        h1.addWidget(self.btn_hl_mode)

        self.btn_dark = QPushButton(make_icon("moon", "#334155"), "")
        self.btn_dark.setObjectName("ghostBtn")
        self.btn_dark.setCheckable(True)
        self.btn_dark.setToolTip("다크 페이퍼 모드")
        self.btn_dark.toggled.connect(self._toggle_dark_mode)
        h1.addWidget(self.btn_dark)

        self.btn_find = QPushButton(make_icon("search", "#334155"), "")
        self.btn_find.setObjectName("ghostBtn")
        self.btn_find.setToolTip("PDF 내 검색 (Ctrl+F)")
        self.btn_find.clicked.connect(self.toggle_find_bar)
        h1.addWidget(self.btn_find)

        btn_ext = QPushButton(make_icon("pdf", "#334155"), " 외부 앱")
        btn_ext.setObjectName("ghostBtn")
        btn_ext.setToolTip("기본 PDF 프로그램으로 열기")
        btn_ext.clicked.connect(self._open_external_pdf)
        h1.addWidget(btn_ext)

        root.addWidget(tb1)

        # ---- Top Toolbar Row 2: Highlight Category Filter Chips ----
        tb2 = QFrame()
        tb2.setStyleSheet("QFrame { background:#f8fafc; border-bottom:1px solid #e2e8f0; }")
        h2 = QHBoxLayout(tb2)
        h2.setContentsMargins(10, 4, 10, 4)
        h2.setSpacing(6)
        lbl_f = QLabel("하이라이트 표시:")
        lbl_f.setObjectName("mutedLabel")
        h2.addWidget(lbl_f)

        self._cat_buttons: dict[str, QPushButton] = {}
        for cat in CATEGORY_ORDER:
            label, dark_c, soft_bg, _ = HIGHLIGHT_CATEGORIES[cat]
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                f"QPushButton {{ border-radius:11px; padding:2px 9px; font-size:11px; font-weight:600; "
                f"border:1px solid {dark_c}; background:{soft_bg}; color:{dark_c}; }}"
                f"QPushButton:!checked {{ background:#ffffff; color:#94a3b8; border-color:#cbd5e1; }}"
            )
            b.toggled.connect(lambda checked, c=cat: self._toggle_category(c, checked))
            self._cat_buttons[cat] = b
            h2.addWidget(b)
        h2.addStretch(1)
        root.addWidget(tb2)

        # ---- Collapsible Find Bar ----
        self.find_bar = QFrame()
        self.find_bar.setStyleSheet("QFrame { background:#eff6ff; border-bottom:1px solid #bfdbfe; }")
        fl = QHBoxLayout(self.find_bar)
        fl.setContentsMargins(10, 5, 10, 5)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("PDF 본문 단어/구절 검색 후 Enter...")
        self.find_edit.returnPressed.connect(self._run_search)
        self.find_status = QLabel("")
        self.find_status.setObjectName("mutedLabel")
        btn_fprev = QPushButton("이전")
        btn_fprev.clicked.connect(lambda: self._step_search(-1))
        btn_fnext = QPushButton("다음")
        btn_fnext.clicked.connect(lambda: self._step_search(1))
        btn_fclose = QPushButton(make_icon("close", "#475569"), "")
        btn_fclose.setObjectName("ghostBtn")
        btn_fclose.clicked.connect(self._close_find_bar)
        fl.addWidget(self.find_edit, 1)
        fl.addWidget(self.find_status)
        fl.addWidget(btn_fprev)
        fl.addWidget(btn_fnext)
        fl.addWidget(btn_fclose)
        self.find_bar.hide()
        root.addWidget(self.find_bar)

        # ---- Body: Optional Outline Drawer + Continuous PDF Scroll Canvas ----
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(self.body_splitter, 1)

        self.outline_list = QListWidget()
        self.outline_list.setMaximumWidth(260)
        self.outline_list.setStyleSheet(
            "QListWidget { background:#f8fafc; border:none; border-right:1px solid #e2e8f0; padding:6px; font-size:12px; }"
            "QListWidget::item { padding:5px 6px; border-radius:5px; }"
            "QListWidget::item:selected { background:#dbeafe; color:#1d4ed8; font-weight:600; }"
        )
        self.outline_list.itemClicked.connect(self._on_outline_clicked)
        self.outline_list.hide()
        self.body_splitter.addWidget(self.outline_list)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.scroll.setStyleSheet("QScrollArea { background:#e2e8f0; border:none; }")
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.scroll.viewport().installEventFilter(self)

        self.pages_container = QWidget()
        self.pages_container.setStyleSheet("background:#e2e8f0;")
        self.pages_layout = QVBoxLayout(self.pages_container)
        self.pages_layout.setContentsMargins(20, 18, 20, 28)
        self.pages_layout.setSpacing(14)
        self.pages_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self.empty_label = QLabel("라이브러리에서 PDF가 있는 논문을 더블클릭해 열어보세요.")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet("color:#475569; font-size:14px; padding:60px;")
        self.pages_layout.addWidget(self.empty_label)

        self.scroll.setWidget(self.pages_container)
        self.body_splitter.addWidget(self.scroll)
        self.body_splitter.setStretchFactor(1, 1)

    # ---- Document Loading ----
    def load_pdf(self, pdf_path: str, highlights: list[HighlightSpan] | None = None, start_page: int = 1) -> None:
        self.close_document()
        self.engine = PDFDocumentEngine(pdf_path)
        self._all_highlights = list(highlights or [])
        self._pixmap_cache.clear()

        # Clear existing widgets
        self._clear_page_widgets()
        self.empty_label.hide()

        # Populate outline/TOC
        self.outline_list.clear()
        toc = self.engine.get_toc()
        if toc:
            for lvl, title, pg in toc:
                indent = "  " * max(0, lvl - 1)
                it = QListWidgetItem(f"{indent}{title}  (p.{pg})")
                it.setData(Qt.ItemDataRole.UserRole, pg)
                self.outline_list.addItem(it)
        else:
            # Populate detected section headings if PDF lacks embedded TOC
            for u in self.engine.extract_passages():
                if u.is_heading:
                    it = QListWidgetItem(f"{u.text}  (p.{u.page})")
                    it.setData(Qt.ItemDataRole.UserRole, u.page)
                    self.outline_list.addItem(it)

        # Build lightweight page widgets
        for pno in range(1, self.engine.page_count + 1):
            w_pt, h_pt = self.engine.page_size(pno)
            pw = PDFPageWidget(self, pno, w_pt, h_pt)
            pw.zoom = self.zoom
            pw._update_pixel_size()
            pw.highlight_clicked.connect(self._on_page_highlight_clicked)
            pw.selection_created.connect(self._on_page_selection_created)
            self.page_widgets.append(pw)
            self.pages_layout.addWidget(pw)

        self._distribute_highlights()

        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(max(1, self.engine.page_count))
        self.page_spin.setValue(max(1, min(self.engine.page_count, start_page)))
        self.page_spin.blockSignals(False)
        self.page_total_lbl.setText(f"/ {self.engine.page_count}")

        QTimer.singleShot(30, lambda: self.go_to_page(start_page))
        self.page_changed.emit(start_page, self.engine.page_count)

    def close_document(self) -> None:
        self._pulse_timer.stop()
        self._pixmap_cache.clear()
        self._search_hits = []
        self._search_idx = -1
        self.active_highlight_id = ""
        if self.engine is not None:
            self.engine.close()
            self.engine = None
        self._clear_page_widgets()
        self.empty_label.show()
        self.page_total_lbl.setText("/ 0")

    def _clear_page_widgets(self) -> None:
        for pw in self.page_widgets:
            self.pages_layout.removeWidget(pw)
            pw.deleteLater()
        self.page_widgets.clear()

    def set_highlights(self, highlights: list[HighlightSpan]) -> None:
        self._all_highlights = list(highlights)
        self._distribute_highlights()
        for pw in self.page_widgets:
            pw.update()

    def _distribute_highlights(self) -> None:
        by_page: dict[int, list[HighlightSpan]] = {}
        for h in self._all_highlights:
            by_page.setdefault(h.page, []).append(h)
        for pw in self.page_widgets:
            pw.highlights = by_page.get(pw.page_num, [])

    # ---- HiDPI LRU Rendering ----
    def get_rendered_pixmap(self, page_num: int) -> QPixmap | None:
        if self.engine is None or page_num < 1 or page_num > self.engine.page_count:
            return None
        dpr = max(1.0, float(self.devicePixelRatioF()))
        scale = self.zoom * dpr
        scale_key = int(round(scale * 100))
        cache_key = (page_num, scale_key, self.dark_mode)
        if cache_key in self._pixmap_cache:
            self._pixmap_cache.move_to_end(cache_key)
            return self._pixmap_cache[cache_key]

        raw, w, h, stride = self.engine.render_page_rgb(page_num, scale=scale, dark_mode=self.dark_mode)
        img = QImage(raw, w, h, stride, QImage.Format.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(dpr)
        self._pixmap_cache[cache_key] = pm
        while len(self._pixmap_cache) > self._cache_limit:
            self._pixmap_cache.popitem(last=False)
        return pm

    # ---- Navigation, Focus, & Pulse ----
    def go_to_page(self, page_num: int, y_pt: float | None = None) -> None:
        if not self.page_widgets:
            return
        pg = max(1, min(len(self.page_widgets), page_num))
        pw = self.page_widgets[pg - 1]
        y_offset = pw.y()
        if y_pt is not None:
            y_offset += max(0, int(y_pt * self.zoom) - 110)
        self.scroll.verticalScrollBar().setValue(y_offset)
        self.page_spin.blockSignals(True)
        self.page_spin.setValue(pg)
        self.page_spin.blockSignals(False)
        self.page_changed.emit(pg, len(self.page_widgets))

    def focus_highlight(self, highlight_id: str) -> None:
        """Scroll smoothly to a specific highlight and pulse its focus ring."""
        target = next((h for h in self._all_highlights if h.id == highlight_id), None)
        if not target:
            return
        # Ensure category is visible if user explicitly jumped to it
        if target.category not in self.visible_categories:
            self.visible_categories.add(target.category)
            btn = self._cat_buttons.get(target.category)
            if btn:
                btn.blockSignals(True)
                btn.setChecked(True)
                btn.blockSignals(False)

        self.active_highlight_id = target.id
        y_pt = min((r[1] for r in target.rects), default=0.0) if target.rects else 0.0
        self.go_to_page(target.page, y_pt=y_pt)
        self._start_pulse()
        for pw in self.page_widgets:
            pw.update()

    def flash_temp_citation(self, page_num: int, rects: list[list[float]]) -> None:
        """Temporarily highlight and jump to a Q&A citation passage on the PDF."""
        for pw in self.page_widgets:
            pw.temp_rects = rects if pw.page_num == page_num else []
            pw.update()
        y_pt = min((r[1] for r in rects), default=0.0) if rects else 0.0
        self.go_to_page(page_num, y_pt=y_pt)

    def _start_pulse(self) -> None:
        self._pulse_ticks = 22
        self.pulse_strength = 1.0
        self._pulse_timer.start()

    def _tick_pulse(self) -> None:
        self._pulse_ticks -= 1
        if self._pulse_ticks <= 0:
            self.pulse_strength = 0.0
            self._pulse_timer.stop()
        else:
            self.pulse_strength = abs(math.sin(self._pulse_ticks * 0.42)) * (self._pulse_ticks / 22.0)
        for pw in self.page_widgets:
            if any(h.id == self.active_highlight_id for h in pw.highlights):
                pw.update()

    def _on_page_highlight_clicked(self, highlight_id: str) -> None:
        self.active_highlight_id = highlight_id
        self._start_pulse()
        for pw in self.page_widgets:
            pw.update()
        self.highlight_clicked.emit(highlight_id)

    def _on_page_selection_created(self, page_num: int, pdf_rect: list[float]) -> None:
        if self.engine is None:
            return
        text, rects = self.engine.extract_text_in_rect(page_num, pdf_rect)
        if not text:
            text = f"(p.{page_num} 영역 선택)"
        self.manual_highlight_requested.emit(page_num, text, rects)

    # ---- Zoom & Scroll ----
    def set_zoom(self, new_zoom: float) -> None:
        z = max(0.55, min(3.0, round(new_zoom, 2)))
        if abs(z - self.zoom) < 0.01:
            return
        cur_page = self.page_spin.value()
        self.zoom = z
        self._pixmap_cache.clear()
        self.zoom_lbl.setText(f"{int(round(self.zoom * 100))}%")
        for pw in self.page_widgets:
            pw.set_zoom(self.zoom)
        QTimer.singleShot(10, lambda: self.go_to_page(cur_page))

    def fit_width(self) -> None:
        if not self.page_widgets:
            return
        avail = max(320, self.scroll.viewport().width() - 56)
        first_w = self.page_widgets[0].width_pt
        if first_w > 0:
            self.set_zoom(avail / first_w)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.scroll.viewport() and event.type() == QEvent.Type.Wheel:
            we: QWheelEvent = event
            if we.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = we.angleDelta().y()
                self.set_zoom(self.zoom + (0.12 if delta > 0 else -0.12))
                return True
        return super().eventFilter(obj, event)

    def _on_spin_page(self, val: int) -> None:
        self.go_to_page(val)

    def _on_scrolled(self, val: int) -> None:
        if not self.page_widgets:
            return
        mid = val + self.scroll.viewport().height() // 3
        current = 1
        for pw in self.page_widgets:
            if pw.y() <= mid:
                current = pw.page_num
            else:
                break
        if current != self.page_spin.value():
            self.page_spin.blockSignals(True)
            self.page_spin.setValue(current)
            self.page_spin.blockSignals(False)
            self.page_changed.emit(current, len(self.page_widgets))

    # ---- Toolbar Toggles & Search ----
    def _toggle_category(self, cat: str, checked: bool) -> None:
        if checked:
            self.visible_categories.add(cat)
        else:
            self.visible_categories.discard(cat)
        for pw in self.page_widgets:
            pw.update()

    def _toggle_drag_mode(self, checked: bool) -> None:
        self.drag_highlight_mode = checked
        for pw in self.page_widgets:
            pw.setCursor(Qt.CursorShape.CrossCursor if checked else Qt.CursorShape.ArrowCursor)

    def _toggle_dark_mode(self, checked: bool) -> None:
        self.dark_mode = checked
        self._pixmap_cache.clear()
        bg = "#0f172a" if checked else "#e2e8f0"
        self.scroll.setStyleSheet(f"QScrollArea {{ background:{bg}; border:none; }}")
        self.pages_container.setStyleSheet(f"background:{bg};")
        for pw in self.page_widgets:
            pw.update()

    def _toggle_outline(self, checked: bool) -> None:
        self.outline_list.setVisible(checked)

    def _on_outline_clicked(self, item: QListWidgetItem) -> None:
        pg = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(pg, int):
            self.go_to_page(pg)

    def toggle_find_bar(self) -> None:
        if self.find_bar.isVisible():
            self.find_edit.setFocus()
            self.find_edit.selectAll()
        else:
            self.find_bar.show()
            self.find_edit.setFocus()

    def _close_find_bar(self) -> None:
        self.find_bar.hide()
        self._search_hits = []
        self._search_idx = -1
        for pw in self.page_widgets:
            pw.search_rects = []
            pw.update()

    def _run_search(self) -> None:
        if self.engine is None:
            return
        q = self.find_edit.text().strip()
        self._search_hits = self.engine.search_text(q)
        by_page: dict[int, list[list[float]]] = {}
        for h in self._search_hits:
            by_page.setdefault(h["page"], []).extend(h["rects"])
        for pw in self.page_widgets:
            pw.search_rects = by_page.get(pw.page_num, [])
            pw.update()

        if not self._search_hits:
            self.find_status.setText("결과 없음")
            self._search_idx = -1
            return
        self._search_idx = 0
        self._jump_to_search_hit()

    def _step_search(self, delta: int) -> None:
        if not self._search_hits:
            self._run_search()
            return
        self._search_idx = (self._search_idx + delta) % len(self._search_hits)
        self._jump_to_search_hit()

    def _jump_to_search_hit(self) -> None:
        hit = self._search_hits[self._search_idx]
        self.find_status.setText(f"{self._search_idx + 1} / {len(self._search_hits)} (p.{hit['page']})")
        y_pt = hit["rects"][0][1] if hit["rects"] else 0.0
        self.go_to_page(hit["page"], y_pt=y_pt)

    def _open_external_pdf(self) -> None:
        if self.engine is None:
            return
        p = str(self.engine.pdf_path)
        if sys.platform.startswith("win"):
            os.startfile(p)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
