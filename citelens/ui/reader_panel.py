"""Grounded Smart Reader side panel: Summary + Manuscript Links + Highlight Map + Q&A."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from citelens.models import (
    CATEGORY_ORDER,
    ChatMessage,
    HIGHLIGHT_CATEGORIES,
    HighlightSpan,
    ManuscriptConnection,
    PaperAnalysis,
    ProjectInfo,
    ReferenceEntry,
    SummaryPoint,
)
from citelens.ui.theme import make_icon

_MATCH_METHOD_LABELS = {
    "exact": "정확 매칭",
    "range": "다문장 문단",
    "fuzzy": "유사 매칭",
    "cross_page": "쪽 자동보정",
    "paragraph_fallback": "문단 근접",
}


class _VerticalScrollArea(QScrollArea):
    """ScrollArea that clamps content width strictly to viewport so wrapped cards never clip horizontally or squish vertically."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def sync_content_width(self) -> None:
        w = self.widget()
        if w is not None:
            vw = self.viewport().width()
            if vw > 40:
                w.setFixedWidth(max(120, vw - 2))
                w.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.sync_content_width()


def _make_wrap_label(text: str = "", style: str = "", selectable: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    if style:
        lbl.setStyleSheet(style)
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


class SummaryPointCard(QFrame):
    """Interactive summary card showing Korean synthesis + manuscript link + multi-sentence evidence derivations."""

    evidence_clicked = pyqtSignal(str)  # highlight_id

    def __init__(self, point: SummaryPoint, parent=None):
        super().__init__(parent)
        self.point = point
        self._active = False
        cat_label, dark_c, soft_bg, accent_c = HIGHLIGHT_CATEGORIES.get(
            point.category, HIGHLIGHT_CATEGORIES["core"]
        )
        self._dark_c = dark_c
        self._soft_bg = soft_bg
        self._apply_card_style(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)

        # Header row: Category badge + Title + Importance
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        badge = QLabel(cat_label)
        badge.setStyleSheet(
            f"background:{soft_bg}; color:{dark_c}; border:1px solid {accent_c}; "
            f"border-radius:9px; padding:2px 8px; font-size:11px; font-weight:700;"
        )
        hdr.addWidget(badge)
        hdr.addStretch(1)
        stars = "★" * point.importance + "☆" * max(0, 3 - point.importance)
        imp_lbl = QLabel(stars)
        imp_lbl.setStyleSheet("color:#eab308; font-size:12px;")
        imp_lbl.setToolTip("필독 중요도")
        hdr.addWidget(imp_lbl)
        layout.addLayout(hdr)

        title_lbl = _make_wrap_label(point.title, "font-size:14px; font-weight:700; color:#0f172a;")
        layout.addWidget(title_lbl)

        if point.manuscript_link_note:
            ml_lbl = _make_wrap_label(
                f"🔗 내 논문 연결: {point.manuscript_link_note}",
                "background:#f5f3ff; color:#5b21b6; border:1px solid #ddd6fe; "
                "border-radius:6px; padding:4px 8px; font-size:11.5px; font-weight:600;",
            )
            layout.addWidget(ml_lbl)

        body_lbl = _make_wrap_label(point.summary, "font-size:12.5px; color:#334155;", selectable=True)
        layout.addWidget(body_lbl)

        if point.must_read_reason:
            why_box = _make_wrap_label(
                f"💡 필독 이유: {point.must_read_reason}",
                f"background:{soft_bg}; color:{dark_c}; border-radius:6px; padding:6px 8px; font-size:12px;",
            )
            layout.addWidget(why_box)

        # Grounded evidence blocks explaining "어떤 부분에서 어떻게 요약했는지"
        for idx, ev in enumerate(point.evidences, 1):
            ev_frame = QFrame()
            ev_frame.setStyleSheet(
                f"QFrame {{ background:#f8fafc; border:1px solid #e2e8f0; border-left:3px solid {accent_c}; "
                f"border-radius:6px; }}"
            )
            ef_l = QVBoxLayout(ev_frame)
            ef_l.setContentsMargins(9, 7, 9, 7)
            ef_l.setSpacing(4)

            top_ev = QHBoxLayout()
            range_lbl = f"{ev.passage_id}~{ev.end_passage_id}" if (ev.end_passage_id and ev.end_passage_id != ev.passage_id) else ev.passage_id
            m_tag = _MATCH_METHOD_LABELS.get(ev.match_method, "매핑")
            loc_text = f"근거 #{idx} · p.{ev.page} ({ev.section})"
            if range_lbl:
                loc_text += f" · {m_tag}"
            loc_lbl = QLabel(loc_text)
            loc_lbl.setWordWrap(True)
            loc_lbl.setStyleSheet(f"font-size:11.5px; font-weight:700; color:{dark_c};")
            top_ev.addWidget(loc_lbl, 1)

            if ev.highlight_id:
                btn_jump = QPushButton(f"p.{ev.page} 하이라이트 보기 →")
                btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_jump.setStyleSheet(
                    f"QPushButton {{ background:#ffffff; color:{dark_c}; border:1px solid {accent_c}; "
                    f"border-radius:11px; padding:2px 9px; font-size:11px; font-weight:600; }}"
                    f"QPushButton:hover {{ background:{soft_bg}; }}"
                )
                btn_jump.clicked.connect(lambda _c=False, hid=ev.highlight_id: self.evidence_clicked.emit(hid))
                top_ev.addWidget(btn_jump)
            ef_l.addLayout(top_ev)

            if ev.quote:
                q_short = ev.quote if len(ev.quote) <= 320 else ev.quote[:317] + "..."
                quote_lbl = _make_wrap_label(f'“{q_short}”', "color:#475569; font-style:italic; font-size:11.5px;")
                ef_l.addWidget(quote_lbl)

            if ev.derivation_note:
                deriv_lbl = _make_wrap_label(
                    f"🔎 요약 도출 설명: {ev.derivation_note}",
                    "color:#0f172a; font-size:12px; font-weight:500;",
                )
                ef_l.addWidget(deriv_lbl)

            layout.addWidget(ev_frame)

    def set_active(self, active: bool) -> None:
        self._active = active
        self._apply_card_style(active)

    def _apply_card_style(self, active: bool) -> None:
        if active:
            self.setStyleSheet(
                f"SummaryPointCard {{ background:#ffffff; border:2px solid {self._dark_c}; border-radius:10px; }}"
            )
        else:
            self.setStyleSheet(
                "SummaryPointCard { background:#ffffff; border:1px solid #e2e8f0; border-radius:10px; }"
            )


class SmartReaderPanel(QWidget):
    """Right-hand panel inside Smart Reader: Summary + Manuscript Links + Highlight Map + Q&A."""

    analyze_requested = pyqtSignal(str)  # "configured" | "local"
    jump_highlight_requested = pyqtSignal(str)  # highlight_id
    jump_temp_citation_requested = pyqtSignal(int, list)  # page, rects
    delete_highlight_requested = pyqtSignal(str)  # highlight_id
    ask_question_requested = pyqtSignal(str)  # question
    export_markdown_requested = pyqtSignal()
    export_annotated_pdf_requested = pyqtSignal()

    TAB_SUMMARY = 0
    TAB_MANUSCRIPT = 1
    TAB_MAP = 2
    TAB_QA = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("whitePane")
        self.setMinimumWidth(400)
        self.project: ProjectInfo | None = None
        self.ref: ReferenceEntry | None = None
        self.analysis: PaperAnalysis | None = None
        self.highlights: list[HighlightSpan] = []
        self._hl_map: dict[str, HighlightSpan] = {}
        self._point_cards: dict[str, SummaryPointCard] = {}
        self._active_hl_id: str = ""
        self._map_cat_filter: str = "all"

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # ---- Top Header + Analysis Trigger Buttons ----
        self.paper_title_lbl = QLabel("논문을 열어 분석해 보세요")
        self.paper_title_lbl.setWordWrap(True)
        self.paper_title_lbl.setStyleSheet("font-size:14px; font-weight:700; color:#0f172a;")
        root.addWidget(self.paper_title_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_ai_analyze = QPushButton(make_icon("sparkle", "#ffffff"), " AI 심층 요약")
        self.btn_ai_analyze.setObjectName("accentBtn")
        self.btn_ai_analyze.clicked.connect(lambda: self.analyze_requested.emit("configured"))
        btn_row.addWidget(self.btn_ai_analyze, 1)

        self.btn_local_analyze = QPushButton(make_icon("bolt", "#1e293b"), " 규칙 추출")
        self.btn_local_analyze.setToolTip("LLM을 사용하지 않는 오프라인 규칙기반 추출기로 즉시 다문장 하이라이트를 생성합니다.")
        self.btn_local_analyze.clicked.connect(lambda: self.analyze_requested.emit("local"))
        btn_row.addWidget(self.btn_local_analyze)

        self.btn_export = QPushButton(make_icon("export", "#1e293b"), " 내보내기")
        exp_menu = QMenu(self)
        act_md = QAction("마크다운 읽기 노트 (.md) 저장", self)
        act_md.triggered.connect(self.export_markdown_requested.emit)
        act_pdf = QAction("하이라이트 포함 PDF 저장", self)
        act_pdf.triggered.connect(self.export_annotated_pdf_requested.emit)
        exp_menu.addAction(act_md)
        exp_menu.addAction(act_pdf)
        self.btn_export.setMenu(exp_menu)
        btn_row.addWidget(self.btn_export)
        root.addLayout(btn_row)

        self.status_banner = QLabel("")
        self.status_banner.setWordWrap(True)
        self.status_banner.setStyleSheet(
            "background:#eff6ff; color:#1e40af; border:1px solid #bfdbfe; border-radius:7px; padding:6px 9px; font-size:12px;"
        )
        self.status_banner.hide()
        root.addWidget(self.status_banner)

        # ---- Pinned Active Highlight Evidence Explainer Drawer ----
        self.evidence_drawer = QFrame()
        self.evidence_drawer.setObjectName("evidenceDrawer")
        ed_l = QVBoxLayout(self.evidence_drawer)
        ed_l.setContentsMargins(9, 6, 9, 6)
        ed_l.setSpacing(4)

        ed_top = QHBoxLayout()
        self.ed_badge = QLabel("하이라이트 근거 설명")
        self.ed_badge.setStyleSheet("font-weight:700; font-size:12px; color:#92400e;")
        self.ed_badge.setWordWrap(True)
        ed_top.addWidget(self.ed_badge, 1)
        self.ed_jump_btn = QPushButton("PDF 위치")
        self.ed_jump_btn.setObjectName("ghostBtn")
        self.ed_jump_btn.clicked.connect(lambda: self._active_hl_id and self.jump_highlight_requested.emit(self._active_hl_id))
        self.ed_del_btn = QPushButton(make_icon("trash", "#be123c"), "")
        self.ed_del_btn.setObjectName("ghostBtn")
        self.ed_del_btn.setToolTip("사용자 하이라이트 삭제")
        self.ed_del_btn.clicked.connect(lambda: self._active_hl_id and self.delete_highlight_requested.emit(self._active_hl_id))
        btn_ed_close = QPushButton(make_icon("close", "#78350f"), "")
        btn_ed_close.setObjectName("ghostBtn")
        btn_ed_close.clicked.connect(self.evidence_drawer.hide)
        ed_top.addWidget(self.ed_jump_btn)
        ed_top.addWidget(self.ed_del_btn)
        ed_top.addWidget(btn_ed_close)
        ed_l.addLayout(ed_top)

        self.ed_quote = QLabel()
        self.ed_quote.setWordWrap(True)
        self.ed_quote.setStyleSheet("color:#475569; font-style:italic; font-size:11.5px; background:#ffffff; padding:5px 7px; border-radius:5px;")
        ed_l.addWidget(self.ed_quote)

        self.ed_explanation = QLabel()
        self.ed_explanation.setWordWrap(True)
        self.ed_explanation.setStyleSheet("color:#0f172a; font-size:12px; font-weight:500;")
        ed_l.addWidget(self.ed_explanation)

        self.ed_reason = QLabel()
        self.ed_reason.setWordWrap(True)
        self.ed_reason.setStyleSheet("color:#6d28d9; font-size:11.5px;")
        ed_l.addWidget(self.ed_reason)

        self.evidence_drawer.hide()
        root.addWidget(self.evidence_drawer)

        # ---- 4 Main Tabs ----
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 0: Grounded Summary & Evidence Cards
        self.summary_scroll = _VerticalScrollArea()
        self.summary_scroll.setStyleSheet("QScrollArea { border:none; background:#f8fafc; }")
        self.summary_content = QWidget()
        self.summary_content.setStyleSheet("background:#f8fafc;")
        self.summary_layout = QVBoxLayout(self.summary_content)
        self.summary_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.summary_layout.setContentsMargins(8, 10, 12, 14)
        self.summary_layout.setSpacing(10)
        self.summary_scroll.setWidget(self.summary_content)
        self.tabs.addTab(self.summary_scroll, "요약·근거")

        # Tab 1: Manuscript Links (내 논문 .tex 인용 ↔ 이 PDF 근거)
        self.manuscript_scroll = _VerticalScrollArea()
        self.manuscript_scroll.setStyleSheet("QScrollArea { border:none; background:#f8fafc; }")
        self.manuscript_content = QWidget()
        self.manuscript_content.setStyleSheet("background:#f8fafc;")
        self.manuscript_layout = QVBoxLayout(self.manuscript_content)
        self.manuscript_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.manuscript_layout.setContentsMargins(8, 10, 12, 14)
        self.manuscript_layout.setSpacing(10)
        self.manuscript_scroll.setWidget(self.manuscript_content)
        self.tabs.addTab(self.manuscript_scroll, "내 논문")

        # Tab 2: Highlight Map
        tab_map = QWidget()
        ml = QVBoxLayout(tab_map)
        ml.setContentsMargins(6, 8, 6, 6)
        ml.setSpacing(6)

        mf_row = QHBoxLayout()
        self.map_search = QLineEdit()
        self.map_search.setPlaceholderText("하이라이트 원문/메모 검색...")
        self.map_search.setClearButtonEnabled(True)
        self.map_search.textChanged.connect(self._rebuild_highlight_map)
        mf_row.addWidget(self.map_search, 1)
        ml.addLayout(mf_row)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(4)
        self._map_chips: dict[str, QPushButton] = {}
        all_chip = QPushButton("전체")
        all_chip.setObjectName("chipBtn")
        all_chip.setCheckable(True)
        all_chip.setChecked(True)
        all_chip.clicked.connect(lambda: self._set_map_filter("all"))
        self._map_chips["all"] = all_chip
        chip_row.addWidget(all_chip)
        for cat in CATEGORY_ORDER:
            short = HIGHLIGHT_CATEGORIES[cat][0].split("·")[0].strip()
            cb = QPushButton(short)
            cb.setObjectName("chipBtn")
            cb.setCheckable(True)
            cb.clicked.connect(lambda _c=False, c=cat: self._set_map_filter(c))
            self._map_chips[cat] = cb
            chip_row.addWidget(cb)
        chip_row.addStretch(1)
        ml.addLayout(chip_row)

        self.map_scroll = _VerticalScrollArea()
        self.map_scroll.setStyleSheet("QScrollArea { border:none; background:#f8fafc; }")
        self.map_container = QWidget()
        self.map_container.setStyleSheet("background:#f8fafc;")
        self.map_layout = QVBoxLayout(self.map_container)
        self.map_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.map_layout.setContentsMargins(4, 6, 10, 12)
        self.map_layout.setSpacing(7)
        self.map_scroll.setWidget(self.map_container)
        ml.addWidget(self.map_scroll, 1)
        self.tabs.addTab(tab_map, "하이라이트")

        # Tab 3: Grounded Paper Q&A
        tab_qa = QWidget()
        ql = QVBoxLayout(tab_qa)
        ql.setContentsMargins(6, 8, 6, 6)
        ql.setSpacing(7)

        starters = QHBoxLayout()
        starters.setSpacing(4)
        for q_short, q_full in [
            ("내 논문과 차이점", "현재 내가 작업 중인 논문과 비교했을 때 가장 핵심적인 차이점과 인용 포인트는?"),
            ("핵심 알고리즘", "이 논문의 핵심 방법론과 알고리즘 흐름을 근거 페이지와 함께 설명해줘."),
            ("주요 수치·한계", "가장 중요한 실험 성능 수치와 저자가 언급한 한계점은 무엇인가?"),
        ]:
            sb = QPushButton(q_short)
            sb.setObjectName("chipBtn")
            sb.clicked.connect(lambda _c=False, q=q_full: self._submit_question(q))
            starters.addWidget(sb)
        starters.addStretch(1)
        ql.addLayout(starters)

        self.qa_scroll = _VerticalScrollArea()
        self.qa_scroll.setStyleSheet("QScrollArea { border:1px solid #e2e8f0; border-radius:8px; background:#f8fafc; }")
        self.qa_container = QWidget()
        self.qa_container.setStyleSheet("background:#f8fafc;")
        self.qa_layout = QVBoxLayout(self.qa_container)
        self.qa_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.qa_layout.setContentsMargins(8, 8, 12, 12)
        self.qa_layout.setSpacing(8)
        self.qa_layout.addStretch(1)
        self.qa_scroll.setWidget(self.qa_container)
        ql.addWidget(self.qa_scroll, 1)

        qa_in = QHBoxLayout()
        self.qa_input = QLineEdit()
        self.qa_input.setPlaceholderText("이 논문에 대해 궁금한 점을 질문하세요 (근거 페이지 링크 포함)...")
        self.qa_input.returnPressed.connect(lambda: self._submit_question(self.qa_input.text()))
        self.btn_qa_send = QPushButton(make_icon("chat", "#ffffff"), " 질문")
        self.btn_qa_send.setObjectName("primaryBtn")
        self.btn_qa_send.clicked.connect(lambda: self._submit_question(self.qa_input.text()))
        qa_in.addWidget(self.qa_input, 1)
        qa_in.addWidget(self.btn_qa_send)
        ql.addLayout(qa_in)

        self.tabs.addTab(tab_qa, "Q&A")
        self.tabs.currentChanged.connect(self._sync_scroll_widths)

        self._render_empty_summary()

    def _sync_scroll_widths(self, _idx: int = 0) -> None:
        for sc in (self.summary_scroll, self.manuscript_scroll, self.map_scroll, self.qa_scroll):
            sc.sync_content_width()

    # ---- Public API ----
    def set_ai_button_tooltip(self, tooltip: str) -> None:
        self.btn_ai_analyze.setToolTip(tooltip)

    def set_busy(self, message: str = "") -> None:
        busy = bool(message)
        self.btn_ai_analyze.setEnabled(not busy and self.ref is not None)
        self.btn_local_analyze.setEnabled(not busy and self.ref is not None)
        self.btn_qa_send.setEnabled(not busy and self.ref is not None)
        if busy:
            self.status_banner.setText(message)
            self.status_banner.show()
        else:
            self.status_banner.hide()

    def load_paper_state(
        self,
        ref: ReferenceEntry | None,
        analysis: PaperAnalysis | None,
        highlights: list[HighlightSpan],
        chat_history: list[ChatMessage],
        project: ProjectInfo | None = None,
    ) -> None:
        self.project = project
        self.ref = ref
        self.analysis = analysis
        self.highlights = list(highlights)
        self._hl_map = {h.id: h for h in self.highlights}
        self._active_hl_id = ""
        self.evidence_drawer.hide()

        if ref:
            self.paper_title_lbl.setText(f"{ref.title or ref.cite_key}  ({ref.year or 'n.d.'})")
            self.btn_ai_analyze.setEnabled(True)
            self.btn_local_analyze.setEnabled(True)
            self.btn_export.setEnabled(True)
            self.btn_qa_send.setEnabled(True)
            cite_cnt = len(analysis.manuscript_connections) if (analysis and analysis.manuscript_connections) else ref.cited_count
            self.tabs.setTabText(self.TAB_MANUSCRIPT, f"내 논문({cite_cnt})" if cite_cnt else "내 논문")
            self.tabs.setTabText(self.TAB_MAP, f"하이라이트({len(highlights)})" if highlights else "하이라이트")
        else:
            self.paper_title_lbl.setText("논문을 열어 분석해 보세요")
            self.btn_ai_analyze.setEnabled(False)
            self.btn_local_analyze.setEnabled(False)
            self.btn_export.setEnabled(False)
            self.btn_qa_send.setEnabled(False)

        self._rebuild_summary_view()
        self._rebuild_manuscript_links_view()
        self._rebuild_highlight_map()
        self._rebuild_chat_view(chat_history)

    def inspect_highlight(self, highlight_id: str, scroll_to_card: bool = True) -> None:
        """Show the pinned evidence derivation explainer and highlight the linked SummaryPointCard."""
        hl = self._hl_map.get(highlight_id)
        if not hl:
            return
        self._active_hl_id = highlight_id
        cat_label, dark_c, soft_bg, accent_c = HIGHLIGHT_CATEGORIES.get(
            hl.category, HIGHLIGHT_CATEGORIES["core"]
        )
        self.evidence_drawer.setStyleSheet(
            f"QFrame#evidenceDrawer {{ background:{soft_bg}; border:1.5px solid {accent_c}; border-radius:10px; }}"
        )
        self.ed_badge.setStyleSheet(f"font-weight:700; font-size:12px; color:{dark_c};")
        self.ed_badge.setText(f"[{cat_label}] p.{hl.page} · {hl.section or 'PDF'} — {hl.summary_title}")
        q_txt = hl.quote if len(hl.quote) <= 165 else hl.quote[:162] + "..."
        self.ed_quote.setText(f'원문 하이라이트: “{q_txt}”')
        if hl.derivation_note:
            self.ed_explanation.setText(f"🔎 어떤 부분에서 어떻게 요약했는가:\n{hl.derivation_note}")
        else:
            self.ed_explanation.setText("사용자가 직접 지정한 하이라이트입니다.")
        if hl.must_read_reason:
            self.ed_reason.setText(f"💡 필독/활용 포인트: {hl.must_read_reason}")
            self.ed_reason.show()
        else:
            self.ed_reason.hide()
        self.ed_del_btn.setVisible(hl.source == "user")
        self.evidence_drawer.show()

        for sp_id, card in self._point_cards.items():
            is_match = bool(hl.summary_point_id and sp_id == hl.summary_point_id)
            card.set_active(is_match)
            if is_match and scroll_to_card:
                self.tabs.setCurrentIndex(self.TAB_SUMMARY)
                self.summary_scroll.ensureWidgetVisible(card, 20, 40)

    # ---- Summary Rendering ----
    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_empty_summary(self) -> None:
        self._clear_layout(self.summary_layout)
        self._point_cards.clear()
        box = QFrame()
        box.setObjectName("card")
        box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        bl = QVBoxLayout(box)
        bl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        bl.setContentsMargins(16, 18, 16, 18)
        bl.setSpacing(8)
        t = QLabel("아직 이 논문의 요약 · 필독 하이라이트가 없습니다")
        t.setStyleSheet("font-size:14px; font-weight:700; color:#0f172a;")
        t.setWordWrap(True)
        d = QLabel(
            "상단의 'AI 심층 요약 · 하이라이트' 또는 '규칙기반 빠른 추출'을 클릭하면:\n"
            "1. 한 문장이 아닌 2~4문장 문단 단위로 핵심 논리·알고리즘·수치·한계를 PDF에 100% 매핑 하이라이트합니다.\n"
            "2. '내 논문 연결' 탭에서 현재 작업 중인 LaTeX(.tex) 인용 문장과 이 PDF의 근거 문단을 1:1로 비교해 보여줍니다.\n"
            "3. 실제 실행된 AI 모델·추론 레벨·소요 시간·매핑 성공률이 결과 상단에 투명하게 표시됩니다."
        )
        d.setWordWrap(True)
        d.setObjectName("mutedLabel")
        bl.addWidget(t)
        bl.addWidget(d)
        self.summary_layout.addWidget(box)
        self.summary_layout.addStretch(1)
        self.summary_scroll.sync_content_width()

    def _rebuild_summary_view(self) -> None:
        self._clear_layout(self.summary_layout)
        self._point_cards.clear()
        if not self.analysis:
            self._render_empty_summary()
            return

        a = self.analysis

        # 1. Reading Priority + Model Telemetry + TL;DR Hero Card
        hero = QFrame()
        hero.setObjectName("card")
        hero.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        hl = QVBoxLayout(hero)
        hl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        hl.setContentsMargins(12, 12, 12, 12)
        hl.setSpacing(7)

        prio_colors = {
            "필독": ("#6d28d9", "#f3e8ff", "#a855f7"),
            "권장": ("#0369a1", "#e0f2fe", "#0ea5e9"),
            "참고": ("#475569", "#f1f5f9", "#94a3b8"),
        }
        p_fg, p_bg, p_bd = prio_colors.get(a.reading_priority, prio_colors["권장"])
        top_row = QHBoxLayout()
        p_badge = QLabel(f"읽기 우선순위: {a.reading_priority}")
        p_badge.setStyleSheet(
            f"background:{p_bg}; color:{p_fg}; border:1px solid {p_bd}; "
            f"border-radius:10px; padding:2px 10px; font-size:11.5px; font-weight:700;"
        )
        top_row.addWidget(p_badge)
        top_row.addStretch(1)
        if a.total_evidence_count > 0:
            pct = int(round(100.0 * a.grounded_count / a.total_evidence_count))
            cov_lbl = QLabel(f"하이라이트 매핑 {a.grounded_count}/{a.total_evidence_count} ({pct}%)")
            cov_lbl.setStyleSheet(
                "background:#ecfdf5; color:#047857; border:1px solid #a7f3d0; "
                "border-radius:9px; padding:2px 8px; font-size:11px; font-weight:600;"
            )
            top_row.addWidget(cov_lbl)
        hl.addLayout(top_row)

        # Explicit Model & Reasoning Level Telemetry Strip!
        is_llm = a.backend != "local"
        telemetry_bg = "#eef2ff" if is_llm else "#f1f5f9"
        telemetry_fg = "#312e81" if is_llm else "#334155"
        telemetry_bd = "#c7d2fe" if is_llm else "#cbd5e1"
        engine_names = {
            "codex": "Codex CLI",
            "openai": "OpenAI / 호환 API",
            "gemini": "Google Gemini API",
            "anthropic": "Anthropic Claude API",
            "local": "오프라인 규칙기반 (LLM 미사용)",
        }
        eng_label = engine_names.get(a.backend, a.backend)
        time_str = f" · 소요 {a.elapsed_sec:.1f}초" if a.elapsed_sec else ""
        telemetry_lbl = _make_wrap_label(
            f"{'🤖' if is_llm else '⚡'} 분석 엔진: {eng_label}\n"
            f"• 모델: {a.model or '-'}   |   추론 레벨: {a.reasoning_effort or '기본'}{time_str}",
            f"background:{telemetry_bg}; color:{telemetry_fg}; border:1px solid {telemetry_bd}; "
            f"border-radius:7px; padding:6px 9px; font-size:11.5px; font-weight:600;",
        )
        hl.addWidget(telemetry_lbl)

        if a.priority_reason:
            pr_lbl = _make_wrap_label(a.priority_reason, "font-size:12px; color:#64748b;")
            hl.addWidget(pr_lbl)

        tldr_hdr = QLabel("핵심 요약 (TL;DR)")
        tldr_hdr.setObjectName("sectionHeader")
        hl.addWidget(tldr_hdr)

        tldr_lbl = _make_wrap_label(a.tldr, "font-size:13px; color:#0f172a;", selectable=True)
        hl.addWidget(tldr_lbl)

        if a.relevance_to_my_paper:
            rel_box = QFrame()
            rel_box.setStyleSheet(
                "QFrame { background:#f5f3ff; border:1px solid #ddd6fe; border-radius:8px; }"
            )
            rel_l = QVBoxLayout(rel_box)
            rel_l.setContentsMargins(9, 8, 9, 8)
            rel_l.setSpacing(5)
            r_lbl = _make_wrap_label(
                f"🎯 내 논문과의 연관성\n{a.relevance_to_my_paper}",
                "color:#4c1d95; font-size:12px; border:none;",
            )
            rel_l.addWidget(r_lbl)
            if a.manuscript_connections or (self.ref and self.ref.citations):
                btn_go_mc = QPushButton("🔗 내 논문(.tex) 인용 ↔ PDF 근거 1:1 비교 보기 →")
                btn_go_mc.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_go_mc.setStyleSheet(
                    "QPushButton { background:#ffffff; color:#6d28d9; border:1px solid #c4b5fd; "
                    "border-radius:6px; padding:4px 10px; font-size:11.5px; font-weight:700; }"
                    "QPushButton:hover { background:#ede9fe; }"
                )
                btn_go_mc.clicked.connect(lambda: self.tabs.setCurrentIndex(self.TAB_MANUSCRIPT))
                rel_l.addWidget(btn_go_mc)
            hl.addWidget(rel_box)
        self.summary_layout.addWidget(hero)

        # 2. Must-Read Roadmap Card
        if a.reading_roadmap:
            rm_card = QFrame()
            rm_card.setObjectName("card")
            rm_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            rm_l = QVBoxLayout(rm_card)
            rm_l.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            rm_l.setContentsMargins(12, 10, 12, 10)
            rm_l.setSpacing(6)
            rm_title = QLabel("🧭 추천 필독 로드맵 (클릭하면 PDF 해당 문단으로 이동)")
            rm_title.setWordWrap(True)
            rm_title.setObjectName("sectionHeader")
            rm_l.addWidget(rm_title)

            for step in a.reading_roadmap:
                row_btn = QPushButton(
                    f"{step.order}단계 · p.{step.page} [{step.section}] — {step.label} (약 {step.est_minutes}분)"
                )
                row_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                row_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                row_btn.setStyleSheet(
                    "QPushButton { text-align:left; background:#f8fafc; border:1px solid #e2e8f0; "
                    "border-radius:7px; padding:6px 10px; font-size:12px; color:#1e293b; }"
                    "QPushButton:hover { background:#eff6ff; border-color:#93c5fd; color:#1d4ed8; }"
                )
                row_btn.setToolTip(step.goal)
                if step.highlight_id:
                    row_btn.clicked.connect(
                        lambda _c=False, hid=step.highlight_id: self._on_card_evidence_clicked(hid)
                    )
                rm_l.addWidget(row_btn)
            self.summary_layout.addWidget(rm_card)

        # 3. Grounded Summary Point Cards
        sec_hdr = QLabel(f"📌 문단 하이라이트 근거 기반 심층 요약 ({len(a.summary_points)}개 주제)")
        sec_hdr.setObjectName("sectionHeader")
        self.summary_layout.addWidget(sec_hdr)

        for sp in a.summary_points:
            card = SummaryPointCard(sp)
            card.evidence_clicked.connect(self._on_card_evidence_clicked)
            self._point_cards[sp.id] = card
            self.summary_layout.addWidget(card)

        self.summary_layout.addStretch(1)
        self.summary_scroll.sync_content_width()

    # ---- Manuscript Connections Tab (내 논문 .tex 인용 ↔ 이 PDF 근거) ----
    def _rebuild_manuscript_links_view(self) -> None:
        self._clear_layout(self.manuscript_layout)
        if not self.ref:
            self.manuscript_layout.addStretch(1)
            self.manuscript_scroll.sync_content_width()
            return

        # Working manuscript overview card
        if self.project:
            m_card = QFrame()
            m_card.setObjectName("card")
            m_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            ml = QVBoxLayout(m_card)
            ml.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            ml.setContentsMargins(12, 10, 12, 10)
            ml.setSpacing(5)
            h = QLabel(f"📝 현재 작업 중인 내 논문: {self.project.manuscript_title or self.project.name}")
            h.setWordWrap(True)
            h.setStyleSheet("font-weight:700; font-size:13px; color:#1e3a8a;")
            ml.addWidget(h)
            cite_stat = QLabel(
                f"이 참고문헌({self.ref.cite_key})은 내 원고에서 총 {self.ref.cited_count}회 인용되었습니다."
                if self.ref.cited_count
                else f"이 참고문헌({self.ref.cite_key})은 아직 .tex 본문에 직접 \\cite 되지 않았습니다."
            )
            cite_stat.setWordWrap(True)
            cite_stat.setObjectName("mutedLabel")
            ml.addWidget(cite_stat)
            if self.project.manuscript_abstract:
                abs_short = self.project.manuscript_abstract[:340] + ("..." if len(self.project.manuscript_abstract) > 340 else "")
                al = QLabel(f"내 논문 초록 요약: {abs_short}")
                al.setWordWrap(True)
                al.setStyleSheet("color:#475569; font-size:11.5px; background:#f8fafc; padding:6px 8px; border-radius:6px;")
                ml.addWidget(al)
            self.manuscript_layout.addWidget(m_card)

        # Case A: Analyzed ManuscriptConnection cards (paired .tex snippet <-> PDF highlight!)
        conns: list[ManuscriptConnection] = (
            self.analysis.manuscript_connections if (self.analysis and self.analysis.manuscript_connections) else []
        )
        if conns:
            for idx, mc in enumerate(conns, 1):
                card = QFrame()
                card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                card.setStyleSheet(
                    "QFrame { background:#ffffff; border:1px solid #ddd6fe; border-left:4px solid #7c3aed; border-radius:10px; }"
                )
                cl = QVBoxLayout(card)
                cl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
                cl.setContentsMargins(12, 10, 12, 10)
                cl.setSpacing(6)

                top = QHBoxLayout()
                loc = QLabel(f"인용 #{idx} · {mc.tex_file}:{mc.line_no} ({mc.tex_section})")
                loc.setWordWrap(True)
                loc.setStyleSheet("font-weight:700; font-size:12px; color:#1d4ed8;")
                rel_b = QLabel(mc.relationship_type or "관련 연구")
                rel_b.setStyleSheet(
                    "background:#f3e8ff; color:#6d28d9; border:1px solid #c4b5fd; "
                    "border-radius:9px; padding:2px 8px; font-size:11px; font-weight:700;"
                )
                top.addWidget(loc, 1)
                top.addWidget(rel_b)
                cl.addLayout(top)

                if mc.my_citation_snippet:
                    my_box = QLabel(f"내 논문 원고 문장:\n“{mc.my_citation_snippet}”")
                    my_box.setWordWrap(True)
                    my_box.setStyleSheet(
                        "background:#eff6ff; color:#1e3a8a; border:1px solid #bfdbfe; "
                        "border-radius:7px; padding:7px 9px; font-size:12px;"
                    )
                    cl.addWidget(my_box)

                if mc.connection_analysis:
                    an_lbl = QLabel(f"🔎 연결 분석 & 인용 검증:\n{mc.connection_analysis}")
                    an_lbl.setWordWrap(True)
                    an_lbl.setStyleSheet("color:#0f172a; font-size:12.5px;")
                    cl.addWidget(an_lbl)

                if mc.suggested_writing_tip:
                    tip_lbl = QLabel(f"✍️ 원고 보강 팁: {mc.suggested_writing_tip}")
                    tip_lbl.setWordWrap(True)
                    tip_lbl.setStyleSheet(
                        "background:#ecfdf5; color:#065f46; border-radius:6px; padding:6px 8px; font-size:12px;"
                    )
                    cl.addWidget(tip_lbl)

                # Linked PDF supporting passage
                pdf_box = QFrame()
                pdf_box.setStyleSheet("QFrame { background:#faf5ff; border:1px solid #e9d5ff; border-radius:7px; }")
                pl = QVBoxLayout(pdf_box)
                pl.setContentsMargins(8, 7, 8, 7)
                pl.setSpacing(4)
                p_top = QHBoxLayout()
                p_loc = QLabel(f"대응 PDF 근거 · p.{mc.supporting_page} ({mc.supporting_section})")
                p_loc.setStyleSheet("font-weight:700; font-size:11.5px; color:#6d28d9;")
                p_top.addWidget(p_loc, 1)
                if mc.supporting_highlight_id:
                    btn_jump = QPushButton(f"p.{mc.supporting_page} 하이라이트 보기 →")
                    btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_jump.setStyleSheet(
                        "QPushButton { background:#7c3aed; color:#ffffff; border:none; "
                        "border-radius:10px; padding:3px 10px; font-size:11px; font-weight:700; }"
                        "QPushButton:hover { background:#6d28d9; }"
                    )
                    btn_jump.clicked.connect(
                        lambda _c=False, hid=mc.supporting_highlight_id: self._on_card_evidence_clicked(hid)
                    )
                    p_top.addWidget(btn_jump)
                pl.addLayout(p_top)
                if mc.supporting_quote:
                    sq = mc.supporting_quote if len(mc.supporting_quote) <= 280 else mc.supporting_quote[:277] + "..."
                    sq_lbl = QLabel(f'“{sq}”')
                    sq_lbl.setWordWrap(True)
                    sq_lbl.setStyleSheet("color:#475569; font-style:italic; font-size:11.5px; border:none;")
                    pl.addWidget(sq_lbl)
                cl.addWidget(pdf_box)

                self.manuscript_layout.addWidget(card)
        elif self.ref.citations:
            # Show raw .tex citations even before analysis is run!
            info = QLabel("아래는 내 LaTeX 원고에서 이 논문을 인용한 위치입니다. 상단 분석 버튼을 누르면 각 인용에 대응하는 PDF 문단 하이라이트와 인용 검증이 자동 매칭됩니다.")
            info.setWordWrap(True)
            info.setObjectName("mutedLabel")
            self.manuscript_layout.addWidget(info)
            for idx, c in enumerate(self.ref.citations, 1):
                c_card = QFrame()
                c_card.setObjectName("card")
                c_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
                cl = QVBoxLayout(c_card)
                cl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
                cl.setContentsMargins(11, 9, 11, 9)
                cl.setSpacing(4)
                hdr = QLabel(f"#{idx} · {c.file_path}:{c.line_no} · {c.section} (\\{c.command})")
                hdr.setStyleSheet("font-weight:700; font-size:12px; color:#1d4ed8;")
                snip = QLabel(c.snippet)
                snip.setWordWrap(True)
                snip.setStyleSheet("font-size:12px; color:#334155;")
                cl.addWidget(hdr)
                cl.addWidget(snip)
                self.manuscript_layout.addWidget(c_card)
        else:
            empty = QLabel("이 논문을 직접 인용한 .tex 위치가 없습니다.\n상단 분석을 실행하면 내 논문 초록을 기준으로 가장 관련 깊은 PDF 문단을 자동으로 연결해 드립니다.")
            empty.setWordWrap(True)
            empty.setObjectName("mutedLabel")
            empty.setStyleSheet("padding:16px;")
            self.manuscript_layout.addWidget(empty)

        self.manuscript_layout.addStretch(1)
        self.manuscript_scroll.sync_content_width()

    def _on_card_evidence_clicked(self, highlight_id: str) -> None:
        self.inspect_highlight(highlight_id, scroll_to_card=False)
        self.jump_highlight_requested.emit(highlight_id)

    # ---- Highlight Map Tab ----
    def _set_map_filter(self, cat: str) -> None:
        self._map_cat_filter = cat
        for key, btn in self._map_chips.items():
            btn.setChecked(key == cat)
        self._rebuild_highlight_map()

    def _rebuild_highlight_map(self) -> None:
        self._clear_layout(self.map_layout)
        q = self.map_search.text().strip().lower()
        filtered = []
        for h in sorted(self.highlights, key=lambda x: (x.page, -x.importance)):
            if self._map_cat_filter != "all" and h.category != self._map_cat_filter:
                continue
            if q:
                hay = f"{h.quote} {h.summary_title} {h.derivation_note} {h.section}".lower()
                if q not in hay:
                    continue
            filtered.append(h)

        if not filtered:
            empty = QLabel("표시할 하이라이트가 없습니다.\nAI 심층 분석을 실행하거나 PDF에서 텍스트를 드래그해 하이라이트를 추가하세요.")
            empty.setWordWrap(True)
            empty.setObjectName("mutedLabel")
            empty.setStyleSheet("padding:20px;")
            self.map_layout.addWidget(empty)
            self.map_layout.addStretch(1)
            return

        for h in filtered:
            cat_label, dark_c, soft_bg, accent_c = HIGHLIGHT_CATEGORIES.get(
                h.category, HIGHLIGHT_CATEGORIES["core"]
            )
            item_card = QFrame()
            item_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            item_card.setStyleSheet(
                f"QFrame {{ background:#ffffff; border:1px solid #e2e8f0; border-left:4px solid {accent_c}; border-radius:8px; }}"
            )
            il = QVBoxLayout(item_card)
            il.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            il.setContentsMargins(10, 8, 10, 8)
            il.setSpacing(4)

            top = QHBoxLayout()
            lbl = QLabel(f"p.{h.page} · {cat_label} · {h.summary_title}")
            lbl.setStyleSheet(f"font-weight:700; font-size:12px; color:{dark_c};")
            lbl.setWordWrap(True)
            btn_go = QPushButton("이동 →")
            btn_go.setObjectName("ghostBtn")
            btn_go.clicked.connect(lambda _c=False, hid=h.id: self._on_card_evidence_clicked(hid))
            top.addWidget(lbl, 1)
            top.addWidget(btn_go)
            if h.source == "user":
                btn_del = QPushButton(make_icon("trash", "#be123c"), "")
                btn_del.setObjectName("ghostBtn")
                btn_del.clicked.connect(lambda _c=False, hid=h.id: self.delete_highlight_requested.emit(hid))
                top.addWidget(btn_del)
            il.addLayout(top)

            q_short = h.quote if len(h.quote) <= 220 else h.quote[:217] + "..."
            ql = QLabel(f'“{q_short}”')
            ql.setWordWrap(True)
            ql.setStyleSheet("color:#475569; font-style:italic; font-size:11.5px;")
            il.addWidget(ql)

            if h.derivation_note:
                dl = QLabel(h.derivation_note)
                dl.setWordWrap(True)
                dl.setStyleSheet("color:#1e293b; font-size:12px;")
                il.addWidget(dl)

            self.map_layout.addWidget(item_card)
        self.map_layout.addStretch(1)

    # ---- Grounded Q&A Tab ----
    def _submit_question(self, text: str) -> None:
        q = (text or "").strip()
        if not q or self.ref is None:
            return
        self.qa_input.clear()
        self.tabs.setCurrentIndex(self.TAB_QA)
        self.ask_question_requested.emit(q)

    def _rebuild_chat_view(self, messages: list[ChatMessage]) -> None:
        self._clear_layout(self.qa_layout)
        if not messages:
            intro = QLabel(
                "현재 열린 논문에 대해 질문하면 PDF 원문에서 정확한 근거 문단을 찾아 페이지 링크와 함께 답변합니다."
            )
            intro.setWordWrap(True)
            intro.setObjectName("mutedLabel")
            intro.setStyleSheet("padding:16px;")
            self.qa_layout.addWidget(intro)
            self.qa_layout.addStretch(1)
            return

        for msg in messages:
            bubble = QFrame()
            bubble.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            is_user = msg.role == "user"
            bubble.setStyleSheet(
                "QFrame { background:#dbeafe; border:1px solid #93c5fd; border-radius:9px; }"
                if is_user
                else "QFrame { background:#ffffff; border:1px solid #e2e8f0; border-radius:9px; }"
            )
            bl = QVBoxLayout(bubble)
            bl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            bl.setContentsMargins(10, 8, 10, 8)
            bl.setSpacing(6)

            who = QLabel("나" if is_user else "CiteLens 근거 답변")
            who.setStyleSheet(
                "font-size:11px; font-weight:700; color:#1d4ed8;" if is_user else "font-size:11px; font-weight:700; color:#6d28d9;"
            )
            bl.addWidget(who)

            body = QLabel(msg.content)
            body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            body.setStyleSheet("font-size:12.5px; color:#0f172a;")
            bl.addWidget(body)

            if not is_user and msg.citations:
                cites_row = QHBoxLayout()
                cites_row.setSpacing(5)
                for idx, c in enumerate(msg.citations, 1):
                    pg = int(c.get("page", 1))
                    rects = c.get("rects") or []
                    sec = c.get("section", f"Page {pg}")
                    btn = QPushButton(f"근거 #{idx} · p.{pg}")
                    btn.setObjectName("chipBtn")
                    btn.setToolTip(f"[{sec}]\n{c.get('quote', '')[:220]}\n\n{c.get('explanation', '')}")
                    btn.clicked.connect(
                        lambda _ch=False, p=pg, r=rects: self.jump_temp_citation_requested.emit(p, r)
                    )
                    cites_row.addWidget(btn)
                cites_row.addStretch(1)
                bl.addLayout(cites_row)

            self.qa_layout.addWidget(bubble)
        self.qa_layout.addStretch(1)
        self.qa_scroll.verticalScrollBar().setValue(self.qa_scroll.verticalScrollBar().maximum())
