"""Tests for SQLite persistence and non-destructive project rescan merging."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from citelens.core.storage import CiteLensStore
from citelens.models import ChatMessage, HighlightSpan, PaperAnalysis, ProjectInfo, ReferenceEntry


class TestStorage(unittest.TestCase):
    def test_merge_preserves_user_data_and_highlights(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = CiteLensStore(Path(tmp) / "test.sqlite3")
            try:
                proj = ProjectInfo(id="p1", name="MyPaper", root_path=tmp)
                ref = ReferenceEntry(id="p1:k1", project_id="p1", cite_key="k1", title="Original Title", year="2024")
                store.merge_scanned_project(proj, [ref])

                # User edits notes, star, groups, and attaches PDF
                ref.starred = True
                ref.groups = ["Baseline"]
                ref.user_notes = "Key paper for Sec 3"
                ref.pdf_path = str(Path(tmp) / "fake.pdf")
                ref.pdf_status = "attached"
                store.save_reference(ref)

                # User highlight + AI highlight
                store.save_highlight(HighlightSpan(id="u1", ref_id="p1:k1", page=1, rects=[[10, 10, 100, 20]], source="user", quote="User quote"))
                store.replace_auto_highlights("p1:k1", [
                    HighlightSpan(id="a1", ref_id="p1:k1", page=2, rects=[[10, 30, 120, 45]], source="local", quote="Auto quote")
                ])
                # Re-running auto highlights must keep user highlight u1!
                store.replace_auto_highlights("p1:k1", [
                    HighlightSpan(id="a2", ref_id="p1:k1", page=2, rects=[[10, 50, 120, 65]], source="ai", quote="New AI quote")
                ])
                hl_ids = {h.id for h in store.list_highlights("p1:k1")}
                self.assertEqual(hl_ids, {"u1", "a2"})

                # Rescan project with updated cite count -> must keep starred/groups/notes/pdf_path!
                fresh_ref = ReferenceEntry(id="p1:k1", project_id="p1", cite_key="k1", title="Original Title", year="2024", cited_count=5)
                merged = store.merge_scanned_project(proj, [fresh_ref])
                self.assertEqual(len(merged), 1)
                self.assertEqual(merged[0].cited_count, 5)
                self.assertTrue(merged[0].starred)
                self.assertEqual(merged[0].groups, ["Baseline"])
                self.assertEqual(merged[0].user_notes, "Key paper for Sec 3")
                self.assertEqual(merged[0].pdf_status, "attached")

                # Analysis & Chat round-trip
                store.save_analysis(PaperAnalysis(ref_id="p1:k1", tldr="Short summary"))
                self.assertEqual(store.get_analysis("p1:k1").tldr, "Short summary")
                store.append_chat(ChatMessage(id="c1", ref_id="p1:k1", role="user", content="Hi"))
                self.assertEqual(len(store.list_chat("p1:k1")), 1)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
