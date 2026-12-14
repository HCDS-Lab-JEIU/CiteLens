"""Dialogs for AI settings, adding references, exporting clean BibTeX, and highlight notes."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from citelens.core.analyzer import (
    AIConfig,
    CODEX_EFFORT_LEVELS,
    detect_codex_executable,
    fetch_codex_model_catalog,
    resolve_effective_backend,
)
from citelens.core.bibtex import export_clean_bibtex_library, parse_bibtex_text
from citelens.models import CATEGORY_ORDER, HIGHLIGHT_CATEGORIES, ReferenceEntry


class AISettingsDialog(QDialog):
    def __init__(
        self,
        config: AIConfig,
        unpaywall_email: str,
        proxy_prefix: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("CiteLens 설정 · AI 모델/추론 레벨 & PDF 다운로드")
        self.setMinimumWidth(620)
        self._config = config
        self._email = unpaywall_email
        self._catalog: dict[str, tuple[str, list[str], str]] = {}

        root = QVBoxLayout(self)
        root.setSpacing(11)

        intro = QLabel(
            "논문 요약·필독 하이라이트·내 논문 연결 분석에 사용할 엔진과 모델, 추론 레벨을 설정하세요.\n"
            "• Codex CLI 선택 시 설치된 Codex의 실제 모델 목록과 지원 추론 레벨(Low~Ultra)을 바로 고를 수 있습니다.\n"
            "• 오프라인 규칙기반 모드는 LLM을 사용하지 않고 즉시 동작합니다."
        )
        intro.setWordWrap(True)
        intro.setObjectName("mutedLabel")
        root.addWidget(intro)

        self.effective_banner = QLabel("")
        self.effective_banner.setWordWrap(True)
        self.effective_banner.setStyleSheet(
            "background:#f5f3ff; color:#4c1d95; border:1px solid #ddd6fe; "
            "border-radius:8px; padding:7px 10px; font-size:12px; font-weight:600;"
        )
        root.addWidget(self.effective_banner)

        form = QFormLayout()
        form.setSpacing(9)
        root.addLayout(form)

        self.backend_combo = QComboBox()
        self._backends = [
            ("auto", "자동 선택 (API 키 → Codex CLI → 오프라인 규칙기반)"),
            ("codex", "Codex CLI (설치된 OpenAI Codex 사용)"),
            ("openai", "OpenAI / 호환 API (Ollama · vLLM · DeepSeek 등)"),
            ("gemini", "Google Gemini API"),
            ("anthropic", "Anthropic Claude API"),
            ("local", "오프라인 규칙기반 추출기 (LLM 미사용 · 무료)"),
        ]
        for key, label in self._backends:
            self.backend_combo.addItem(label, key)
        idx = next((i for i, (k, _) in enumerate(self._backends) if k == config.backend), 0)
        self.backend_combo.setCurrentIndex(idx)
        self.backend_combo.currentIndexChanged.connect(self._update_field_states)
        form.addRow("분석 백엔드:", self.backend_combo)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model_combo.lineEdit().setPlaceholderText("비워두면 기본 모델 (목록 선택 또는 모델 ID 직접 입력)")
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        self.btn_refresh_models = QPushButton("Codex 목록 새로고침")
        self.btn_refresh_models.clicked.connect(lambda: self._load_codex_catalog(bundled=False))
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(self.btn_refresh_models)
        form.addRow("모델 선택:", model_row)

        self.effort_combo = QComboBox()
        for ef_key, ef_label in CODEX_EFFORT_LEVELS.items():
            self.effort_combo.addItem(f"{ef_label}" + (f" ({ef_key})" if ef_key else ""), ef_key)
        ef_idx = max(0, self.effort_combo.findData(config.codex_effort))
        self.effort_combo.setCurrentIndex(ef_idx)
        self.effort_combo.currentIndexChanged.connect(self._update_preview_banner)
        form.addRow("추론 레벨:", self.effort_combo)

        self.api_key_edit = QLineEdit(config.api_key)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("API 키 입력 (환경변수 OPENAI_API_KEY / GEMINI_API_KEY / ANTHROPIC_API_KEY 자동 인식)")
        self.api_key_edit.textChanged.connect(self._update_preview_banner)
        form.addRow("API 키:", self.api_key_edit)

        self.base_url_edit = QLineEdit(config.base_url)
        self.base_url_edit.setPlaceholderText("OpenAI 호환 엔드포인트 (예: http://localhost:11434/v1)")
        self.base_url_edit.textChanged.connect(self._update_preview_banner)
        form.addRow("Base URL:", self.base_url_edit)

        codex_row = QHBoxLayout()
        detected = detect_codex_executable(config.codex_path)
        self.codex_edit = QLineEdit(config.codex_path or detected)
        self.codex_edit.setPlaceholderText("codex.exe 경로 (자동 감지)")
        codex_browse = QPushButton("찾아보기")
        codex_browse.clicked.connect(self._browse_codex)
        codex_row.addWidget(self.codex_edit, 1)
        codex_row.addWidget(codex_browse)
        form.addRow("Codex 경로:", codex_row)

        self.codex_status = QLabel(
            f"✓ Codex CLI 감지됨: {detected}" if detected else "Codex CLI를 PATH에서 찾지 못했습니다."
        )
        self.codex_status.setObjectName("mutedLabel")
        self.codex_status.setWordWrap(True)
        form.addRow("", self.codex_status)

        self.email_edit = QLineEdit(unpaywall_email)
        self.email_edit.setPlaceholderText("Unpaywall OA API 조회용 이메일 (예: researcher@university.ac.kr)")
        form.addRow("OA 조회 이메일:", self.email_edit)

        self.proxy_edit = QLineEdit(proxy_prefix)
        self.proxy_edit.setPlaceholderText("(선택) 학교 도서관 EZproxy 접두 URL (예: https://proxy.univ.ac.kr/login?url=)")
        form.addRow("기관 프록시:", self.proxy_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._load_codex_catalog(bundled=True)
        self._set_model_text(config.model)
        self._update_field_states()

    def _browse_codex(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Codex 실행 파일 선택", "", "Executable (*.exe);;All Files (*)")
        if path:
            self.codex_edit.setText(path)
            self._load_codex_catalog(bundled=True)

    def _load_codex_catalog(self, bundled: bool = True) -> None:
        cur_model = self._selected_model_slug()
        self._catalog = fetch_codex_model_catalog(self.codex_edit.text().strip(), bundled=bundled)
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItem("(기본 모델 사용)", "")
        if self._catalog:
            for slug, (disp, efforts, _def) in self._catalog.items():
                ef_note = f" [{', '.join(efforts)}]" if efforts else ""
                self.model_combo.addItem(f"{slug}  —  {disp}{ef_note}", slug)
            self.codex_status.setText(
                f"✓ Codex 모델 {len(self._catalog)}개 로드됨 ({'내장 목록' if bundled else '실시간 조회'})"
            )
        else:
            for fallback_m in ("gpt-6.2-astra", "gpt-5.4", "gpt-4o-mini", "gemini-2.5-flash", "claude-sonnet-4-20250514"):
                self.model_combo.addItem(fallback_m, fallback_m)
        self.model_combo.blockSignals(False)
        self._set_model_text(cur_model or self._config.model)
        self._update_preview_banner()

    def _set_model_text(self, slug: str) -> None:
        self.model_combo.blockSignals(True)
        idx = self.model_combo.findData(slug)
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)
        else:
            self.model_combo.setEditText(slug)
        if self.model_combo.lineEdit():
            self.model_combo.lineEdit().setCursorPosition(0)
        self.model_combo.blockSignals(False)

    def _selected_model_slug(self) -> str:
        txt = self.model_combo.currentText().strip()
        if txt == "(기본 모델 사용)":
            return ""
        data = self.model_combo.currentData()
        if isinstance(data, str) and data and txt.startswith(data):
            return data
        return txt.split("—")[0].strip()

    def _on_model_changed(self) -> None:
        slug = self._selected_model_slug()
        if slug in self._catalog:
            _, supported, def_ef = self._catalog[slug]
            cur_ef = str(self.effort_combo.currentData() or "")
            if supported and cur_ef and cur_ef not in supported:
                idx = self.effort_combo.findData(def_ef if def_ef in supported else supported[-1])
                if idx >= 0:
                    self.effort_combo.setCurrentIndex(idx)
        self._update_preview_banner()

    def _update_field_states(self) -> None:
        b = self.backend_combo.currentData()
        is_local = b == "local"
        is_codex = b in ("codex", "auto")
        is_api = b in ("openai", "gemini", "anthropic", "auto")
        self.model_combo.setEnabled(not is_local)
        self.btn_refresh_models.setEnabled(is_codex)
        self.api_key_edit.setEnabled(is_api)
        self.base_url_edit.setEnabled(b in ("openai", "auto"))
        self.codex_edit.setEnabled(is_codex)
        self.effort_combo.setEnabled(b in ("codex", "openai", "auto"))
        self._update_preview_banner()

    def _update_preview_banner(self) -> None:
        cfg, _, _ = self.result_config()
        eff_b, mod_lbl, eff_lbl = resolve_effective_backend(cfg)
        self.effective_banner.setText(
            f"실행 예정 엔진: {eff_b.upper()}  ·  모델: {mod_lbl}  ·  추론 레벨: {eff_lbl}"
        )

    def result_config(self) -> tuple[AIConfig, str, str]:
        cfg = AIConfig(
            backend=str(self.backend_combo.currentData() or "auto"),
            api_key=self.api_key_edit.text().strip(),
            base_url=self.base_url_edit.text().strip(),
            model=self._selected_model_slug(),
            codex_path=self.codex_edit.text().strip(),
            codex_effort=str(self.effort_combo.currentData() or ""),
        )
        email = self.email_edit.text().strip() or "citelens-oss@hcds-lab.org"
        proxy = self.proxy_edit.text().strip()
        return cfg, email, proxy


class AddReferenceDialog(QDialog):
    """Add new reference(s) by DOI/arXiv ID or pasting raw BibTeX."""

    def __init__(self, project_id: str, parent=None):
        super().__init__(parent)
        self.project_id = project_id
        self.setWindowTitle("레퍼런스 추가 · DOI / arXiv / BibTeX")
        self.setMinimumSize(540, 360)
        self.mode = "identifier"
        self.identifier_value = ""
        self.parsed_entries: list[ReferenceEntry] = []

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # Tab 1: DOI / arXiv ID
        tab_id = QWidget()
        v1 = QVBoxLayout(tab_id)
        v1.setSpacing(10)
        v1.addWidget(QLabel("DOI 또는 arXiv ID/URL을 입력하면 Crossref / arXiv에서 서지 정보를 자동으로 가져옵니다."))
        self.id_edit = QLineEdit()
        self.id_edit.setPlaceholderText("예: 10.1145/3592116  또는  2401.12345  또는  https://arxiv.org/abs/2308.04079")
        v1.addWidget(self.id_edit)
        v1.addStretch(1)
        self.tabs.addTab(tab_id, "DOI / arXiv로 가져오기")

        # Tab 2: Raw BibTeX paste
        tab_bib = QWidget()
        v2 = QVBoxLayout(tab_bib)
        v2.addWidget(QLabel("BibTeX 항목을 하나 이상 붙여넣으세요:"))
        self.bib_edit = QPlainTextEdit()
        self.bib_edit.setPlaceholderText("@inproceedings{author2025paper,\n  title={...},\n  author={...},\n  year={2025}\n}")
        v2.addWidget(self.bib_edit, 1)
        self.tabs.addTab(tab_bib, "BibTeX 붙여넣기")

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _on_accept(self) -> None:
        if self.tabs.currentIndex() == 0:
            val = self.id_edit.text().strip()
            if not val:
                QMessageBox.warning(self, "입력 필요", "DOI 또는 arXiv ID를 입력하세요.")
                return
            self.mode = "identifier"
            self.identifier_value = val
            self.accept()
        else:
            raw = self.bib_edit.toPlainText().strip()
            entries = parse_bibtex_text(raw, project_id=self.project_id, source_bib="manual")
            if not entries:
                QMessageBox.warning(self, "파싱 실패", "유효한 BibTeX 항목(@article{...} 등)을 찾지 못했습니다.")
                return
            self.mode = "bibtex"
            self.parsed_entries = entries
            self.accept()


class ExportBibTeXDialog(QDialog):
    """EndNote-style cleaned & normalized BibTeX exporter with live preview."""

    def __init__(self, entries: list[ReferenceEntry], project_name: str, parent=None):
        super().__init__(parent)
        self.entries = entries
        self.project_name = project_name
        self.setWindowTitle("정리된 BibTeX 내보내기 (자동 정규화 · 중복 제거)")
        self.setMinimumSize(720, 520)

        layout = QVBoxLayout(self)
        opts = QHBoxLayout()
        self.cb_dedup = QCheckBox("중복 항목 제거")
        self.cb_dedup.setChecked(True)
        self.cb_cited = QCheckBox("본문 인용 항목만 포함")
        self.cb_abstract = QCheckBox("초록(abstract) 포함")
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("정렬: BibTeX Key", "cite_key")
        self.sort_combo.addItem("정렬: 연도 최신순", "year")
        self.sort_combo.addItem("정렬: 제1저자순", "author")

        for w in (self.cb_dedup, self.cb_cited, self.cb_abstract):
            w.stateChanged.connect(self._refresh)
            opts.addWidget(w)
        self.sort_combo.currentIndexChanged.connect(self._refresh)
        opts.addStretch(1)
        opts.addWidget(self.sort_combo)
        layout.addLayout(opts)

        self.info_label = QLabel()
        self.info_label.setObjectName("mutedLabel")
        layout.addWidget(self.info_label)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setStyleSheet("font-family: 'Cascadia Mono', Consolas, monospace; font-size: 12px;")
        layout.addWidget(self.preview, 1)

        row = QHBoxLayout()
        btn_copy = QPushButton("클립보드 복사")
        btn_copy.clicked.connect(self._copy)
        btn_save = QPushButton("새 .bib 파일로 저장...")
        btn_save.setObjectName("primaryBtn")
        btn_save.clicked.connect(self._save)
        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_copy)
        row.addWidget(btn_save)
        row.addStretch(1)
        row.addWidget(btn_close)
        layout.addLayout(row)

        self._refresh()

    def _refresh(self) -> None:
        txt = export_clean_bibtex_library(
            self.entries,
            deduplicate=self.cb_dedup.isChecked(),
            cited_only=self.cb_cited.isChecked(),
            include_abstract=self.cb_abstract.isChecked(),
            sort_by=str(self.sort_combo.currentData() or "cite_key"),
        )
        self.preview.setPlainText(txt)
        count = txt.count("\n@")
        self.info_label.setText(f"출력 항목 수: {count}개 (원본 전체 {len(self.entries)}개 · 원본 프로젝트 파일은 덮어쓰지 않습니다)")

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.preview.toPlainText())
        QMessageBox.information(self, "복사 완료", "정리된 BibTeX를 클립보드에 복사했습니다.")

    def _save(self) -> None:
        default_name = f"{self.project_name}_cleaned.bib"
        path, _ = QFileDialog.getSaveFileName(self, "정리된 BibTeX 저장", default_name, "BibTeX (*.bib)")
        if path:
            Path(path).write_text(self.preview.toPlainText(), encoding="utf-8")
            QMessageBox.information(self, "저장 완료", f"저장되었습니다:\n{path}")


class HighlightNoteDialog(QDialog):
    """Dialog shown when the user manually drag-highlights a passage in the PDF."""

    def __init__(self, quote: str, page: int, initial_category: str = "user", initial_note: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"하이라이트 & 메모 저장 (p.{page})")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        q_lbl = QLabel(f"선택된 원문 (p.{page}):")
        q_lbl.setObjectName("sectionHeader")
        layout.addWidget(q_lbl)

        quote_box = QPlainTextEdit(quote)
        quote_box.setReadOnly(True)
        quote_box.setMaximumHeight(95)
        quote_box.setStyleSheet("background:#f8fafc; color:#334155; font-size:12px;")
        layout.addWidget(quote_box)

        form = QFormLayout()
        self.cat_combo = QComboBox()
        for key in CATEGORY_ORDER:
            label, _, _, _ = HIGHLIGHT_CATEGORIES[key]
            self.cat_combo.addItem(label, key)
        cidx = max(0, self.cat_combo.findData(initial_category))
        self.cat_combo.setCurrentIndex(cidx)
        form.addRow("카테고리:", self.cat_combo)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("핵심 라벨 (선택, 예: 비교 실험 기준선)")
        form.addRow("라벨:", self.title_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("메모 / 요약 설명:"))
        self.note_edit = QPlainTextEdit(initial_note)
        self.note_edit.setPlaceholderText("이 구간이 왜 중요한지, 내 논문 어디에 활용할지 메모하세요...")
        self.note_edit.setMaximumHeight(110)
        layout.addWidget(self.note_edit)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def values(self) -> tuple[str, str, str]:
        return (
            str(self.cat_combo.currentData() or "user"),
            self.title_edit.text().strip() or "사용자 하이라이트",
            self.note_edit.toPlainText().strip(),
        )
