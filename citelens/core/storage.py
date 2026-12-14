"""SQLite persistence layer for projects, references, highlights, analyses, and Q&A."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from citelens import default_data_dir
from citelens.models import (
    ChatMessage,
    HighlightSpan,
    PaperAnalysis,
    ProjectInfo,
    ReferenceEntry,
    utc_now_iso,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    root_path TEXT NOT NULL,
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS references_tbl (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    cite_key TEXT NOT NULL,
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_refs_project ON references_tbl(project_id);

CREATE TABLE IF NOT EXISTS highlights (
    id TEXT PRIMARY KEY,
    ref_id TEXT NOT NULL,
    page INTEGER NOT NULL,
    source TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hl_ref ON highlights(ref_id);

CREATE TABLE IF NOT EXISTS analyses (
    ref_id TEXT PRIMARY KEY,
    backend TEXT NOT NULL,
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    ref_id TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_ref ON chat_messages(ref_id);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
"""


class CiteLensStore:
    def __init__(self, db_path: Path | None = None):
        if db_path is None:
            self.data_dir = default_data_dir()
            self.db_path = self.data_dir / "citelens.sqlite3"
        else:
            self.db_path = Path(db_path)
            self.data_dir = self.db_path.parent
            self.data_dir.mkdir(parents=True, exist_ok=True)

        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def project_pdf_dir(self, project_id: str) -> Path:
        d = self.data_dir / "pdfs" / project_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---- Settings ----
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO settings(key, value_json) VALUES (?, ?)",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.conn.commit()

    # ---- Projects ----
    def list_projects(self) -> list[ProjectInfo]:
        rows = self.conn.execute(
            "SELECT data_json FROM projects ORDER BY updated_at DESC"
        ).fetchall()
        return [ProjectInfo.from_dict(json.loads(r[0])) for r in rows]

    def get_project(self, project_id: str) -> ProjectInfo | None:
        row = self.conn.execute("SELECT data_json FROM projects WHERE id=?", (project_id,)).fetchone()
        return ProjectInfo.from_dict(json.loads(row[0])) if row else None

    def save_project(self, project: ProjectInfo) -> None:
        now = utc_now_iso()
        self.conn.execute(
            """
            INSERT INTO projects(id, name, root_path, data_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                root_path = excluded.root_path,
                data_json = excluded.data_json,
                updated_at = excluded.updated_at
            """,
            (project.id, project.name, project.root_path, json.dumps(project.to_dict(), ensure_ascii=False), now),
        )
        self.conn.commit()

    # ---- References ----
    def list_references(self, project_id: str) -> list[ReferenceEntry]:
        rows = self.conn.execute(
            "SELECT data_json FROM references_tbl WHERE project_id=? ORDER BY cite_key COLLATE NOCASE",
            (project_id,),
        ).fetchall()
        return [ReferenceEntry.from_dict(json.loads(r[0])) for r in rows]

    def get_reference(self, ref_id: str) -> ReferenceEntry | None:
        row = self.conn.execute("SELECT data_json FROM references_tbl WHERE id=?", (ref_id,)).fetchone()
        return ReferenceEntry.from_dict(json.loads(row[0])) if row else None

    def save_reference(self, ref: ReferenceEntry) -> None:
        now = utc_now_iso()
        self.conn.execute(
            """
            INSERT INTO references_tbl(id, project_id, cite_key, data_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                project_id = excluded.project_id,
                cite_key = excluded.cite_key,
                data_json = excluded.data_json,
                updated_at = excluded.updated_at
            """,
            (ref.id, ref.project_id, ref.cite_key, json.dumps(ref.to_dict(), ensure_ascii=False), now),
        )
        self.conn.commit()

    def delete_reference(self, ref_id: str) -> None:
        self.conn.execute("DELETE FROM references_tbl WHERE id=?", (ref_id,))
        self.conn.execute("DELETE FROM highlights WHERE ref_id=?", (ref_id,))
        self.conn.execute("DELETE FROM analyses WHERE ref_id=?", (ref_id,))
        self.conn.execute("DELETE FROM chat_messages WHERE ref_id=?", (ref_id,))
        self.conn.commit()

    def merge_scanned_project(
        self,
        project: ProjectInfo,
        scanned_refs: list[ReferenceEntry],
    ) -> list[ReferenceEntry]:
        """Save project & merge scanned references while preserving user PDFs, notes, groups, and status."""
        self.save_project(project)
        existing_map = {r.id: r for r in self.list_references(project.id)}
        # Also allow matching by cite_key if id shifted
        existing_by_key = {r.cite_key: r for r in existing_map.values()}

        merged: list[ReferenceEntry] = []
        scanned_ids: set[str] = set()

        for fresh in scanned_refs:
            prev = existing_map.get(fresh.id) or existing_by_key.get(fresh.cite_key)
            if prev:
                # Preserve user state & enriched metadata
                fresh.pdf_path = prev.pdf_path
                fresh.pdf_status = prev.pdf_status
                fresh.pdf_source = prev.pdf_source
                fresh.oa_browser_url = prev.oa_browser_url
                fresh.read_status = prev.read_status
                fresh.starred = prev.starred
                fresh.rating = prev.rating
                fresh.groups = list(prev.groups)
                fresh.tags = list(prev.tags)
                fresh.user_notes = prev.user_notes
                fresh.summary_status = prev.summary_status
                fresh.last_page = prev.last_page
                fresh.total_pages = prev.total_pages
                if not fresh.abstract and prev.abstract:
                    fresh.abstract = prev.abstract
                if not fresh.doi and prev.doi:
                    fresh.doi = prev.doi
                if not fresh.arxiv_id and prev.arxiv_id:
                    fresh.arxiv_id = prev.arxiv_id
                if not fresh.venue and prev.venue:
                    fresh.venue = prev.venue
            merged.append(fresh)
            scanned_ids.add(fresh.id)

        # Also keep manually added references (source_bib == "manual")
        for prev in existing_map.values():
            if prev.id not in scanned_ids and prev.source_bib == "manual":
                merged.append(prev)
                scanned_ids.add(prev.id)

        now = utc_now_iso()
        with self.conn:
            for ref in merged:
                self.conn.execute(
                    "INSERT OR REPLACE INTO references_tbl(id, project_id, cite_key, data_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (ref.id, ref.project_id, ref.cite_key, json.dumps(ref.to_dict(), ensure_ascii=False), now),
                )
        return merged

    # ---- Highlights ----
    def list_highlights(self, ref_id: str) -> list[HighlightSpan]:
        rows = self.conn.execute(
            "SELECT data_json FROM highlights WHERE ref_id=? ORDER BY page ASC, created_at ASC",
            (ref_id,),
        ).fetchall()
        return [HighlightSpan.from_dict(json.loads(r[0])) for r in rows]

    def save_highlight(self, hl: HighlightSpan) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO highlights(id, ref_id, page, source, data_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (hl.id, hl.ref_id, hl.page, hl.source, json.dumps(hl.to_dict(), ensure_ascii=False), hl.created_at),
        )
        self.conn.commit()

    def replace_auto_highlights(self, ref_id: str, new_highlights: list[HighlightSpan]) -> None:
        """Replace AI/local highlights while keeping all user-created highlights untouched."""
        with self.conn:
            self.conn.execute("DELETE FROM highlights WHERE ref_id=? AND source != 'user'", (ref_id,))
            for hl in new_highlights:
                self.conn.execute(
                    "INSERT OR REPLACE INTO highlights(id, ref_id, page, source, data_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (hl.id, hl.ref_id, hl.page, hl.source, json.dumps(hl.to_dict(), ensure_ascii=False), hl.created_at),
                )

    def delete_highlight(self, hl_id: str) -> None:
        self.conn.execute("DELETE FROM highlights WHERE id=?", (hl_id,))
        self.conn.commit()

    # ---- Analysis ----
    def get_analysis(self, ref_id: str) -> PaperAnalysis | None:
        row = self.conn.execute("SELECT data_json FROM analyses WHERE ref_id=?", (ref_id,)).fetchone()
        return PaperAnalysis.from_dict(json.loads(row[0])) if row else None

    def save_analysis(self, analysis: PaperAnalysis) -> None:
        now = utc_now_iso()
        self.conn.execute(
            "INSERT OR REPLACE INTO analyses(ref_id, backend, data_json, updated_at) VALUES (?, ?, ?, ?)",
            (analysis.ref_id, analysis.backend, json.dumps(analysis.to_dict(), ensure_ascii=False), now),
        )
        self.conn.commit()

    # ---- Q&A Chat ----
    def list_chat(self, ref_id: str) -> list[ChatMessage]:
        rows = self.conn.execute(
            "SELECT data_json FROM chat_messages WHERE ref_id=? ORDER BY created_at ASC",
            (ref_id,),
        ).fetchall()
        return [ChatMessage.from_dict(json.loads(r[0])) for r in rows]

    def append_chat(self, msg: ChatMessage) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO chat_messages(id, ref_id, data_json, created_at) VALUES (?, ?, ?, ?)",
            (msg.id, msg.ref_id, json.dumps(msg.to_dict(), ensure_ascii=False), msg.created_at),
        )
        self.conn.commit()

    def clear_chat(self, ref_id: str) -> None:
        self.conn.execute("DELETE FROM chat_messages WHERE ref_id=?", (ref_id,))
        self.conn.commit()
