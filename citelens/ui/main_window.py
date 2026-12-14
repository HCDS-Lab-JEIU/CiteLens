"""CiteLens MainWindow: coordinates LaTeX project scanning, EndNote library, OA downloads, and Smart Reader."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from citelens import APP_NAME, APP_SUBTITLE, APP_VERSION, ROOT_DIR
from citelens.core.analyzer import (
    AIConfig,
    detect_codex_executable,
    export_analysis_markdown,
    resolve_effective_backend,
)
from citelens.core.bibtex import audit_references
from citelens.core.downloader import DownloadResult
from citelens.core.latex_scanner import discover_sibling_latex_projects
from citelens.core.storage import CiteLensStore
from citelens.models import (
    ChatMessage,
    HighlightSpan,
    PaperAnalysis,
    ProjectInfo,
    ReferenceEntry,
)
from citelens.ui.dialogs import (
    AISettingsDialog,
    AddReferenceDialog,
    ExportBibTeXDialog,
    HighlightNoteDialog,
)
from citelens.ui.library_view import LibraryView
from citelens.ui.pdf_viewer import SmartPDFViewer
from citelens.ui.reader_panel import SmartReaderPanel
from citelens.ui.theme import APP_STYLESHEET, make_icon
from citelens.ui.workers import (
    AnalyzePaperWorker,
    AskQuestionWorker,
    BatchDownloadWorker,
    EnrichWorker,
    FetchIdentifierWorker,
    LocalPDFMatchWorker,
    ProjectScanWorker,
    SingleDownloadWorker,
)


class MainWindow(QMainWindow):
    def __init__(self, store: CiteLensStore | None = None):
        super().__init__()
        self.store = store or CiteLensStore()
        self.current_project: ProjectInfo | None = None
        self.references: list[ReferenceEntry] = []
        self.ref_map: dict[str, ReferenceEntry] = {}
        self.active_reader_ref_id: str = ""
        self._open_reader_after_download: str = ""
        self._workers: list = []

        self.ai_config = AIConfig.from_dict(self.store.get_setting("ai_config"))
        self.unpaywall_email = str(self.store.get_setting("unpaywall_email", "citelens-oss@hcds-lab.org"))
        self.proxy_prefix = str(self.store.get_setting("proxy_prefix", ""))

        self.setWindowTitle(f"{APP_NAME} — {APP_SUBTITLE}")
        self.setWindowIcon(make_icon("logo"))
        self.resize(1460, 880)
        self.setAcceptDrops(True)
        self.setStyleSheet(APP_STYLESHEET)

        self._build_ui()
        self._setup_shortcuts()
        self._populate_project_combo()
        self._update_ai_status_pill()

        # Restore last opened project, or open bundled public example on first run
        last_path = self.store.get_setting("last_project_path", "")
        example_dir = ROOT_DIR / "examples" / "Neural-Rendering-Survey"
        if last_path and Path(last_path).is_dir():
            self.open_project_folder(last_path)
        elif example_dir.is_dir() and not self.store.list_projects():
            self.open_project_folder(str(example_dir))

    # ---- UI Construction ----
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("centralRoot")
        self.setCentralWidget(central)
        main_h = QHBoxLayout(central)
        main_h.setContentsMargins(0, 0, 0, 0)
        main_h.setSpacing(0)

        # ---- Left Activity Rail ----
        rail = QWidget()
        rail.setObjectName("activityRail")
        rail.setFixedWidth(74)
        rl = QVBoxLayout(rail)
        rl.setContentsMargins(0, 12, 0, 12)
        rl.setSpacing(4)

        logo_btn = QPushButton(make_icon("logo"), "")
        logo_btn.setStyleSheet("background:transparent; border:none; padding:4px;")
        logo_btn.setIconSize(logo_btn.iconSize() * 1.6)
        logo_btn.setToolTip(f"{APP_NAME} v{APP_VERSION}")
        rl.addWidget(logo_btn)
        rl.addSpacing(10)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)

        def make_rail_btn(icon_name: str, label: str, checkable: bool = True) -> QToolButton:
            b = QToolButton()
            b.setObjectName("railBtn")
            b.setIcon(make_icon(icon_name, "#cbd5e1"))
            b.setIconSize(QSize(22, 22))
            b.setText(label)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setCheckable(checkable)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            return b

        self.btn_nav_lib = make_rail_btn("library", "라이브러리", True)
        self.btn_nav_lib.setChecked(True)
        self.btn_nav_lib.clicked.connect(lambda: self.switch_mode(0))

        self.btn_nav_reader = make_rail_btn("reader", "스마트리더", True)
        self.btn_nav_reader.clicked.connect(lambda: self.switch_mode(1))

        self.nav_group.addButton(self.btn_nav_lib, 0)
        self.nav_group.addButton(self.btn_nav_reader, 1)
        rl.addWidget(self.btn_nav_lib)
        rl.addWidget(self.btn_nav_reader)
        rl.addStretch(1)

        btn_nav_settings = make_rail_btn("settings", "설정", False)
        btn_nav_settings.clicked.connect(self.open_settings_dialog)
        rl.addWidget(btn_nav_settings)

        main_h.addWidget(rail)

        # ---- Right Column: Top Project Bar + Stacked Views ----
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        main_h.addLayout(right_col, 1)

        top_bar = QWidget()
        top_bar.setObjectName("topBar")
        top_bar.setFixedHeight(52)
        tl = QHBoxLayout(top_bar)
        tl.setContentsMargins(14, 6, 14, 6)
        tl.setSpacing(8)

        brand_lbl = QLabel(APP_NAME)
        brand_lbl.setObjectName("brandTitle")
        tl.addWidget(brand_lbl)

        tl.addSpacing(8)
        proj_lbl = QLabel("LaTeX 논문 프로젝트:")
        proj_lbl.setObjectName("mutedLabel")
        tl.addWidget(proj_lbl)

        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(290)
        self.project_combo.activated.connect(self._on_project_combo_selected)
        tl.addWidget(self.project_combo)

        btn_open_folder = QPushButton(make_icon("folder", "#1e293b"), " 폴더 열기")
        btn_open_folder.setToolTip("작업 중인 LaTeX 논문 폴더를 열어 .bib와 .tex 인용을 자동 취합합니다 (Ctrl+O)")
        btn_open_folder.clicked.connect(self.prompt_open_folder)
        tl.addWidget(btn_open_folder)

        btn_rescan = QPushButton(make_icon("refresh", "#1e293b"), " 다시 스캔")
        btn_rescan.setToolTip(".bib 및 .tex 변경사항을 다시 불러옵니다 (F5)")
        btn_rescan.clicked.connect(self.rescan_current_project)
        tl.addWidget(btn_rescan)

        tl.addStretch(1)

        self.ai_badge_btn = QPushButton(make_icon("sparkle", "#6d28d9"), " AI 설정")
        self.ai_badge_btn.setStyleSheet(
            "QPushButton { background:#f5f3ff; color:#5b21b6; border:1px solid #ddd6fe; "
            "border-radius:14px; padding:4px 12px; font-size:12px; font-weight:600; }"
            "QPushButton:hover { background:#ede9fe; }"
        )
        self.ai_badge_btn.clicked.connect(self.open_settings_dialog)
        tl.addWidget(self.ai_badge_btn)

        right_col.addWidget(top_bar)

        # ---- Stacked Content: 0 = LibraryView, 1 = Smart Reader (PDF + Grounded Panel) ----
        self.stack = QStackedWidget()
        right_col.addWidget(self.stack, 1)

        self.library_view = LibraryView()
        self.library_view.open_reader_requested.connect(self.open_in_reader)
        self.library_view.download_single_requested.connect(self.download_single_pdf)
        self.library_view.download_batch_requested.connect(self.download_batch_pdfs)
        self.library_view.enrich_requested.connect(self.enrich_references)
        self.library_view.attach_pdf_requested.connect(self.attach_local_pdf)
        self.library_view.auto_match_folder_requested.connect(self.auto_match_local_pdfs)
        self.library_view.reference_updated.connect(self._on_reference_updated)
        self.library_view.add_reference_requested.connect(self.open_add_reference_dialog)
        self.library_view.export_bibtex_requested.connect(self.open_export_bibtex_dialog)
        self.library_view.rescan_requested.connect(self.rescan_current_project)
        self.stack.addWidget(self.library_view)

        # Mode 1: Smart Reader Workspace
        reader_split = QSplitter(Qt.Orientation.Horizontal)
        self.pdf_viewer = SmartPDFViewer()
        self.reader_panel = SmartReaderPanel()

        self.pdf_viewer.back_to_library_requested.connect(lambda: self.switch_mode(0))
        self.pdf_viewer.highlight_clicked.connect(self._on_pdf_highlight_clicked)
        self.pdf_viewer.manual_highlight_requested.connect(self._on_manual_highlight_requested)
        self.pdf_viewer.page_changed.connect(self._on_reader_page_changed)

        self.reader_panel.analyze_requested.connect(self.run_paper_analysis)
        self.reader_panel.jump_highlight_requested.connect(self.pdf_viewer.focus_highlight)
        self.reader_panel.jump_temp_citation_requested.connect(self.pdf_viewer.flash_temp_citation)
        self.reader_panel.delete_highlight_requested.connect(self._delete_highlight)
        self.reader_panel.ask_question_requested.connect(self.ask_paper_question)
        self.reader_panel.export_markdown_requested.connect(self.export_current_markdown)
        self.reader_panel.export_annotated_pdf_requested.connect(self.export_current_annotated_pdf)

        reader_split.addWidget(self.pdf_viewer)
        reader_split.addWidget(self.reader_panel)
        reader_split.setSizes([860, 540])
        self.stack.addWidget(reader_split)

        # ---- Status Bar ----
        sb = QStatusBar()
        self.setStatusBar(sb)
        self.status_msg = QLabel("준비됨 · LaTeX 논문 폴더를 열거나 드래그하세요.")
        sb.addWidget(self.status_msg, 1)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, self.prompt_open_folder)
        QShortcut(QKeySequence("Ctrl+1"), self, lambda: self.switch_mode(0))
        QShortcut(QKeySequence("Ctrl+2"), self, lambda: self.switch_mode(1))
        QShortcut(QKeySequence("Ctrl+,"), self, self.open_settings_dialog)
        QShortcut(QKeySequence("F5"), self, self.rescan_current_project)
        QShortcut(QKeySequence("Ctrl+F"), self, self._focus_active_search)

    def _focus_active_search(self) -> None:
        if self.stack.currentIndex() == 0:
            self.library_view.focus_search()
        else:
            self.pdf_viewer.toggle_find_bar()

    def switch_mode(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.btn_nav_lib.setChecked(index == 0)
        self.btn_nav_reader.setChecked(index == 1)

    def _track_worker(self, w) -> None:
        self._workers.append(w)
        w.finished.connect(lambda: self._workers.remove(w) if w in self._workers else None)

    def _update_ai_status_pill(self) -> None:
        eff_b, mod_lbl, eff_lbl = resolve_effective_backend(self.ai_config)
        if eff_b == "local":
            short_lbl = "AI: 오프라인 규칙기반"
            tip = "현재 AI(LLM) 대신 오프라인 규칙기반 추출기가 설정되어 있습니다. 클릭하여 Codex/OpenAI/Gemini 등을 설정하세요."
        else:
            short_mod = mod_lbl if len(mod_lbl) <= 22 else mod_lbl[:19] + "..."
            short_lbl = f"AI: {eff_b.upper()} · {short_mod} ({eff_lbl})"
            tip = f"활성 엔진: {eff_b.upper()}\n모델: {mod_lbl}\n추론 레벨: {eff_lbl}\n(클릭하여 변경)"
        self.ai_badge_btn.setText(f" {short_lbl}")
        self.ai_badge_btn.setToolTip(tip)
        self.reader_panel.set_ai_button_tooltip(tip)

    # ---- Project Discovery & Scanning ----
    def _populate_project_combo(self) -> None:
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        seen_paths: set[str] = set()

        # Saved projects first
        for proj in self.store.list_projects():
            norm = str(Path(proj.root_path).resolve()).lower()
            if Path(proj.root_path).is_dir() and norm not in seen_paths:
                seen_paths.add(norm)
                self.project_combo.addItem(f"📁 {proj.name}  (최근)", proj.root_path)

        # Bundled public example project
        example_dir = ROOT_DIR / "examples" / "Neural-Rendering-Survey"
        if example_dir.is_dir():
            norm = str(example_dir.resolve()).lower()
            if norm not in seen_paths:
                seen_paths.add(norm)
                self.project_combo.addItem(f"📘 {example_dir.name}  (공개 예제)", str(example_dir))

        # Auto-discover sibling LaTeX paper folders in workspace parent dir
        for sibling in discover_sibling_latex_projects(ROOT_DIR.parent):
            norm = str(sibling.resolve()).lower()
            if norm not in seen_paths:
                seen_paths.add(norm)
                self.project_combo.addItem(f"📄 {sibling.name}  (워크스페이스 감지)", str(sibling))

        if self.project_combo.count() == 0:
            self.project_combo.addItem("LaTeX 논문 폴더를 선택하세요...", "")

        if self.current_project:
            cur_norm = str(Path(self.current_project.root_path).resolve()).lower()
            for i in range(self.project_combo.count()):
                p = self.project_combo.itemData(i)
                if p and str(Path(p).resolve()).lower() == cur_norm:
                    self.project_combo.setCurrentIndex(i)
                    break
        self.project_combo.blockSignals(False)

    def _on_project_combo_selected(self, idx: int) -> None:
        folder = self.project_combo.itemData(idx)
        if folder:
            self.open_project_folder(str(folder))

    def prompt_open_folder(self) -> None:
        start_dir = str(ROOT_DIR.parent)
        folder = QFileDialog.getExistingDirectory(self, "LaTeX 논문 프로젝트 폴더 선택", start_dir)
        if folder:
            self.open_project_folder(folder)

    def rescan_current_project(self) -> None:
        if self.current_project:
            self.open_project_folder(self.current_project.root_path)

    def open_project_folder(self, folder_path: str) -> None:
        self.status_msg.setText(f"스캔 중: {folder_path} (.bib 및 .tex 인용 분석)...")
        worker = ProjectScanWorker(folder_path)
        self._track_worker(worker)
        worker.finished_ok.connect(self._on_project_scanned)
        worker.failed.connect(lambda err: QMessageBox.warning(self, "프로젝트 열기 실패", err))
        worker.start()

    def _on_project_scanned(self, project: ProjectInfo, scanned_refs: list[ReferenceEntry]) -> None:
        merged = self.store.merge_scanned_project(project, scanned_refs)
        audit_references(merged)
        self.current_project = project
        self.references = merged
        self.ref_map = {r.id: r for r in merged}
        self.store.set_setting("last_project_path", project.root_path)

        self._populate_project_combo()
        self.library_view.set_data(project, merged)
        cited = sum(1 for r in merged if r.cited_count > 0)
        pdfs = sum(1 for r in merged if r.has_pdf)
        self.status_msg.setText(
            f"로드 완료: {project.name} · 레퍼런스 {len(merged)}편 (본문 인용 {cited}편 · PDF {pdfs}편)"
        )

    # ---- Reference Updates, Adding, Export ----
    def _on_reference_updated(self, ref: ReferenceEntry) -> None:
        self.store.save_reference(ref)
        self.ref_map[ref.id] = ref

    def open_add_reference_dialog(self) -> None:
        if not self.current_project:
            QMessageBox.information(self, "프로젝트 필요", "먼저 LaTeX 논문 프로젝트를 열어주세요.")
            return
        dlg = AddReferenceDialog(self.current_project.id, self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        if dlg.mode == "bibtex":
            for entry in dlg.parsed_entries:
                self.store.save_reference(entry)
                self.references.append(entry)
                self.ref_map[entry.id] = entry
            audit_references(self.references)
            self.library_view.set_data(self.current_project, self.references)
            self.status_msg.setText(f"BibTeX 항목 {len(dlg.parsed_entries)}건을 추가했습니다.")
        else:
            self.status_msg.setText(f"서지 정보 조회 중: {dlg.identifier_value} ...")
            w = FetchIdentifierWorker(dlg.identifier_value, self.current_project.id)
            self._track_worker(w)
            w.finished_ok.connect(self._on_fetched_identifier)
            w.failed.connect(lambda err: QMessageBox.warning(self, "가져오기 실패", err))
            w.start()

    def _on_fetched_identifier(self, ref: ReferenceEntry) -> None:
        self.store.save_reference(ref)
        self.references.append(ref)
        self.ref_map[ref.id] = ref
        audit_references(self.references)
        self.library_view.set_data(self.current_project, self.references)
        self.library_view.select_reference(ref.id)
        self.status_msg.setText(f"추가됨: {ref.title} ({ref.cite_key})")

    def open_export_bibtex_dialog(self) -> None:
        if not self.references:
            QMessageBox.information(self, "항목 없음", "내보낼 레퍼런스가 없습니다.")
            return
        name = self.current_project.name if self.current_project else "library"
        ExportBibTeXDialog(self.references, name, self).exec()

    # ---- PDF Downloading & Attaching ----
    def download_single_pdf(self, ref_id: str) -> None:
        ref = self.ref_map.get(ref_id)
        if not ref or not self.current_project:
            return
        ref.pdf_status = "downloading"
        self.library_view.update_single_reference(ref)
        dest_dir = self.store.project_pdf_dir(self.current_project.id)

        w = SingleDownloadWorker(ref, dest_dir, email=self.unpaywall_email, proxy_prefix=self.proxy_prefix)
        self._track_worker(w)
        w.status_changed.connect(self.status_msg.setText)
        w.finished_item.connect(self._on_single_download_finished)
        w.start()

    def _on_single_download_finished(self, ref_id: str, res: DownloadResult) -> None:
        ref = self.ref_map.get(ref_id)
        if not ref:
            return
        if res.success:
            ref.pdf_path = res.pdf_path
            ref.pdf_status = "downloaded"
            ref.pdf_source = res.source
            ref.oa_browser_url = ""
            self.status_msg.setText(f"PDF 저장 완료 ({res.source}): {ref.cite_key}")
        else:
            ref.pdf_status = res.status
            if res.oa_browser_url:
                ref.oa_browser_url = res.oa_browser_url
            self.status_msg.setText(f"[{ref.cite_key}] {res.message}")
        self.store.save_reference(ref)
        self.library_view.update_single_reference(ref)

        if self._open_reader_after_download == ref_id:
            self._open_reader_after_download = ""
            if res.success:
                self.open_in_reader(ref_id)
            else:
                ans = QMessageBox.question(
                    self,
                    "자동 다운로드 불가",
                    f"{res.message}\n\n로컬에 받아둔 PDF 파일을 지금 직접 연결하시겠습니까?",
                )
                if ans == QMessageBox.StandardButton.Yes:
                    path, _ = QFileDialog.getOpenFileName(self, "로컬 PDF 선택", "", "PDF Files (*.pdf)")
                    if path:
                        self.attach_local_pdf(ref_id, path)
                        self.open_in_reader(ref_id)

    def download_batch_pdfs(self, ref_ids: list[str]) -> None:
        if not self.current_project:
            return
        targets = [self.ref_map[i] for i in ref_ids if i in self.ref_map]
        if not targets:
            return
        dest_dir = self.store.project_pdf_dir(self.current_project.id)
        w = BatchDownloadWorker(
            targets, dest_dir, email=self.unpaywall_email, max_workers=2, proxy_prefix=self.proxy_prefix
        )
        self._track_worker(w)
        self.library_view.show_progress(f"PDF 일괄 다운로드 시작 (0/{len(targets)})...", 0, len(targets), w.cancel)

        def on_item(done: int, total: int, rid: str, res: DownloadResult) -> None:
            ref = self.ref_map.get(rid)
            if ref:
                if res.success:
                    ref.pdf_path = res.pdf_path
                    ref.pdf_status = "downloaded"
                    ref.pdf_source = res.source
                    ref.oa_browser_url = ""
                else:
                    ref.pdf_status = res.status
                    if res.oa_browser_url:
                        ref.oa_browser_url = res.oa_browser_url
                self.store.save_reference(ref)
                self.library_view.update_single_reference(ref)
            self.library_view.show_progress(f"PDF 일괄 다운로드 중 ({done}/{total})...", done, total, w.cancel)

        def on_done(ok: int, fail: int) -> None:
            self.library_view.hide_progress()
            self.status_msg.setText(f"일괄 다운로드 완료 · 성공 {ok}편 / 수동·유료 {fail}편")

        w.status_changed.connect(self.status_msg.setText)
        w.item_done.connect(on_item)
        w.finished_all.connect(on_done)
        w.start()

    def enrich_references(self, ref_ids: list[str]) -> None:
        targets = [self.ref_map[i] for i in ref_ids if i in self.ref_map]
        if not targets:
            return
        w = EnrichWorker(targets)
        self._track_worker(w)
        self.library_view.show_progress(f"메타데이터 자동 정리 중 (0/{len(targets)})...", 0, len(targets), w.cancel)

        def on_item(done: int, total: int, ref: ReferenceEntry, fields: list[str]) -> None:
            self.store.save_reference(ref)
            self.library_view.update_single_reference(ref)
            self.library_view.show_progress(
                f"메타데이터 보완 ({done}/{total}) · {ref.cite_key}" + (f" (+{','.join(fields)})" if fields else ""),
                done, total, w.cancel,
            )

        def on_done(enriched_cnt: int) -> None:
            self.library_view.hide_progress()
            audit_references(self.references)
            self.library_view.set_data(self.current_project, self.references)
            self.status_msg.setText(f"메타데이터 자동 정리 완료 · {enriched_cnt}편 정보 보완됨")

        w.item_done.connect(on_item)
        w.finished_all.connect(on_done)
        w.start()

    def auto_match_local_pdfs(self, folder_path: str) -> None:
        if not self.current_project or not self.references:
            QMessageBox.information(self, "프로젝트 필요", "먼저 LaTeX 논문 프로젝트를 열어주세요.")
            return
        if not Path(folder_path).is_dir():
            QMessageBox.warning(self, "폴더 없음", f"폴더를 찾을 수 없습니다:\n{folder_path}")
            return
        self.status_msg.setText(f"로컬 PDF 자동 매칭 스캔 중: {folder_path} ...")
        w = LocalPDFMatchWorker(folder_path, self.references)
        self._track_worker(w)
        w.finished_ok.connect(lambda matches: self._on_local_pdfs_matched(folder_path, matches))
        w.failed.connect(lambda err: QMessageBox.warning(self, "매칭 실패", err))
        w.start()

    def _on_local_pdfs_matched(self, folder_path: str, matches: list) -> None:
        if not matches:
            self.status_msg.setText(f"자동 매칭 결과 없음: {folder_path}")
            QMessageBox.information(
                self,
                "매칭된 PDF 없음",
                f"폴더에서 미보유 레퍼런스와 일치하는 PDF를 찾지 못했습니다:\n{folder_path}",
            )
            return
        lines = [f"• {ref.cite_key}  ←  {pdf.name}  ({reason})" for ref, pdf, reason in matches[:15]]
        if len(matches) > 15:
            lines.append(f"... 외 {len(matches) - 15}건")
        ans = QMessageBox.question(
            self,
            f"로컬 PDF {len(matches)}건 자동 매칭됨",
            "아래 PDF들을 해당하는 레퍼런스에 자동 연결할까요?\n\n" + "\n".join(lines),
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        for ref, pdf, _ in matches:
            self.attach_local_pdf(ref.id, str(pdf))
        self.status_msg.setText(f"로컬 PDF {len(matches)}건을 레퍼런스에 자동 연결했습니다!")

    def attach_local_pdf(self, ref_id: str, source_pdf_path: str) -> None:
        ref = self.ref_map.get(ref_id)
        if not ref or not self.current_project:
            return
        src = Path(source_pdf_path)
        if not src.is_file():
            return
        # Copy into CiteLens managed cache so moving/deleting original doesn't break the link
        dest_dir = self.store.project_pdf_dir(self.current_project.id)
        safe_name = f"{ref.year or 'nd'}_{ref.cite_key}_local.pdf"
        dest = dest_dir / safe_name
        try:
            if src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            ref.pdf_path = str(dest)
        except OSError:
            ref.pdf_path = str(src)
        ref.pdf_status = "attached"
        ref.pdf_source = "Local PDF"
        self.store.save_reference(ref)
        self.library_view.update_single_reference(ref)
        self.status_msg.setText(f"로컬 PDF 연결 완료: {ref.cite_key}")

    # ---- Smart Reader ----
    def open_in_reader(self, ref_id: str) -> None:
        ref = self.ref_map.get(ref_id)
        if not ref:
            return
        if not ref.has_pdf:
            box = QMessageBox(self)
            box.setWindowTitle("PDF 없음")
            box.setText(f"'{ref.title or ref.cite_key}' 논문의 PDF가 아직 없습니다.")
            box.setInformativeText("오픈액세스 PDF 자동 다운로드를 시도하거나, 컴퓨터의 PDF 파일을 연결할 수 있습니다.")
            btn_dl = box.addButton("자동 다운로드 시도", QMessageBox.ButtonRole.AcceptRole)
            btn_local = box.addButton("로컬 PDF 연결...", QMessageBox.ButtonRole.ActionRole)
            box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() == btn_dl:
                self._open_reader_after_download = ref_id
                self.download_single_pdf(ref_id)
            elif box.clickedButton() == btn_local:
                path, _ = QFileDialog.getOpenFileName(self, "로컬 PDF 선택", "", "PDF Files (*.pdf)")
                if path:
                    self.attach_local_pdf(ref_id, path)
                    self.open_in_reader(ref_id)
            return

        self.active_reader_ref_id = ref_id
        highlights = self.store.list_highlights(ref_id)
        analysis = self.store.get_analysis(ref_id)
        chat = self.store.list_chat(ref_id)

        try:
            self.pdf_viewer.load_pdf(ref.pdf_path, highlights=highlights, start_page=max(1, ref.last_page))
        except Exception as exc:
            QMessageBox.critical(self, "PDF 열기 실패", f"PDF를 열 수 없습니다:\n{exc}")
            return

        if ref.read_status == "unread":
            ref.read_status = "reading"
        if self.pdf_viewer.engine:
            ref.total_pages = self.pdf_viewer.engine.page_count
        self.store.save_reference(ref)
        self.library_view.update_single_reference(ref)

        self.reader_panel.load_paper_state(ref, analysis, highlights, chat, project=self.current_project)
        self.switch_mode(1)
        self.status_msg.setText(f"스마트 리더 열림: {ref.title or ref.cite_key}")

    def _on_reader_page_changed(self, current: int, total: int) -> None:
        ref = self.ref_map.get(self.active_reader_ref_id)
        if ref:
            ref.last_page = current
            ref.total_pages = total
            self.store.save_reference(ref)

    def _on_pdf_highlight_clicked(self, highlight_id: str) -> None:
        self.reader_panel.inspect_highlight(highlight_id, scroll_to_card=True)

    def _on_manual_highlight_requested(self, page: int, quote: str, rects: list) -> None:
        if not self.active_reader_ref_id:
            return
        dlg = HighlightNoteDialog(quote, page, parent=self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        cat, title, note = dlg.values()
        hl = HighlightSpan(
            id=f"uhl_{uuid.uuid4().hex[:10]}",
            ref_id=self.active_reader_ref_id,
            page=page,
            rects=rects,
            category=cat,
            quote=quote,
            summary_title=title,
            derivation_note=note,
            section=f"Page {page}",
            source="user",
            importance=2,
        )
        self.store.save_highlight(hl)
        self._reload_active_reader_highlights(focus_id=hl.id)

    def _delete_highlight(self, hl_id: str) -> None:
        self.store.delete_highlight(hl_id)
        self._reload_active_reader_highlights()

    def _reload_active_reader_highlights(self, focus_id: str = "") -> None:
        ref = self.ref_map.get(self.active_reader_ref_id)
        if not ref:
            return
        hls = self.store.list_highlights(ref.id)
        analysis = self.store.get_analysis(ref.id)
        chat = self.store.list_chat(ref.id)
        self.pdf_viewer.set_highlights(hls)
        self.reader_panel.load_paper_state(ref, analysis, hls, chat, project=self.current_project)
        if focus_id:
            self.pdf_viewer.focus_highlight(focus_id)
            self.reader_panel.inspect_highlight(focus_id, scroll_to_card=False)

    # ---- Grounded Summarization & Must-Read Highlighting ----
    def run_paper_analysis(self, mode: str) -> None:
        ref = self.ref_map.get(self.active_reader_ref_id)
        if not ref or not ref.has_pdf:
            return
        cfg = AIConfig(backend="local") if mode == "local" else self.ai_config
        self.reader_panel.set_busy("PDF 분석 준비 중...")
        w = AnalyzePaperWorker(ref, ref.pdf_path, self.current_project, cfg)
        self._track_worker(w)
        w.status_changed.connect(self.reader_panel.set_busy)
        w.finished_ok.connect(self._on_analysis_finished)
        w.failed.connect(self._on_analysis_failed)
        w.start()

    def _on_analysis_finished(self, ref_id: str, analysis: PaperAnalysis, new_hls: list[HighlightSpan]) -> None:
        self.reader_panel.set_busy("")
        self.store.save_analysis(analysis)
        self.store.replace_auto_highlights(ref_id, new_hls)

        ref = self.ref_map.get(ref_id)
        if ref:
            ref.summary_status = "local" if analysis.backend == "local" else "ai"
            if analysis.reading_priority == "필독" and ref.read_status != "read":
                ref.read_status = "must_read"
            self.store.save_reference(ref)
            self.library_view.update_single_reference(ref)

        if ref_id == self.active_reader_ref_id:
            all_hls = self.store.list_highlights(ref_id)
            chat = self.store.list_chat(ref_id)
            self.pdf_viewer.set_highlights(all_hls)
            self.reader_panel.load_paper_state(ref, analysis, all_hls, chat, project=self.current_project)
            if new_hls:
                self.pdf_viewer.focus_highlight(new_hls[0].id)
                self.reader_panel.inspect_highlight(new_hls[0].id, scroll_to_card=False)
        self.status_msg.setText(
            f"분석 완료 · {analysis.backend} ({analysis.model} / {analysis.reasoning_effort}) · "
            f"하이라이트 {len(new_hls)}개 ({analysis.elapsed_sec:.1f}초)"
        )

    def _on_analysis_failed(self, ref_id: str, err: str) -> None:
        self.reader_panel.set_busy("")
        ans = QMessageBox.question(
            self,
            "AI 백엔드 오류",
            f"AI 분석 중 오류가 발생했습니다:\n{err}\n\n"
            "대신 오프라인 '빠른 로컬 분석'으로 필독 하이라이트와 근거 요약을 즉시 생성할까요?",
        )
        if ans == QMessageBox.StandardButton.Yes and ref_id == self.active_reader_ref_id:
            self.run_paper_analysis("local")

    # ---- Grounded Q&A ----
    def ask_paper_question(self, question: str) -> None:
        ref = self.ref_map.get(self.active_reader_ref_id)
        if not ref or not ref.has_pdf:
            return
        user_msg = ChatMessage(id=f"m_{uuid.uuid4().hex[:10]}", ref_id=ref.id, role="user", content=question)
        self.store.append_chat(user_msg)
        self._reload_active_reader_highlights()
        self.reader_panel.tabs.setCurrentIndex(self.reader_panel.TAB_QA)
        self.reader_panel.set_busy("PDF 원문 근거 문단을 탐색해 답변 생성 중...")

        w = AskQuestionWorker(question, ref, ref.pdf_path, self.current_project, self.ai_config)
        self._track_worker(w)
        w.finished_ok.connect(self._on_qa_finished)
        w.failed.connect(self._on_qa_failed)
        w.start()

    def _on_qa_finished(self, ref_id: str, answer: str, citations: list) -> None:
        self.reader_panel.set_busy("")
        ai_msg = ChatMessage(
            id=f"m_{uuid.uuid4().hex[:10]}",
            ref_id=ref_id,
            role="assistant",
            content=answer,
            citations=citations,
        )
        self.store.append_chat(ai_msg)
        if ref_id == self.active_reader_ref_id:
            self._reload_active_reader_highlights()
            self.reader_panel.tabs.setCurrentIndex(self.reader_panel.TAB_QA)

    def _on_qa_failed(self, _ref_id: str, err: str) -> None:
        self.reader_panel.set_busy("")
        QMessageBox.warning(self, "Q&A 오류", err)

    # ---- Exports & Settings ----
    def export_current_markdown(self) -> None:
        ref = self.ref_map.get(self.active_reader_ref_id)
        if not ref:
            return
        analysis = self.store.get_analysis(ref.id)
        if not analysis:
            QMessageBox.information(self, "분석 필요", "먼저 논문 분석을 실행해 주세요.")
            return
        hls = self.store.list_highlights(ref.id)
        md = export_analysis_markdown(ref, analysis, hls)
        path, _ = QFileDialog.getSaveFileName(self, "마크다운 노트 저장", f"{ref.cite_key}_notes.md", "Markdown (*.md)")
        if path:
            Path(path).write_text(md, encoding="utf-8")
            self.status_msg.setText(f"마크다운 노트 저장 완료: {path}")

    def export_current_annotated_pdf(self) -> None:
        ref = self.ref_map.get(self.active_reader_ref_id)
        if not ref or not self.pdf_viewer.engine:
            return
        hls = self.store.list_highlights(ref.id)
        path, _ = QFileDialog.getSaveFileName(
            self, "하이라이트 포함 PDF 저장", f"{ref.cite_key}_highlighted.pdf", "PDF (*.pdf)"
        )
        if path:
            self.pdf_viewer.engine.export_annotated_pdf(path, hls)
            self.status_msg.setText(f"하이라이트 포함 PDF 저장 완료: {path}")

    def open_settings_dialog(self) -> None:
        dlg = AISettingsDialog(self.ai_config, self.unpaywall_email, self.proxy_prefix, self)
        if dlg.exec() == dlg.DialogCode.Accepted:
            self.ai_config, self.unpaywall_email, self.proxy_prefix = dlg.result_config()
            self.store.set_setting("ai_config", self.ai_config.to_dict())
            self.store.set_setting("unpaywall_email", self.unpaywall_email)
            self.store.set_setting("proxy_prefix", self.proxy_prefix)
            self._update_ai_status_pill()
            self.status_msg.setText("설정이 저장되었습니다.")

    # ---- Drag-and-Drop LaTeX Project Folder onto MainWindow ----
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                if u.isLocalFile() and Path(u.toLocalFile()).is_dir():
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            for u in event.mimeData().urls():
                p = Path(u.toLocalFile())
                if p.is_dir():
                    self.open_project_folder(str(p))
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def closeEvent(self, event) -> None:
        for w in list(self._workers):
            if hasattr(w, "cancel"):
                w.cancel()
            w.quit()
            w.wait(1500)
        self.pdf_viewer.close_document()
        self.store.close()
        super().closeEvent(event)
