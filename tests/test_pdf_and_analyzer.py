"""Tests for PyMuPDF document engine, quote-to-quads grounding, local analyzer, Q&A, and annotated PDF export."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf  # type: ignore

from citelens.core.analyzer import (
    AIConfig,
    analyze_paper,
    answer_paper_question,
    export_analysis_markdown,
)
from citelens.core.downloader import match_local_pdfs_to_references
from citelens.core.pdf_engine import PDFDocumentEngine
from citelens.models import CitationUsage, ProjectInfo, ReferenceEntry


def create_sample_academic_pdf(path: Path) -> Path:
    doc = pymupdf.open()

    # Page 1: Title, Abstract, Introduction
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 65), "Hardware Ray Tracing for Visibility-Based Surface Reconstruction", fontsize=15)
    p1.insert_text((50, 105), "Abstract", fontsize=12)
    p1.insert_textbox(
        pymupdf.Rect(50, 115, 545, 250),
        (
            "In this paper, we propose a novel hardware ray tracing pipeline for visibility-based "
            "surface reconstruction from dense point clouds. Existing tetrahedra traversal methods "
            "suffer from high memory bandwidth overhead on large-scale scenes. Our key contribution "
            "is formulating visibility ray casting directly onto RT cores, achieving an 8.4x speedup "
            "over state-of-the-art GPU baselines while preserving reconstruction accuracy."
        ),
        fontsize=10,
    )
    p1.insert_text((50, 275), "1 Introduction", fontsize=12)
    p1.insert_textbox(
        pymupdf.Rect(50, 285, 545, 430),
        (
            "Large-scale 3D surface reconstruction from multi-view stereo requires robust visibility "
            "integration across millions of Delaunay tetrahedra. To address this bottleneck, we "
            "present a compact triangle deduplication scheme coupled with hardware BVH traversal."
        ),
        fontsize=10,
    )

    # Page 2: Method, Experiments, Limitations
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((50, 65), "2 Method", fontsize=12)
    p2.insert_textbox(
        pymupdf.Rect(50, 75, 545, 220),
        (
            "Our algorithm decomposes Delaunay tetrahedra into unique shared facets stored in a "
            "single BVH data structure on the GPU. Each camera-to-point visibility query launches a "
            "hardware ray traversal pipeline that updates s-t graph cut unary weights in parallel "
            "without synchronization overhead."
        ),
        fontsize=10,
    )
    p2.insert_text((50, 240), "3 Experiments", fontsize=12)
    p2.insert_textbox(
        pymupdf.Rect(50, 250, 545, 390),
        (
            "On the DTU and Strecha benchmarks, our method outperforms prior CUDA baselines by "
            "achieving 8.4x faster runtime (14.2 ms per frame) and 42% lower GPU memory footprint "
            "with 96.2% mesh completeness accuracy."
        ),
        fontsize=10,
    )
    p2.insert_text((50, 410), "4 Limitations and Conclusion", fontsize=12)
    p2.insert_textbox(
        pymupdf.Rect(50, 420, 545, 560),
        (
            "However, one limitation of our approach is that extremely dynamic scenes require "
            "rebuilding the BVH acceleration structure, introducing preprocessing overhead. "
            "Exploring incremental hardware BVH refitting remains an important direction for future work."
        ),
        fontsize=10,
    )

    doc.save(str(path))
    doc.close()
    return path


class TestPDFAndAnalyzer(unittest.TestCase):
    def test_grounding_analysis_qa_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = create_sample_academic_pdf(Path(tmp) / "sample_paper.pdf")
            engine = PDFDocumentEngine(pdf_path)
            try:
                passages = engine.extract_passages()
                self.assertGreaterEqual(len(passages), 6)
                sections = {u.section for u in passages}
                self.assertTrue(any("Method" in s for s in sections))
                self.assertTrue(any("Experiments" in s for s in sections))

                # Quote grounding test (exact, cross-page offset auto-correction, and ellipsis!)
                rects, conf = engine.find_quote_rects(2, "achieving 8.4x faster runtime (14.2 ms per frame)")
                self.assertTrue(rects)
                self.assertGreaterEqual(conf, 0.8)

                # Deliberately pass wrong page (page 2) for a quote actually on page 1 -> cross-page correction!
                fixed_pg, fixed_rects, fixed_conf, method, _ = engine.ground_evidence(
                    page_num=2,
                    quote="formulating visibility ray casting directly onto RT cores, achieving an 8.4x speedup",
                )
                self.assertEqual(fixed_pg, 1)
                self.assertTrue(fixed_rects)
                self.assertEqual(method, "cross_page")
                self.assertGreaterEqual(fixed_conf, 0.7)

                # Multi-sentence paragraph expansion test
                first_body = next(u for u in passages if not u.is_heading and u.page == 1 and "propose" in u.text)
                win = engine.expand_to_paragraph_window(first_body.passage_id, max_sentences=3)
                self.assertGreaterEqual(len(win), 2)

                # Search test
                hits = engine.search_text("Delaunay tetrahedra")
                self.assertGreaterEqual(len(hits), 2)

                # Local grounded analysis test with working manuscript context
                proj = ProjectInfo(
                    id="p_demo",
                    name="DemoSurvey",
                    root_path=tmp,
                    manuscript_title="DemoSurvey: Hardware Ray Tracing for Visibility-based Surface Reconstruction",
                    manuscript_abstract="We use hardware BVH traversal and Delaunay tetrahedra visibility ray casting on GPU.",
                )
                ref = ReferenceEntry(
                    id="p_demo:sample2026",
                    project_id="p_demo",
                    cite_key="sample2026",
                    title="Hardware Ray Tracing for Visibility-Based Surface Reconstruction",
                    authors=["Alice Kim", "Bob Lee"],
                    year="2026",
                    venue="HPG",
                    cited_count=2,
                    citations=[
                        CitationUsage(
                            file_path="02_Related_work.tex",
                            line_no=42,
                            section="Related Work",
                            snippet="Prior work accelerates visibility ray casting on Delaunay tetrahedra using RT cores.",
                        )
                    ],
                    pdf_path=str(pdf_path),
                    pdf_status="attached",
                )

                analysis, highlights = analyze_paper(ref, engine, project=proj, config=AIConfig(backend="local"))
                self.assertEqual(analysis.reading_priority, "필독")
                self.assertGreaterEqual(len(analysis.summary_points), 4)
                self.assertGreaterEqual(len(highlights), 4)
                self.assertEqual(analysis.grounded_count, analysis.total_evidence_count)
                self.assertIn("규칙기반", analysis.model)
                self.assertIn("N/A", analysis.reasoning_effort)
                self.assertTrue(len(analysis.manuscript_connections) == 1)
                self.assertTrue(analysis.manuscript_connections[0].supporting_highlight_id)
                self.assertTrue(any(h.category == "relevance" for h in highlights))
                self.assertTrue(all(h.rects for h in highlights))
                self.assertTrue(all(h.derivation_note for h in highlights))
                self.assertTrue(len(analysis.reading_roadmap) >= 2)

                # Local PDF Folder Auto-Matcher test
                missing_ref = ReferenceEntry(
                    id="p_demo:matchme",
                    project_id="p_demo",
                    cite_key="matchme2026",
                    title="Hardware Ray Tracing for Visibility-Based Surface Reconstruction",
                    year="2026",
                )
                matches = match_local_pdfs_to_references(Path(tmp), [missing_ref], only_missing=True)
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0][0].id, "p_demo:matchme")

                # Grounded Q&A offline test
                ans, cits = answer_paper_question("What is the speedup and memory footprint?", ref, engine, proj, AIConfig(backend="local"))
                self.assertIn("8.4x", ans)
                self.assertTrue(cits)
                self.assertTrue(cits[0]["rects"])

                # Markdown export test
                md = export_analysis_markdown(ref, analysis, highlights)
                self.assertIn("## 구조화 요약 & 하이라이트 근거 설명", md)
                self.assertIn("요약 도출 설명", md)

                # Annotated PDF export test
                out_pdf = Path(tmp) / "annotated.pdf"
                engine.export_annotated_pdf(out_pdf, highlights)
                self.assertTrue(out_pdf.is_file())
                verify_doc = pymupdf.open(str(out_pdf))
                annot_count = sum(len(list(pg.annots() or [])) for pg in verify_doc)
                verify_doc.close()
                self.assertEqual(annot_count, len(highlights))
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
