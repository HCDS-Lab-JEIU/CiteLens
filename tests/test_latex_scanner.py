"""Tests for LaTeX project scanner and citation context extraction."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from citelens.core.latex_scanner import scan_latex_project


class TestLatexScanner(unittest.TestCase):
    def test_scan_synthetic_latex_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "refs.bib").write_text(
                """
@article{alpha2023,
  title={Fast Ray Queries on GPUs},
  author={Alpha, Alice and Beta, Bob},
  journal={TOG},
  year={2023}
}
@article{unused2020,
  title={Unused Background Paper},
  author={Gamma, Carl},
  journal={CVPR},
  year={2020}
}
                """,
                encoding="utf-8",
            )
            (root / "main.tex").write_text(
                r"""
\documentclass{article}
\title{Hardware Accelerated Surface Reconstruction}
\begin{document}
\begin{abstract}
We accelerate visibility-based surface reconstruction using hardware ray tracing cores.
\end{abstract}
\section{Introduction}
Prior GPU methods \cite{alpha2023} suffer from memory bottlenecks.
% \cite{unused2020} commented citation must be ignored!
\section{Method}
Building on \citep[Sec. 3]{alpha2023}, we trace visibility rays in hardware.
\bibliography{refs}
\end{document}
                """,
                encoding="utf-8",
            )
            proj, refs = scan_latex_project(root)
            self.assertEqual(proj.manuscript_title, "Hardware Accelerated Surface Reconstruction")
            self.assertIn("hardware ray tracing cores", proj.manuscript_abstract)
            by_key = {r.cite_key: r for r in refs}
            self.assertEqual(by_key["alpha2023"].cited_count, 2)
            self.assertEqual(by_key["unused2020"].cited_count, 0)
            sections = [c.section for c in by_key["alpha2023"].citations]
            self.assertEqual(sections, ["Introduction", "Method"])

    def test_scan_bundled_example_project(self) -> None:
        ex_dir = Path(__file__).resolve().parent.parent / "examples" / "Neural-Rendering-Survey"
        self.assertTrue(ex_dir.is_dir())
        proj, refs = scan_latex_project(ex_dir)
        self.assertIn("Neural and Explicit 3D Scene Representations", proj.manuscript_title)
        self.assertEqual(len(refs), 6)
        by_key = {r.cite_key: r for r in refs}
        self.assertGreaterEqual(by_key["kerbl20233dgs"].cited_count, 2)
        self.assertEqual(by_key["lorensen1987marching"].cited_count, 0)


if __name__ == "__main__":
    unittest.main()
