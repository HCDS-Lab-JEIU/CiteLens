"""Tests for BibTeX parser, normalizer, deduplicator, and EndNote-style citation formatting."""
from __future__ import annotations

import unittest
from pathlib import Path

from citelens.core.bibtex import (
    clean_latex_text,
    export_clean_bibtex_library,
    format_citation,
    parse_bibtex_file,
    parse_bibtex_text,
    split_authors,
)


class TestBibTeX(unittest.TestCase):
    def test_latex_accents_and_authors(self) -> None:
        self.assertEqual(clean_latex_text(r"Micha{\"e}l and Fr{\'e}d{\'e}ric and Aan{\ae}s"), "Michaël and Frédéric and Aanæs")
        self.assertEqual(clean_latex_text(r"{{RTX}} Beyond Ray Tracing"), "RTX Beyond Ray Tracing")
        authors = split_authors(r"Lee, Jihun AND Kim, Duksu and Roy, Micha{\"e}l")
        self.assertEqual(authors, ["Jihun Lee", "Duksu Kim", "Michaël Roy"])

    def test_messy_bibtex_and_deduplication(self) -> None:
        raw = r"""
        @string{cgf = "Computer Graphics Forum"}
        $StrayCommentLine
        %% Another comment
        @article{key1,
          title={{RTX} Visibility Reconstruction},
          author={Wald, Ingo and Usher, Will},
          journal=cgf,
          year=2024,
          doi={https://doi.org/10.1111/cgf.12345},
          pages={10-20}
        }
        @article{key2_dup,
          title={RTX Visibility Reconstruction},
          author={Ingo Wald and Will Usher},
          journal={Computer Graphics Forum},
          year={2024},
          doi={10.1111/cgf.12345}
        }
        @misc{axpaper,
          title={Neural Visibility Fields},
          author={Kim, Min},
          year={2025},
          eprint={2501.01234},
          archivePrefix={arXiv}
        }
        """
        entries = parse_bibtex_text(raw, project_id="p1")
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0].venue, "Computer Graphics Forum")
        self.assertEqual(entries[0].doi, "10.1111/cgf.12345")
        self.assertEqual(entries[1].duplicate_of, "key1")
        self.assertEqual(entries[2].arxiv_id, "2501.01234")

        exported = export_clean_bibtex_library(entries, deduplicate=True)
        self.assertIn("@article{key1,", exported)
        self.assertNotIn("key2_dup", exported)
        self.assertIn("10--20", exported)

    def test_citation_styles(self) -> None:
        raw = """
        @inproceedings{wald2019rtx,
          title={{RTX} Beyond Ray Tracing},
          author={Wald, Ingo and Usher, Will},
          booktitle={High-Performance Graphics},
          pages={7--13},
          doi={10.2312/hpg.20191189},
          year={2019}
        }
        """
        ref = parse_bibtex_text(raw)[0]
        self.assertEqual(format_citation(ref, "LaTeX"), r"\cite{wald2019rtx}")
        self.assertIn("Wald, I., & Usher, W. (2019).", format_citation(ref, "APA"))
        self.assertIn("I. Wald, and W. Usher", format_citation(ref, "IEEE"))
        self.assertIn("Ingo Wald and Will Usher. 2019.", format_citation(ref, "ACM"))

    def test_bundled_example_bib(self) -> None:
        ex_bib = Path(__file__).resolve().parent.parent / "examples" / "Neural-Rendering-Survey" / "references.bib"
        self.assertTrue(ex_bib.is_file())
        entries = parse_bibtex_file(ex_bib, project_id="example")
        self.assertEqual(len(entries), 6)
        keys = {e.cite_key for e in entries}
        self.assertIn("kerbl20233dgs", keys)
        self.assertIn("muller2022instant", keys)
        muller = next(e for e in entries if e.cite_key == "muller2022instant")
        self.assertEqual(muller.authors[0], "Thomas Müller")


if __name__ == "__main__":
    unittest.main()
