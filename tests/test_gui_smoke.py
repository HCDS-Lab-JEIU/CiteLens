"""Offscreen PyQt6 GUI end-to-end smoke test verifying Library -> Smart Reader -> Highlight Sync."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from citelens.core.analyzer import AIConfig, analyze_paper
from citelens.core.latex_scanner import scan_latex_project
from citelens.core.pdf_engine import PDFDocumentEngine
from citelens.core.storage import CiteLensStore
from citelens.ui.main_window import MainWindow
from tests.test_pdf_and_analyzer import create_sample_academic_pdf


class TestGUISmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_full_gui_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            paper_dir = tmp_dir / "SamplePaper"
            paper_dir.mkdir()
            (paper_dir / "ref.bib").write_text(
                """
@inproceedings{demo2026rt,
  title={Hardware Ray Tracing for Visibility-Based Surface Reconstruction},
  author={Kim, Alice and Lee, Bob},
  booktitle={High-Performance Graphics},
  year={2026},
  doi={10.2312/hpg.20260001}
}
                """,
                encoding="utf-8",
            )
            (paper_dir / "main.tex").write_text(
                r"""
\documentclass{article}
\title{DemoSurvey: Fast Visibility Surface Reconstruction}
\begin{document}
\begin{abstract}
We accelerate Delaunay tetrahedra visibility ray casting using GPU RT cores.
\end{abstract}
\section{Related Work}
Recent work \cite{demo2026rt} achieves hardware accelerated ray queries on GPUs.
\bibliography{ref}
\end{document}
                """,
                encoding="utf-8",
            )
            pdf_file = create_sample_academic_pdf(tmp_dir / "demo2026rt.pdf")

            store = CiteLensStore(tmp_dir / "gui_test.sqlite3")
            win = MainWindow(store=store)
            win.show()
            self.app.processEvents()
            try:
                proj, scanned = scan_latex_project(paper_dir)
                win._on_project_scanned(proj, scanned)
                self.assertEqual(win.library_view.table.rowCount(), 1)

                ref_id = win.references[0].id
                win.attach_local_pdf(ref_id, str(pdf_file))
                self.assertTrue(win.ref_map[ref_id].has_pdf)

                # Open Smart Reader
                win.open_in_reader(ref_id)
                self.assertEqual(win.stack.currentIndex(), 1)
                self.assertEqual(len(win.pdf_viewer.page_widgets), 2)

                # Run local grounded analysis synchronously & deliver to window
                engine = PDFDocumentEngine(win.ref_map[ref_id].pdf_path)
                try:
                    analysis, hls = analyze_paper(win.ref_map[ref_id], engine, proj, AIConfig(backend="local"))
                finally:
                    engine.close()
                win._on_analysis_finished(ref_id, analysis, hls)

                self.assertGreaterEqual(len(hls), 4)
                self.assertTrue(win.reader_panel.evidence_drawer.isVisible())
                self.assertIn("어떤 부분에서 어떻게 요약했는가", win.reader_panel.ed_explanation.text())
                self.assertEqual(win.reader_panel.tabs.count(), 4)
                self.assertIn("내 논문", win.reader_panel.tabs.tabText(1))

                # Switch to Manuscript Connections tab and verify widgets rendered
                win.reader_panel.tabs.setCurrentIndex(1)
                self.app.processEvents()
                self.assertGreaterEqual(win.reader_panel.manuscript_layout.count(), 2)

                # Trigger reverse sync (PDF highlight clicked -> evidence drawer & card updated)
                target_hl = hls[-1]
                win._on_pdf_highlight_clicked(target_hl.id)
                self.assertEqual(win.reader_panel._active_hl_id, target_hl.id)

                # Verify actual Qt paintEvent executes cleanly on PDFPageWidget
                pm = win.pdf_viewer.page_widgets[0].grab()
                self.assertFalse(pm.isNull())
                self.assertGreater(pm.width(), 100)
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
