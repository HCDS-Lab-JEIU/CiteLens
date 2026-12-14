"""Background QThread workers for scanning, OA PDF download, metadata enrichment, and paper analysis."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from citelens.core.analyzer import AIConfig, analyze_paper, answer_paper_question
from citelens.core.downloader import (
    DownloadResult,
    download_paper_pdf,
    enrich_reference_metadata,
    fetch_reference_by_identifier,
    match_local_pdfs_to_references,
)
from citelens.core.latex_scanner import scan_latex_project
from citelens.core.pdf_engine import PDFDocumentEngine
from citelens.models import ProjectInfo, ReferenceEntry


class ProjectScanWorker(QThread):
    finished_ok = pyqtSignal(object, list)  # ProjectInfo, list[ReferenceEntry]
    failed = pyqtSignal(str)

    def __init__(self, folder_path: str):
        super().__init__()
        self.folder_path = folder_path

    def run(self) -> None:
        try:
            proj, refs = scan_latex_project(self.folder_path)
            self.finished_ok.emit(proj, refs)
        except Exception as exc:
            self.failed.emit(str(exc))


class SingleDownloadWorker(QThread):
    status_changed = pyqtSignal(str)
    finished_item = pyqtSignal(str, object)  # ref_id, DownloadResult

    def __init__(
        self,
        ref: ReferenceEntry,
        dest_dir: Path,
        email: str = "citelens-oss@hcds-lab.org",
        proxy_prefix: str = "",
    ):
        super().__init__()
        self.ref = ref
        self.dest_dir = dest_dir
        self.email = email
        self.proxy_prefix = proxy_prefix

    def run(self) -> None:
        try:
            res = download_paper_pdf(
                self.ref,
                self.dest_dir,
                email=self.email,
                progress_cb=lambda msg: self.status_changed.emit(msg),
                proxy_prefix=self.proxy_prefix,
            )
            self.finished_item.emit(self.ref.id, res)
        except Exception as exc:
            self.finished_item.emit(
                self.ref.id,
                DownloadResult(success=False, status="error", message=str(exc)),
            )


class BatchDownloadWorker(QThread):
    item_done = pyqtSignal(int, int, str, object)  # done_count, total, ref_id, DownloadResult
    status_changed = pyqtSignal(str)
    finished_all = pyqtSignal(int, int)  # succeeded, failed

    def __init__(
        self,
        refs: list[ReferenceEntry],
        dest_dir: Path,
        email: str = "citelens-oss@hcds-lab.org",
        max_workers: int = 2,
        proxy_prefix: str = "",
    ):
        super().__init__()
        self.refs = refs
        self.dest_dir = dest_dir
        self.email = email
        self.max_workers = max_workers
        self.proxy_prefix = proxy_prefix
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        total = len(self.refs)
        done = 0
        ok_cnt = 0
        fail_cnt = 0
        if total == 0:
            self.finished_all.emit(0, 0)
            return

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            future_map = {}
            for ref in self.refs:
                if self._cancelled:
                    break
                fut = pool.submit(download_paper_pdf, ref, self.dest_dir, self.email, None, self.proxy_prefix)
                future_map[fut] = ref

            for fut in as_completed(future_map):
                if self._cancelled:
                    break
                ref = future_map[fut]
                done += 1
                try:
                    res = fut.result()
                except Exception as exc:
                    res = DownloadResult(success=False, status="error", message=str(exc))
                if res.success:
                    ok_cnt += 1
                else:
                    fail_cnt += 1
                self.status_changed.emit(f"PDF 다운로드 ({done}/{total}) · {ref.cite_key}: {res.source or res.status}")
                self.item_done.emit(done, total, ref.id, res)

        self.finished_all.emit(ok_cnt, fail_cnt)


class LocalPDFMatchWorker(QThread):
    finished_ok = pyqtSignal(list)  # list[(ReferenceEntry, Path, reason)]
    failed = pyqtSignal(str)

    def __init__(self, folder_path: str, references: list[ReferenceEntry]):
        super().__init__()
        self.folder_path = folder_path
        self.references = list(references)

    def run(self) -> None:
        try:
            matches = match_local_pdfs_to_references(self.folder_path, self.references, only_missing=True)
            self.finished_ok.emit(matches)
        except Exception as exc:
            self.failed.emit(str(exc))


class EnrichWorker(QThread):
    item_done = pyqtSignal(int, int, object, list)  # done, total, ReferenceEntry, updated_fields
    finished_all = pyqtSignal(int)

    def __init__(self, refs: list[ReferenceEntry]):
        super().__init__()
        self.refs = refs
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        total = len(self.refs)
        enriched_count = 0
        for idx, ref in enumerate(self.refs, 1):
            if self._cancelled:
                break
            try:
                changed, fields = enrich_reference_metadata(ref)
                if changed:
                    enriched_count += 1
                self.item_done.emit(idx, total, ref, fields)
            except Exception:
                self.item_done.emit(idx, total, ref, [])
        self.finished_all.emit(enriched_count)


class FetchIdentifierWorker(QThread):
    finished_ok = pyqtSignal(object)  # ReferenceEntry
    failed = pyqtSignal(str)

    def __init__(self, identifier: str, project_id: str):
        super().__init__()
        self.identifier = identifier
        self.project_id = project_id

    def run(self) -> None:
        try:
            ref = fetch_reference_by_identifier(self.identifier, self.project_id)
            self.finished_ok.emit(ref)
        except Exception as exc:
            self.failed.emit(str(exc))


class AnalyzePaperWorker(QThread):
    status_changed = pyqtSignal(str)
    finished_ok = pyqtSignal(str, object, list)  # ref_id, PaperAnalysis, list[HighlightSpan]
    failed = pyqtSignal(str, str)  # ref_id, error

    def __init__(
        self,
        ref: ReferenceEntry,
        pdf_path: str,
        project: ProjectInfo | None,
        config: AIConfig,
    ):
        super().__init__()
        self.ref = ref
        self.pdf_path = pdf_path
        self.project = project
        self.config = config

    def run(self) -> None:
        engine = None
        try:
            engine = PDFDocumentEngine(self.pdf_path)
            analysis, highlights = analyze_paper(
                self.ref,
                engine,
                project=self.project,
                config=self.config,
                progress_cb=lambda msg: self.status_changed.emit(msg),
            )
            self.finished_ok.emit(self.ref.id, analysis, highlights)
        except Exception as exc:
            self.failed.emit(self.ref.id, str(exc))
        finally:
            if engine is not None:
                engine.close()


class AskQuestionWorker(QThread):
    finished_ok = pyqtSignal(str, str, list)  # ref_id, answer, citations
    failed = pyqtSignal(str, str)

    def __init__(
        self,
        question: str,
        ref: ReferenceEntry,
        pdf_path: str,
        project: ProjectInfo | None,
        config: AIConfig,
    ):
        super().__init__()
        self.question = question
        self.ref = ref
        self.pdf_path = pdf_path
        self.project = project
        self.config = config

    def run(self) -> None:
        engine = None
        try:
            engine = PDFDocumentEngine(self.pdf_path)
            answer, citations = answer_paper_question(
                self.question,
                self.ref,
                engine,
                project=self.project,
                config=self.config,
            )
            self.finished_ok.emit(self.ref.id, answer, citations)
        except Exception as exc:
            self.failed.emit(self.ref.id, str(exc))
        finally:
            if engine is not None:
                engine.close()
