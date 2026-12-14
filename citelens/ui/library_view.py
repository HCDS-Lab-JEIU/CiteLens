"""EndNote-style Reference Library view: Smart Collections, Sortable Table, and Reference Inspector."""
from __future__ import annotations

import webbrowser
from collections import Counter
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QDragEnterEvent, QDropEvent, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from citelens.core.bibtex import (
    format_citation,
    format_clean_bibtex,
    parse_bibtex_text,
)
from citelens.core.downloader import scholar_search_url
from citelens.models import (
    PDF_STATUS_LABELS,
    ProjectInfo,
    READ_STATUS_LABELS,
    ReferenceEntry,
)
from citelens.ui.theme import make_icon


class _NumericTableItem(QTableWidgetItem):
    """QTableWidgetItem sorting by numeric UserRole key when present."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        a = self.data(Qt.ItemDataRole.UserRole)
        b = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a < b
        return super().__lt__(other)


class LibraryView(QWidget):
    open_reader_requested = pyqtSignal(str)  # ref_id
    download_single_requested = pyqtSignal(str)  # ref_id
    download_batch_requested = pyqtSignal(list)  # list[str] ref_ids
    enrich_requested = pyqtSignal(list)  # list[str] ref_ids
    attach_pdf_requested = pyqtSignal(str, str)  # ref_id, pdf_path
    auto_match_folder_requested = pyqtSignal(str)  # folder_path
    reference_updated = pyqtSignal(object)  # ReferenceEntry
    add_reference_requested = pyqtSignal()
    export_bibtex_requested = pyqtSignal()
    rescan_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.project: ProjectInfo | None = None
        self.references: list[ReferenceEntry] = []
        self.ref_map: dict[str, ReferenceEntry] = {}
        self.active_filter: tuple[str, str] = ("smart", "all")
        self.selected_ref_id: str = ""
        self._suppress_inspector = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(splitter, 1)

        # ---- Left Rail: EndNote-style Smart Collections & Groups ----
        left_pane = QWidget()
        left_pane.setObjectName("sidebarPane")
        left_pane.setMinimumWidth(215)
        left_pane.setMaximumWidth(310)
        lv = QVBoxLayout(left_pane)
        lv.setContentsMargins(10, 12, 10, 10)
        lv.setSpacing(8)

        proj_card = QFrame()
        proj_card.setObjectName("card")
        pc_l = QVBoxLayout(proj_card)
        pc_l.setContentsMargins(10, 10, 10, 10)
        pc_l.setSpacing(4)
        self.proj_title_lbl = QLabel("프로젝트를 열어주세요")
        self.proj_title_lbl.setWordWrap(True)
        self.proj_title_lbl.setStyleSheet("font-weight:700; font-size:13px; color:#0f172a;")
        self.proj_meta_lbl = QLabel("LaTeX 폴더를 드래그하거나 상단에서 선택하세요.")
        self.proj_meta_lbl.setWordWrap(True)
        self.proj_meta_lbl.setObjectName("mutedLabel")
        pc_l.addWidget(self.proj_title_lbl)
        pc_l.addWidget(self.proj_meta_lbl)
        lv.addWidget(proj_card)

        grp_header = QHBoxLayout()
        lbl_col = QLabel("컬렉션 & 그룹")
        lbl_col.setObjectName("sectionHeader")
        btn_new_grp = QPushButton("+ 그룹")
        btn_new_grp.setObjectName("ghostBtn")
        btn_new_grp.setToolTip("선택한 논문에 새 EndNote 그룹 추가")
        btn_new_grp.clicked.connect(self._create_group_for_selected)
        grp_header.addWidget(lbl_col)
        grp_header.addStretch(1)
        grp_header.addWidget(btn_new_grp)
        lv.addLayout(grp_header)

        self.groups_tree = QTreeWidget()
        self.groups_tree.setHeaderHidden(True)
        self.groups_tree.setIndentation(14)
        self.groups_tree.itemClicked.connect(self._on_tree_clicked)
        lv.addWidget(self.groups_tree, 1)

        splitter.addWidget(left_pane)

        # ---- Center Pane: Action Bar + Reference Table ----
        center_pane = QWidget()
        center_pane.setObjectName("whitePane")
        cv = QVBoxLayout(center_pane)
        cv.setContentsMargins(12, 10, 12, 10)
        cv.setSpacing(8)

        # Toolbar row 1: full-width search bar
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("제목, 저자, 연도, BibTeX 키, 학회, 태그 검색... (Ctrl+F)")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._refresh_table)
        cv.addWidget(self.search_edit)

        # Toolbar row 2: primary action buttons
        bar = QHBoxLayout()
        bar.setSpacing(6)

        self.btn_batch_dl = QPushButton(make_icon("download", "#ffffff"), " PDF 일괄 다운")
        self.btn_batch_dl.setObjectName("primaryBtn")
        self.btn_batch_dl.setToolTip("PDF가 없는 모든 참고문헌의 오픈액세스 PDF를 10개 이상 학술 소스에서 자동 탐색·다운로드합니다.")
        self.btn_batch_dl.clicked.connect(self._trigger_batch_download)
        bar.addWidget(self.btn_batch_dl)

        self.btn_match_pdfs = QPushButton(make_icon("folder", "#1e293b"), " 로컬 PDF 자동매칭")
        self.btn_match_pdfs.setToolTip("Downloads 폴더나 기존 PDF 폴더를 스캔해 DOI·제목으로 .bib 항목에 자동 연결합니다.")
        match_menu = QMenu(self)
        act_dl_dir = QAction("Downloads 폴더 스캔해 자동 매칭", self)
        act_dl_dir.triggered.connect(lambda: self.auto_match_folder_requested.emit(str(Path.home() / "Downloads")))
        act_pick_dir = QAction("특정 PDF 폴더 선택해 자동 매칭...", self)
        act_pick_dir.triggered.connect(self._pick_folder_to_auto_match)
        act_open_oa = QAction("확보된 '브라우저 OA' 링크들 일괄 열기 (최대 8건)", self)
        act_open_oa.triggered.connect(self._open_all_browser_oa_links)
        match_menu.addAction(act_dl_dir)
        match_menu.addAction(act_pick_dir)
        match_menu.addSeparator()
        match_menu.addAction(act_open_oa)
        self.btn_match_pdfs.setMenu(match_menu)
        bar.addWidget(self.btn_match_pdfs)

        self.btn_enrich_all = QPushButton(make_icon("clean", "#1e293b"), " 메타데이터 정리")
        self.btn_enrich_all.setToolTip("DOI/초록/학회 등이 누락된 항목을 Crossref·OpenAlex·Semantic Scholar에서 보완합니다.")
        self.btn_enrich_all.clicked.connect(self._trigger_enrich_missing)
        bar.addWidget(self.btn_enrich_all)

        self.btn_export_bib = QPushButton(make_icon("export", "#1e293b"), " 정리 BibTeX")
        self.btn_export_bib.clicked.connect(self.export_bibtex_requested.emit)
        bar.addWidget(self.btn_export_bib)

        self.btn_add_ref = QPushButton(make_icon("plus", "#1e293b"), " 추가")
        self.btn_add_ref.setToolTip("DOI / arXiv ID / BibTeX로 레퍼런스 추가")
        self.btn_add_ref.clicked.connect(self.add_reference_requested.emit)
        bar.addWidget(self.btn_add_ref)
        bar.addStretch(1)
        cv.addLayout(bar)

        # Batch progress banner (hidden unless running)
        self.progress_frame = QFrame()
        self.progress_frame.setObjectName("softCard")
        pf_l = QHBoxLayout(self.progress_frame)
        pf_l.setContentsMargins(10, 6, 10, 6)
        self.progress_lbl = QLabel("")
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumHeight(14)
        self.progress_bar.setTextVisible(True)
        self.btn_cancel_task = QPushButton("중단")
        self.btn_cancel_task.setObjectName("ghostBtn")
        pf_l.addWidget(self.progress_lbl, 2)
        pf_l.addWidget(self.progress_bar, 1)
        pf_l.addWidget(self.btn_cancel_task)
        self.progress_frame.hide()
        cv.addWidget(self.progress_frame)

        # Summary stats strip
        stats_row = QHBoxLayout()
        self.stats_lbl = QLabel("레퍼런스 0건")
        self.stats_lbl.setObjectName("mutedLabel")
        stats_row.addWidget(self.stats_lbl)
        stats_row.addStretch(1)
        hint_lbl = QLabel("팁: 행 더블클릭 → 스마트 리더 열기 · PDF 파일 드래그 → 선택 항목에 연결")
        hint_lbl.setObjectName("mutedLabel")
        stats_row.addWidget(hint_lbl)
        cv.addLayout(stats_row)

        # Main EndNote Table
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "★", "PDF", "요약", "인용", "연도", "저자", "제목", "학회 / 저널", "BibTeX Key", "읽기 상태"
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._open_context_menu)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)

        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(False)
        col_widths = [34, 72, 56, 56, 56, 150, 320, 175, 130, 82]
        for idx, w in enumerate(col_widths):
            self.table.setColumnWidth(idx, w)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        cv.addWidget(self.table, 1)

        splitter.addWidget(center_pane)

        # ---- Right Pane: EndNote Inspector ----
        right_pane = QWidget()
        right_pane.setObjectName("whitePane")
        right_pane.setMinimumWidth(330)
        rv = QVBoxLayout(right_pane)
        rv.setContentsMargins(12, 12, 12, 10)
        rv.setSpacing(8)

        self.insp_title = QLabel("논문을 선택하세요")
        self.insp_title.setWordWrap(True)
        self.insp_title.setStyleSheet("font-size:15px; font-weight:700; color:#0f172a;")
        rv.addWidget(self.insp_title)

        self.insp_meta = QLabel("")
        self.insp_meta.setWordWrap(True)
        self.insp_meta.setObjectName("mutedLabel")
        rv.addWidget(self.insp_meta)

        self.insp_issues = QLabel("")
        self.insp_issues.setWordWrap(True)
        self.insp_issues.setStyleSheet(
            "background:#fff7ed; color:#9a3412; border:1px solid #fed7aa; border-radius:6px; padding:5px 8px; font-size:12px;"
        )
        self.insp_issues.hide()
        rv.addWidget(self.insp_issues)

        # Inspector action buttons
        act_row1 = QHBoxLayout()
        act_row1.setSpacing(6)
        self.btn_open_reader = QPushButton(make_icon("reader", "#ffffff"), " 스마트 리더 열기")
        self.btn_open_reader.setObjectName("accentBtn")
        self.btn_open_reader.clicked.connect(self._open_selected_in_reader)
        self.btn_dl_one = QPushButton(make_icon("download", "#ffffff"), " PDF 받기")
        self.btn_dl_one.setObjectName("primaryBtn")
        self.btn_dl_one.clicked.connect(self._download_selected)
        act_row1.addWidget(self.btn_open_reader, 1)
        act_row1.addWidget(self.btn_dl_one)
        rv.addLayout(act_row1)

        act_row2 = QHBoxLayout()
        act_row2.setSpacing(5)
        self.btn_attach_pdf = QPushButton(make_icon("link", "#334155"), " PDF 연결")
        self.btn_attach_pdf.setStyleSheet("padding:5px 8px; font-size:12px;")
        self.btn_attach_pdf.clicked.connect(self._attach_pdf_dialog)
        self.btn_enrich_one = QPushButton(make_icon("clean", "#334155"), " 정보 보완")
        self.btn_enrich_one.setStyleSheet("padding:5px 8px; font-size:12px;")
        self.btn_enrich_one.clicked.connect(self._enrich_selected)
        self.btn_web_open = QPushButton(make_icon("globe", "#334155"), " 웹 찾기")
        self.btn_web_open.setStyleSheet("padding:5px 8px; font-size:12px;")
        web_menu = QMenu(self)
        a_doi = QAction("DOI / 출판사 원문 페이지 열기", self)
        a_doi.triggered.connect(lambda: self._open_selected_web("doi"))
        a_sch_pdf = QAction("Google Scholar PDF 직접 검색", self)
        a_sch_pdf.triggered.connect(lambda: self._open_selected_web("scholar_pdf"))
        a_sch = QAction("Google Scholar 검색", self)
        a_sch.triggered.connect(lambda: self._open_selected_web("scholar"))
        a_s2 = QAction("Semantic Scholar 검색", self)
        a_s2.triggered.connect(lambda: self._open_selected_web("s2"))
        web_menu.addAction(a_doi)
        web_menu.addAction(a_sch_pdf)
        web_menu.addAction(a_sch)
        web_menu.addAction(a_s2)
        self.btn_web_open.setMenu(web_menu)
        act_row2.addWidget(self.btn_attach_pdf)
        act_row2.addWidget(self.btn_enrich_one)
        act_row2.addWidget(self.btn_web_open)
        rv.addLayout(act_row2)

        # Inspector tabs
        self.insp_tabs = QTabWidget()
        rv.addWidget(self.insp_tabs, 1)

        # Tab A: Overview + Manuscript Citations + EndNote metadata controls
        tab_ov = QWidget()
        ov_l = QVBoxLayout(tab_ov)
        ov_l.setContentsMargins(4, 8, 4, 4)
        ov_l.setSpacing(8)

        status_row = QHBoxLayout()
        status_row.addWidget(QLabel("읽기 상태:"))
        self.status_combo = QComboBox()
        for k, label in READ_STATUS_LABELS.items():
            self.status_combo.addItem(label, k)
        self.status_combo.currentIndexChanged.connect(self._save_inspector_quick_fields)
        status_row.addWidget(self.status_combo, 1)

        status_row.addWidget(QLabel("중요도:"))
        self.rating_combo = QComboBox()
        for r in range(6):
            self.rating_combo.addItem("★" * r + "☆" * (5 - r) if r else "미지정", r)
        self.rating_combo.currentIndexChanged.connect(self._save_inspector_quick_fields)
        status_row.addWidget(self.rating_combo)
        ov_l.addLayout(status_row)

        tag_row = QHBoxLayout()
        tag_row.addWidget(QLabel("그룹/태그:"))
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("쉼표로 구분 (예: Baseline, GPU, 필독)")
        self.tags_edit.editingFinished.connect(self._save_inspector_quick_fields)
        tag_row.addWidget(self.tags_edit, 1)
        ov_l.addLayout(tag_row)

        lbl_ctx = QLabel("내 LaTeX 논문에서의 인용 문맥")
        lbl_ctx.setObjectName("sectionHeader")
        ov_l.addWidget(lbl_ctx)

        self.cite_context_browser = QTextBrowser()
        self.cite_context_browser.setMaximumHeight(165)
        self.cite_context_browser.setStyleSheet(
            "QTextBrowser { background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:6px; font-size:12px; }"
        )
        ov_l.addWidget(self.cite_context_browser)

        lbl_abs = QLabel("초록 (Abstract)")
        lbl_abs.setObjectName("sectionHeader")
        ov_l.addWidget(lbl_abs)
        self.abs_browser = QTextBrowser()
        self.abs_browser.setMaximumHeight(140)
        self.abs_browser.setStyleSheet(
            "QTextBrowser { background:#ffffff; border:1px solid #e2e8f0; border-radius:8px; padding:6px; font-size:12px; color:#334155; }"
        )
        ov_l.addWidget(self.abs_browser)

        lbl_note = QLabel("내 메모")
        lbl_note.setObjectName("sectionHeader")
        ov_l.addWidget(lbl_note)
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText("이 논문에 대한 연구 메모를 기록하세요...")
        self.notes_edit.setMaximumHeight(90)
        ov_l.addWidget(self.notes_edit)
        btn_save_note = QPushButton("메모 저장")
        btn_save_note.clicked.connect(self._save_inspector_quick_fields)
        ov_l.addWidget(btn_save_note, alignment=Qt.AlignmentFlag.AlignRight)

        self.insp_tabs.addTab(tab_ov, "개요 · 인용")

        # Tab B: EndNote Citation Formatter
        tab_cit = QWidget()
        cit_l = QVBoxLayout(tab_cit)
        cit_l.setContentsMargins(4, 8, 4, 4)
        cit_l.setSpacing(8)
        st_row = QHBoxLayout()
        st_row.addWidget(QLabel("인용 스타일:"))
        self.style_combo = QComboBox()
        for st in ("APA", "IEEE", "ACM", "LaTeX", "BibTeX"):
            self.style_combo.addItem(st, st)
        self.style_combo.currentIndexChanged.connect(self._update_citation_preview)
        st_row.addWidget(self.style_combo, 1)
        btn_copy_cit = QPushButton(make_icon("copy", "#1e293b"), " 복사")
        btn_copy_cit.clicked.connect(self._copy_formatted_citation)
        st_row.addWidget(btn_copy_cit)
        cit_l.addLayout(st_row)

        self.citation_preview = QPlainTextEdit()
        self.citation_preview.setReadOnly(True)
        self.citation_preview.setStyleSheet("font-family: 'Segoe UI', 'Cascadia Mono', monospace; font-size:12px;")
        cit_l.addWidget(self.citation_preview, 1)
        self.insp_tabs.addTab(tab_cit, "인용 복사")

        # Tab C: BibTeX Editor
        tab_bib = QWidget()
        bib_l = QVBoxLayout(tab_bib)
        bib_l.setContentsMargins(4, 8, 4, 4)
        bib_l.setSpacing(6)
        self.bib_editor = QPlainTextEdit()
        self.bib_editor.setStyleSheet("font-family: 'Cascadia Mono', Consolas, monospace; font-size:12px;")
        bib_l.addWidget(self.bib_editor, 1)
        bib_btns = QHBoxLayout()
        btn_norm_bib = QPushButton("자동 정규화")
        btn_norm_bib.clicked.connect(self._normalize_selected_bibtex)
        btn_save_bib = QPushButton("BibTeX 변경 적용")
        btn_save_bib.setObjectName("primaryBtn")
        btn_save_bib.clicked.connect(self._apply_bibtex_edit)
        bib_btns.addWidget(btn_norm_bib)
        bib_btns.addStretch(1)
        bib_btns.addWidget(btn_save_bib)
        bib_l.addLayout(bib_btns)
        self.insp_tabs.addTab(tab_bib, "BibTeX")

        splitter.addWidget(right_pane)
        splitter.setSizes([235, 760, 385])
        self._set_inspector_enabled(False)

    # ---- Public API ----
    def set_data(self, project: ProjectInfo | None, references: list[ReferenceEntry]) -> None:
        self.project = project
        self.references = list(references)
        self.ref_map = {r.id: r for r in self.references}

        if project:
            self.proj_title_lbl.setText(project.manuscript_title or project.name)
            self.proj_meta_lbl.setText(
                f"폴더: {project.name}\n.bib {len(project.bib_files)}개 · .tex {len(project.tex_files)}개 · 총 {len(references)}편"
            )
        else:
            self.proj_title_lbl.setText("프로젝트를 열어주세요")
            self.proj_meta_lbl.setText("LaTeX 폴더를 드래그하거나 상단에서 선택하세요.")

        self._rebuild_tree()
        self._refresh_table()
        if self.selected_ref_id in self.ref_map:
            self._populate_inspector(self.ref_map[self.selected_ref_id])
        elif self.references:
            self.select_reference(self.references[0].id)
        else:
            self._set_inspector_enabled(False)

    def update_single_reference(self, ref: ReferenceEntry) -> None:
        self.ref_map[ref.id] = ref
        for i, r in enumerate(self.references):
            if r.id == ref.id:
                self.references[i] = ref
                break
        else:
            self.references.append(ref)
        self._rebuild_tree()
        self._refresh_table(preserve_selection=True)
        if self.selected_ref_id == ref.id:
            self._populate_inspector(ref)

    def select_reference(self, ref_id: str) -> None:
        self.selected_ref_id = ref_id
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 8)
            if item and item.data(Qt.ItemDataRole.UserRole) == ref_id:
                self.table.selectRow(row)
                break
        if ref_id in self.ref_map:
            self._populate_inspector(self.ref_map[ref_id])

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def show_progress(self, label: str, current: int, total: int, cancel_cb=None) -> None:
        self.progress_lbl.setText(label)
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(current)
        try:
            self.btn_cancel_task.clicked.disconnect()
        except TypeError:
            pass
        if cancel_cb:
            self.btn_cancel_task.show()
            self.btn_cancel_task.clicked.connect(cancel_cb)
        else:
            self.btn_cancel_task.hide()
        self.progress_frame.show()

    def hide_progress(self) -> None:
        self.progress_frame.hide()

    # ---- Collections Tree ----
    def _rebuild_tree(self) -> None:
        self.groups_tree.clear()
        refs = self.references
        smart_root = QTreeWidgetItem(["스마트 컬렉션"])
        smart_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        font_b = QFont()
        font_b.setBold(True)
        smart_root.setFont(0, font_b)

        counts = {
            "all": len(refs),
            "cited": sum(1 for r in refs if r.cited_count > 0),
            "uncited": sum(1 for r in refs if r.cited_count == 0),
            "has_pdf": sum(1 for r in refs if r.has_pdf),
            "no_pdf": sum(1 for r in refs if not r.has_pdf),
            "summarized": sum(1 for r in refs if r.summary_status != "none"),
            "starred": sum(1 for r in refs if r.starred or r.read_status == "must_read"),
            "issues": sum(1 for r in refs if r.duplicate_of or len(r.quality_issues) >= 2),
        }
        smart_defs = [
            ("all", "전체 레퍼런스"),
            ("cited", "본문 인용됨 (Cited)"),
            ("uncited", "미인용 (Uncited)"),
            ("has_pdf", "PDF 확보됨"),
            ("no_pdf", "PDF 미다운로드"),
            ("summarized", "요약 · 하이라이트 완료"),
            ("starred", "필독 · 즐겨찾기 (★)"),
            ("issues", "중복 · 메타데이터 점검"),
        ]
        for key, title in smart_defs:
            it = QTreeWidgetItem([f"{title}  ({counts[key]})"])
            it.setData(0, Qt.ItemDataRole.UserRole, ("smart", key))
            smart_root.addChild(it)
        self.groups_tree.addTopLevelItem(smart_root)
        smart_root.setExpanded(True)

        # Custom EndNote Groups
        group_counter: Counter[str] = Counter()
        for r in refs:
            for g in r.groups:
                group_counter[g] += 1
        if group_counter:
            grp_root = QTreeWidgetItem(["내 그룹 (EndNote)"])
            grp_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
            grp_root.setFont(0, font_b)
            for g, cnt in sorted(group_counter.items()):
                it = QTreeWidgetItem([f"{g}  ({cnt})"])
                it.setData(0, Qt.ItemDataRole.UserRole, ("group", g))
                grp_root.addChild(it)
            self.groups_tree.addTopLevelItem(grp_root)
            grp_root.setExpanded(True)

        # Years breakdown
        year_counter = Counter(r.year for r in refs if r.year)
        if year_counter:
            yr_root = QTreeWidgetItem(["출판 연도"])
            yr_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
            yr_root.setFont(0, font_b)
            for yr, cnt in sorted(year_counter.items(), reverse=True)[:12]:
                it = QTreeWidgetItem([f"{yr}년  ({cnt})"])
                it.setData(0, Qt.ItemDataRole.UserRole, ("year", yr))
                yr_root.addChild(it)
            self.groups_tree.addTopLevelItem(yr_root)
            yr_root.setExpanded(False)

    def _on_tree_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self.active_filter = data
            self._refresh_table()

    # ---- Table Filtering & Rendering ----
    def _filtered_references(self) -> list[ReferenceEntry]:
        kind, val = self.active_filter
        q = self.search_edit.text().strip().lower()
        result: list[ReferenceEntry] = []

        for r in self.references:
            if kind == "smart":
                if val == "cited" and r.cited_count <= 0:
                    continue
                elif val == "uncited" and r.cited_count > 0:
                    continue
                elif val == "has_pdf" and not r.has_pdf:
                    continue
                elif val == "no_pdf" and r.has_pdf:
                    continue
                elif val == "summarized" and r.summary_status == "none":
                    continue
                elif val == "starred" and not (r.starred or r.read_status == "must_read"):
                    continue
                elif val == "issues" and not (r.duplicate_of or len(r.quality_issues) >= 2):
                    continue
            elif kind == "group" and val not in r.groups:
                continue
            elif kind == "year" and r.year != val:
                continue

            if q:
                hay = " ".join([
                    r.cite_key, r.title, " ".join(r.authors), r.year, r.venue,
                    r.doi, " ".join(r.tags), " ".join(r.groups), r.abstract[:400],
                ]).lower()
                if q not in hay:
                    continue
            result.append(r)
        return result

    def _refresh_table(self, preserve_selection: bool = False) -> None:
        keep_id = self.selected_ref_id if preserve_selection else ""
        rows = self._filtered_references()
        was_sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))

        pdf_ok = sum(1 for r in rows if r.has_pdf)
        sum_ok = sum(1 for r in rows if r.summary_status != "none")
        cited_ok = sum(1 for r in rows if r.cited_count > 0)
        self.stats_lbl.setText(
            f"표시 {len(rows)}편 (전체 {len(self.references)}편) · 본문 인용 {cited_ok}편 · PDF 확보 {pdf_ok}편 · 요약 완료 {sum_ok}편"
        )

        selected_row = -1
        for row_idx, ref in enumerate(rows):
            if ref.id == keep_id:
                selected_row = row_idx

            # Col 0: Star
            star_it = _NumericTableItem("★" if ref.starred else "☆")
            star_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            star_it.setData(Qt.ItemDataRole.UserRole, 1 if ref.starred else 0)
            star_it.setForeground(QColor("#eab308" if ref.starred else "#cbd5e1"))
            self.table.setItem(row_idx, 0, star_it)

            # Col 1: PDF status
            if ref.has_pdf:
                pdf_txt, pdf_fg, pdf_rank = "● PDF", "#047857", 4
            elif ref.pdf_status == "downloading":
                pdf_txt, pdf_fg, pdf_rank = "다운중..", "#2563eb", 3
            elif ref.pdf_status == "browser_oa" or ref.oa_browser_url:
                pdf_txt, pdf_fg, pdf_rank = "브라우저OA", "#0284c7", 2
            elif ref.pdf_status == "paywalled":
                pdf_txt, pdf_fg, pdf_rank = "유료/수동", "#c2410c", 1
            else:
                pdf_txt, pdf_fg, pdf_rank = "미보유", "#94a3b8", 0
            pdf_it = _NumericTableItem(pdf_txt)
            pdf_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            pdf_it.setData(Qt.ItemDataRole.UserRole, pdf_rank)
            pdf_it.setForeground(QColor(pdf_fg))
            self.table.setItem(row_idx, 1, pdf_it)

            # Col 2: Summary status
            sum_map = {"ai": ("AI 요약", "#6d28d9", 2), "local": ("로컬요약", "#0369a1", 1), "none": ("-", "#cbd5e1", 0)}
            stxt, sfg, srank = sum_map.get(ref.summary_status, ("-", "#cbd5e1", 0))
            sum_it = _NumericTableItem(stxt)
            sum_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            sum_it.setData(Qt.ItemDataRole.UserRole, srank)
            sum_it.setForeground(QColor(sfg))
            self.table.setItem(row_idx, 2, sum_it)

            # Col 3: Cited count in manuscript
            cit_txt = f"{ref.cited_count}회" if ref.cited_count else "-"
            cit_it = _NumericTableItem(cit_txt)
            cit_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            cit_it.setData(Qt.ItemDataRole.UserRole, ref.cited_count)
            cit_it.setForeground(QColor("#1d4ed8" if ref.cited_count else "#94a3b8"))
            self.table.setItem(row_idx, 3, cit_it)

            # Col 4: Year
            yr_num = int(ref.year) if ref.year.isdigit() else 0
            yr_it = _NumericTableItem(ref.year or "-")
            yr_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            yr_it.setData(Qt.ItemDataRole.UserRole, yr_num)
            self.table.setItem(row_idx, 4, yr_it)

            # Col 5: Authors
            auth_it = QTableWidgetItem(ref.short_authors)
            auth_it.setToolTip(", ".join(ref.authors))
            self.table.setItem(row_idx, 5, auth_it)

            # Col 6: Title
            title_prefix = "⚠ " if ref.duplicate_of else ""
            title_it = QTableWidgetItem(title_prefix + (ref.title or "(제목 없음)"))
            title_it.setToolTip(ref.title)
            if ref.read_status == "must_read" or ref.starred:
                f = title_it.font()
                f.setBold(True)
                title_it.setFont(f)
            self.table.setItem(row_idx, 6, title_it)

            # Col 7: Venue
            venue_it = QTableWidgetItem(ref.venue or "-")
            venue_it.setToolTip(ref.venue)
            self.table.setItem(row_idx, 7, venue_it)

            # Col 8: Cite key (stores ref.id in UserRole!)
            key_it = QTableWidgetItem(ref.cite_key)
            key_it.setData(Qt.ItemDataRole.UserRole, ref.id)
            key_it.setForeground(QColor("#475569"))
            self.table.setItem(row_idx, 8, key_it)

            # Col 9: Read status
            rs_it = QTableWidgetItem(READ_STATUS_LABELS.get(ref.read_status, "읽지 않음"))
            rs_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row_idx, 9, rs_it)

        self.table.setSortingEnabled(was_sorting)
        if selected_row >= 0:
            self.table.selectRow(selected_row)

    # ---- Table Interactions ----
    def _ref_id_at_row(self, row: int) -> str:
        it = self.table.item(row, 8)
        return str(it.data(Qt.ItemDataRole.UserRole) or "") if it else ""

    def _on_selection_changed(self) -> None:
        row = self.table.currentRow()
        ref_id = self._ref_id_at_row(row)
        if ref_id and ref_id in self.ref_map:
            self.selected_ref_id = ref_id
            self._populate_inspector(self.ref_map[ref_id])

    def _on_cell_clicked(self, row: int, col: int) -> None:
        if col == 0:
            ref_id = self._ref_id_at_row(row)
            ref = self.ref_map.get(ref_id)
            if ref:
                ref.starred = not ref.starred
                self.reference_updated.emit(ref)
                self.update_single_reference(ref)

    def _on_cell_double_clicked(self, row: int, _col: int) -> None:
        ref_id = self._ref_id_at_row(row)
        if ref_id:
            self.open_reader_requested.emit(ref_id)

    def _open_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        self.table.selectRow(row)
        ref = self.ref_map.get(self._ref_id_at_row(row))
        if not ref:
            return

        menu = QMenu(self)
        act_open = QAction("스마트 리더로 열기 (요약 · 하이라이트)", self)
        act_open.triggered.connect(lambda: self.open_reader_requested.emit(ref.id))
        menu.addAction(act_open)

        act_dl = QAction("PDF 자동 다운로드", self)
        act_dl.triggered.connect(lambda: self.download_single_requested.emit(ref.id))
        menu.addAction(act_dl)

        act_attach = QAction("로컬 PDF 파일 연결...", self)
        act_attach.triggered.connect(self._attach_pdf_dialog)
        menu.addAction(act_attach)

        act_web = QAction("브라우저에서 논문 찾기 (DOI / Google Scholar)", self)
        act_web.triggered.connect(self._open_selected_in_browser)
        menu.addAction(act_web)

        menu.addSeparator()
        act_enrich = QAction("메타데이터 자동 보완 (Crossref · OpenAlex)", self)
        act_enrich.triggered.connect(lambda: self.enrich_requested.emit([ref.id]))
        menu.addAction(act_enrich)

        act_grp = QAction("EndNote 그룹에 추가...", self)
        act_grp.triggered.connect(self._create_group_for_selected)
        menu.addAction(act_grp)

        copy_menu = menu.addMenu("인용 복사")
        for st in ("LaTeX", "APA", "IEEE", "ACM", "BibTeX"):
            a = QAction(st, self)
            a.triggered.connect(lambda _c=False, s=st, r=ref: QApplication.clipboard().setText(format_citation(r, s)))
            copy_menu.addAction(a)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ---- Inspector ----
    def _set_inspector_enabled(self, enabled: bool) -> None:
        for w in (
            self.btn_open_reader, self.btn_dl_one, self.btn_attach_pdf,
            self.btn_enrich_one, self.btn_web_open, self.insp_tabs,
        ):
            w.setEnabled(enabled)
        if not enabled:
            self.insp_title.setText("논문을 선택하세요")
            self.insp_meta.setText("")
            self.insp_issues.hide()
            self.cite_context_browser.clear()
            self.abs_browser.clear()
            self.notes_edit.clear()
            self.citation_preview.clear()
            self.bib_editor.clear()

    def _populate_inspector(self, ref: ReferenceEntry) -> None:
        self._suppress_inspector = True
        try:
            self._set_inspector_enabled(True)
            self.insp_title.setText(ref.title or f"({ref.cite_key})")
            meta_parts = [
                f"저자: {', '.join(ref.authors) or '미상'}",
                f"연도/출처: {ref.year or '미상'} · {ref.venue or '-'} · Key: {ref.cite_key}",
                f"PDF: {PDF_STATUS_LABELS.get(ref.pdf_status, ref.pdf_status)}"
                + (f" ({ref.pdf_source})" if ref.pdf_source else ""),
            ]
            if ref.doi:
                meta_parts.append(f"DOI: {ref.doi}")
            if ref.arxiv_id:
                meta_parts.append(f"arXiv: {ref.arxiv_id}")
            self.insp_meta.setText("\n".join(meta_parts))

            if ref.quality_issues:
                self.insp_issues.setText("점검 항목: " + " · ".join(ref.quality_issues))
                self.insp_issues.show()
            else:
                self.insp_issues.hide()

            self.btn_open_reader.setText(
                " 스마트 리더 열기" if ref.has_pdf else " PDF 받고 리더 열기"
            )

            s_idx = max(0, self.status_combo.findData(ref.read_status))
            self.status_combo.setCurrentIndex(s_idx)
            r_idx = max(0, self.rating_combo.findData(ref.rating))
            self.rating_combo.setCurrentIndex(r_idx)
            self.tags_edit.setText(", ".join(dict.fromkeys(ref.groups + ref.tags)))
            self.notes_edit.setPlainText(ref.user_notes)

            # Manuscript citation contexts HTML
            if ref.citations:
                blocks = []
                for idx, c in enumerate(ref.citations, 1):
                    blocks.append(
                        f"<div style='margin-bottom:8px; padding:6px 8px; background:#ffffff; "
                        f"border-left:3px solid #2563eb; border-radius:4px;'>"
                        f"<div style='color:#1d4ed8; font-weight:600; font-size:11px;'>"
                        f"#{idx} {c.file_path}:{c.line_no} · {c.section} (\\{c.command})</div>"
                        f"<div style='color:#334155; margin-top:3px;'>{c.snippet}</div></div>"
                    )
                self.cite_context_browser.setHtml("".join(blocks))
            else:
                self.cite_context_browser.setHtml(
                    "<span style='color:#64748b;'>현재 LaTeX 본문(.tex)에서 직접 인용되지 않은 항목입니다.</span>"
                )

            self.abs_browser.setPlainText(ref.abstract or "(초록 없음 — '정보 보완' 버튼으로 자동 가져오기를 시도할 수 있습니다.)")
            self.bib_editor.setPlainText(ref.raw_bibtex or format_clean_bibtex(ref))
            self._update_citation_preview()
        finally:
            self._suppress_inspector = False

    def _save_inspector_quick_fields(self) -> None:
        if self._suppress_inspector or not self.selected_ref_id:
            return
        ref = self.ref_map.get(self.selected_ref_id)
        if not ref:
            return
        ref.read_status = str(self.status_combo.currentData() or "unread")
        ref.rating = int(self.rating_combo.currentData() or 0)
        tokens = [t.strip() for t in self.tags_edit.text().split(",") if t.strip()]
        ref.tags = tokens
        ref.user_notes = self.notes_edit.toPlainText().strip()
        self.reference_updated.emit(ref)
        self.update_single_reference(ref)

    def _update_citation_preview(self) -> None:
        ref = self.ref_map.get(self.selected_ref_id)
        if not ref:
            return
        style = str(self.style_combo.currentData() or "APA")
        self.citation_preview.setPlainText(format_citation(ref, style))

    def _copy_formatted_citation(self) -> None:
        QApplication.clipboard().setText(self.citation_preview.toPlainText())

    def _normalize_selected_bibtex(self) -> None:
        ref = self.ref_map.get(self.selected_ref_id)
        if ref:
            self.bib_editor.setPlainText(format_clean_bibtex(ref, include_abstract=bool(ref.abstract)))

    def _apply_bibtex_edit(self) -> None:
        ref = self.ref_map.get(self.selected_ref_id)
        if not ref:
            return
        raw = self.bib_editor.toPlainText().strip()
        parsed = parse_bibtex_text(raw, project_id=ref.project_id, source_bib=ref.source_bib)
        if not parsed:
            QMessageBox.warning(self, "BibTeX 문법 오류", "유효한 BibTeX 형식으로 수정해 주세요.")
            return
        updated = parsed[0]
        ref.cite_key = updated.cite_key
        ref.entry_type = updated.entry_type
        ref.title = updated.title
        ref.authors = updated.authors
        ref.year = updated.year
        ref.venue = updated.venue
        ref.volume = updated.volume
        ref.number = updated.number
        ref.pages = updated.pages
        ref.doi = updated.doi
        ref.arxiv_id = updated.arxiv_id
        ref.url = updated.url
        ref.abstract = updated.abstract or ref.abstract
        ref.raw_fields = updated.raw_fields
        ref.raw_bibtex = raw
        ref.quality_issues = updated.quality_issues
        self.reference_updated.emit(ref)
        self.update_single_reference(ref)

    # ---- Trigger Actions ----
    def _open_selected_in_reader(self) -> None:
        if self.selected_ref_id:
            self.open_reader_requested.emit(self.selected_ref_id)

    def _download_selected(self) -> None:
        if self.selected_ref_id:
            self.download_single_requested.emit(self.selected_ref_id)

    def _enrich_selected(self) -> None:
        if self.selected_ref_id:
            self.enrich_requested.emit([self.selected_ref_id])

    def _open_selected_in_browser(self) -> None:
        self._open_selected_web("doi")

    def _open_selected_web(self, mode: str) -> None:
        import urllib.parse
        ref = self.ref_map.get(self.selected_ref_id)
        if not ref:
            return
        if mode == "scholar_pdf":
            url = scholar_search_url(ref, pdf_hint=True)
        elif mode == "scholar":
            url = scholar_search_url(ref, pdf_hint=False)
        elif mode == "s2":
            url = "https://www.semanticscholar.org/search?q=" + urllib.parse.quote(ref.title or ref.doi or ref.cite_key)
        else:
            url = ref.oa_browser_url or (f"https://doi.org/{ref.doi}" if ref.doi else (ref.url or scholar_search_url(ref)))
        webbrowser.open(url)

    def _open_all_browser_oa_links(self) -> None:
        targets = [r for r in self._filtered_references() if not r.has_pdf and r.oa_browser_url][:8]
        if not targets:
            QMessageBox.information(
                self,
                "브라우저 OA 링크 없음",
                "먼저 'PDF 일괄 다운'을 실행하면 출판사 브라우저 확인이 필요한 OA 링크가 자동 수집됩니다.",
            )
            return
        for r in targets:
            webbrowser.open(r.oa_browser_url)
        QMessageBox.information(
            self,
            f"브라우저 OA {len(targets)}건 열림",
            "브라우저에서 PDF 저장이 완료되면 '로컬 PDF 자동매칭 → Downloads 폴더 스캔'을 클릭해 한 번에 연결하세요!",
        )

    def _pick_folder_to_auto_match(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "PDF가 들어있는 폴더 선택", str(Path.home() / "Downloads"))
        if folder:
            self.auto_match_folder_requested.emit(folder)

    def _attach_pdf_dialog(self) -> None:
        if not self.selected_ref_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "로컬 PDF 선택", "", "PDF Files (*.pdf)")
        if path:
            self.attach_pdf_requested.emit(self.selected_ref_id, path)

    def _trigger_batch_download(self) -> None:
        missing = [r.id for r in self._filtered_references() if not r.has_pdf]
        if not missing:
            QMessageBox.information(self, "완료", "현재 목록의 모든 논문에 PDF가 이미 연결되어 있습니다.")
            return
        self.download_batch_requested.emit(missing)

    def _trigger_enrich_missing(self) -> None:
        targets = [r.id for r in self._filtered_references() if r.quality_issues]
        if not targets:
            QMessageBox.information(self, "완료", "보완이 필요한 메타데이터 누락 항목이 없습니다.")
            return
        self.enrich_requested.emit(targets)

    def _create_group_for_selected(self) -> None:
        ref = self.ref_map.get(self.selected_ref_id)
        if not ref:
            QMessageBox.information(self, "선택 필요", "먼저 그룹에 넣을 논문을 선택하세요.")
            return
        name, ok = QInputDialog.getText(self, "EndNote 그룹 추가", "그룹 이름 (예: Baseline 비교, 필독 방법론):")
        if ok and name.strip():
            g = name.strip()
            if g not in ref.groups:
                ref.groups.append(g)
                self.reference_updated.emit(ref)
                self.update_single_reference(ref)

    # ---- Drag & Drop PDF onto Library ----
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.isLocalFile() and u.toLocalFile().lower().endswith(".pdf"):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls() and self.selected_ref_id:
            for u in event.mimeData().urls():
                local = u.toLocalFile()
                if local.lower().endswith(".pdf") and Path(local).is_file():
                    self.attach_pdf_requested.emit(self.selected_ref_id, local)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)
