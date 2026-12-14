"""Core domain models for CiteLens."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# category_key -> (Korean label, text/dark color, soft bg color, highlight overlay hex)
HIGHLIGHT_CATEGORIES: dict[str, tuple[str, str, str, str]] = {
    "relevance": ("필독 · 내 논문 연관", "#6d28d9", "#f3e8ff", "#a855f7"),
    "core": ("핵심 기여 · 문제정의", "#b45309", "#fef3c7", "#f59e0b"),
    "method": ("방법론 · 알고리즘", "#0369a1", "#e0f2fe", "#0ea5e9"),
    "result": ("주요 결과 · 수치", "#047857", "#d1fae5", "#10b981"),
    "limitation": ("한계점 · 주의사항", "#be123c", "#ffe4e6", "#f43f5e"),
    "user": ("사용자 하이라이트", "#c2410c", "#ffedd5", "#fb923c"),
}

CATEGORY_ORDER = ["relevance", "core", "method", "result", "limitation", "user"]

READ_STATUS_LABELS: dict[str, str] = {
    "unread": "읽지 않음",
    "reading": "읽는 중",
    "read": "완독",
    "must_read": "필독",
}

PDF_STATUS_LABELS: dict[str, str] = {
    "none": "미다운로드",
    "downloading": "다운로드 중...",
    "downloaded": "PDF 확보",
    "attached": "로컬 연결",
    "browser_oa": "브라우저 OA",
    "paywalled": "유료/수동 필요",
    "error": "실패",
}


@dataclass
class CitationUsage:
    file_path: str
    line_no: int
    section: str = ""
    command: str = "cite"
    snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CitationUsage":
        return cls(
            file_path=str(data.get("file_path", "")),
            line_no=int(data.get("line_no", 0)),
            section=str(data.get("section", "")),
            command=str(data.get("command", "cite")),
            snippet=str(data.get("snippet", "")),
        )


@dataclass
class ProjectInfo:
    id: str
    name: str
    root_path: str
    bib_files: list[str] = field(default_factory=list)
    tex_files: list[str] = field(default_factory=list)
    manuscript_title: str = ""
    manuscript_abstract: str = ""
    manuscript_keywords: list[str] = field(default_factory=list)
    last_scanned: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectInfo":
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", "")),
            root_path=str(data.get("root_path", "")),
            bib_files=list(data.get("bib_files", [])),
            tex_files=list(data.get("tex_files", [])),
            manuscript_title=str(data.get("manuscript_title", "")),
            manuscript_abstract=str(data.get("manuscript_abstract", "")),
            manuscript_keywords=list(data.get("manuscript_keywords", [])),
            last_scanned=str(data.get("last_scanned", "")),
        )


@dataclass
class ReferenceEntry:
    id: str
    project_id: str
    cite_key: str
    entry_type: str = "article"
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: str = ""
    venue: str = ""
    volume: str = ""
    number: str = ""
    pages: str = ""
    doi: str = ""
    arxiv_id: str = ""
    url: str = ""
    abstract: str = ""
    keywords: list[str] = field(default_factory=list)
    source_bib: str = ""
    raw_fields: dict[str, str] = field(default_factory=dict)
    raw_bibtex: str = ""
    cited_count: int = 0
    citations: list[CitationUsage] = field(default_factory=list)
    pdf_path: str = ""
    pdf_status: str = "none"
    pdf_source: str = ""
    oa_browser_url: str = ""
    read_status: str = "unread"
    starred: bool = False
    rating: int = 0
    groups: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    user_notes: str = ""
    summary_status: str = "none"
    last_page: int = 1
    total_pages: int = 0
    duplicate_of: str = ""
    quality_issues: list[str] = field(default_factory=list)

    @property
    def short_authors(self) -> str:
        if not self.authors:
            return "(저자 미상)"
        if len(self.authors) == 1:
            return self.authors[0]
        if len(self.authors) == 2:
            return f"{self.authors[0]} & {self.authors[1]}"
        return f"{self.authors[0]} et al."

    @property
    def first_author_surname(self) -> str:
        if not self.authors:
            return "unknown"
        first = self.authors[0].strip()
        if "," in first:
            return first.split(",", 1)[0].strip()
        parts = first.split()
        return parts[-1] if parts else "unknown"

    @property
    def has_pdf(self) -> bool:
        from pathlib import Path
        return bool(self.pdf_path) and Path(self.pdf_path).is_file()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["citations"] = [c.to_dict() for c in self.citations]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReferenceEntry":
        cits = [
            c if isinstance(c, CitationUsage) else CitationUsage.from_dict(c)
            for c in data.get("citations", [])
        ]
        return cls(
            id=str(data["id"]),
            project_id=str(data.get("project_id", "")),
            cite_key=str(data.get("cite_key", "")),
            entry_type=str(data.get("entry_type", "article")),
            title=str(data.get("title", "")),
            authors=list(data.get("authors", [])),
            year=str(data.get("year", "")),
            venue=str(data.get("venue", "")),
            volume=str(data.get("volume", "")),
            number=str(data.get("number", "")),
            pages=str(data.get("pages", "")),
            doi=str(data.get("doi", "")),
            arxiv_id=str(data.get("arxiv_id", "")),
            url=str(data.get("url", "")),
            abstract=str(data.get("abstract", "")),
            keywords=list(data.get("keywords", [])),
            source_bib=str(data.get("source_bib", "")),
            raw_fields=dict(data.get("raw_fields", {})),
            raw_bibtex=str(data.get("raw_bibtex", "")),
            cited_count=int(data.get("cited_count", 0)),
            citations=cits,
            pdf_path=str(data.get("pdf_path", "")),
            pdf_status=str(data.get("pdf_status", "none")),
            pdf_source=str(data.get("pdf_source", "")),
            oa_browser_url=str(data.get("oa_browser_url", "")),
            read_status=str(data.get("read_status", "unread")),
            starred=bool(data.get("starred", False)),
            rating=int(data.get("rating", 0)),
            groups=list(data.get("groups", [])),
            tags=list(data.get("tags", [])),
            user_notes=str(data.get("user_notes", "")),
            summary_status=str(data.get("summary_status", "none")),
            last_page=int(data.get("last_page", 1)),
            total_pages=int(data.get("total_pages", 0)),
            duplicate_of=str(data.get("duplicate_of", "")),
            quality_issues=list(data.get("quality_issues", [])),
        )


@dataclass
class HighlightSpan:
    id: str
    ref_id: str
    page: int  # 1-indexed
    rects: list[list[float]]  # [[x0, y0, x1, y1], ...] in PDF points
    category: str = "core"
    quote: str = ""
    summary_point_id: str = ""
    summary_title: str = ""
    derivation_note: str = ""
    must_read_reason: str = ""
    section: str = ""
    source: str = "local"  # "ai" | "local" | "user"
    importance: int = 2  # 1..3
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HighlightSpan":
        return cls(
            id=str(data["id"]),
            ref_id=str(data.get("ref_id", "")),
            page=int(data.get("page", 1)),
            rects=[[float(v) for v in r] for r in data.get("rects", [])],
            category=str(data.get("category", "core")),
            quote=str(data.get("quote", "")),
            summary_point_id=str(data.get("summary_point_id", "")),
            summary_title=str(data.get("summary_title", "")),
            derivation_note=str(data.get("derivation_note", "")),
            must_read_reason=str(data.get("must_read_reason", "")),
            section=str(data.get("section", "")),
            source=str(data.get("source", "local")),
            importance=int(data.get("importance", 2)),
            created_at=str(data.get("created_at", "")),
        )


@dataclass
class EvidenceLink:
    highlight_id: str
    passage_id: str
    page: int
    section: str
    quote: str
    derivation_note: str
    match_confidence: float = 1.0
    end_passage_id: str = ""
    match_method: str = "exact"  # "exact" | "range" | "fuzzy" | "cross_page" | "paragraph_fallback"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvidenceLink":
        return cls(
            highlight_id=str(data.get("highlight_id", "")),
            passage_id=str(data.get("passage_id", "")),
            page=int(data.get("page", 1)),
            section=str(data.get("section", "")),
            quote=str(data.get("quote", "")),
            derivation_note=str(data.get("derivation_note", "")),
            match_confidence=float(data.get("match_confidence", 1.0)),
            end_passage_id=str(data.get("end_passage_id", "")),
            match_method=str(data.get("match_method", "exact")),
        )


@dataclass
class ManuscriptConnection:
    tex_file: str
    line_no: int
    tex_section: str
    my_citation_snippet: str
    relationship_type: str = "관련 연구"
    connection_analysis: str = ""
    suggested_writing_tip: str = ""
    supporting_highlight_id: str = ""
    supporting_page: int = 1
    supporting_section: str = ""
    supporting_quote: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ManuscriptConnection":
        return cls(
            tex_file=str(data.get("tex_file", "")),
            line_no=int(data.get("line_no", 0)),
            tex_section=str(data.get("tex_section", "")),
            my_citation_snippet=str(data.get("my_citation_snippet", "")),
            relationship_type=str(data.get("relationship_type", "관련 연구")),
            connection_analysis=str(data.get("connection_analysis", "")),
            suggested_writing_tip=str(data.get("suggested_writing_tip", "")),
            supporting_highlight_id=str(data.get("supporting_highlight_id", "")),
            supporting_page=int(data.get("supporting_page", 1)),
            supporting_section=str(data.get("supporting_section", "")),
            supporting_quote=str(data.get("supporting_quote", "")),
        )


@dataclass
class SummaryPoint:
    id: str
    category: str
    title: str
    summary: str
    must_read_reason: str = ""
    importance: int = 2
    manuscript_link_note: str = ""
    evidences: list[EvidenceLink] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["evidences"] = [e.to_dict() for e in self.evidences]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SummaryPoint":
        evs = [
            e if isinstance(e, EvidenceLink) else EvidenceLink.from_dict(e)
            for e in data.get("evidences", [])
        ]
        return cls(
            id=str(data.get("id", "")),
            category=str(data.get("category", "core")),
            title=str(data.get("title", "")),
            summary=str(data.get("summary", "")),
            must_read_reason=str(data.get("must_read_reason", "")),
            importance=int(data.get("importance", 2)),
            manuscript_link_note=str(data.get("manuscript_link_note", "")),
            evidences=evs,
        )


@dataclass
class ReadingStep:
    order: int
    label: str
    page: int
    section: str
    goal: str
    highlight_id: str = ""
    est_minutes: int = 3

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReadingStep":
        return cls(
            order=int(data.get("order", 1)),
            label=str(data.get("label", "")),
            page=int(data.get("page", 1)),
            section=str(data.get("section", "")),
            goal=str(data.get("goal", "")),
            highlight_id=str(data.get("highlight_id", "")),
            est_minutes=int(data.get("est_minutes", 3)),
        )


@dataclass
class PaperAnalysis:
    ref_id: str
    backend: str = "local"
    model: str = "offline-rule-extractive"
    reasoning_effort: str = "N/A"
    elapsed_sec: float = 0.0
    grounded_count: int = 0
    total_evidence_count: int = 0
    generated_at: str = field(default_factory=utc_now_iso)
    tldr: str = ""
    reading_priority: str = "권장"
    priority_reason: str = ""
    relevance_to_my_paper: str = ""
    key_contributions: list[str] = field(default_factory=list)
    manuscript_connections: list[ManuscriptConnection] = field(default_factory=list)
    reading_roadmap: list[ReadingStep] = field(default_factory=list)
    summary_points: list[SummaryPoint] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref_id": self.ref_id,
            "backend": self.backend,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "elapsed_sec": self.elapsed_sec,
            "grounded_count": self.grounded_count,
            "total_evidence_count": self.total_evidence_count,
            "generated_at": self.generated_at,
            "tldr": self.tldr,
            "reading_priority": self.reading_priority,
            "priority_reason": self.priority_reason,
            "relevance_to_my_paper": self.relevance_to_my_paper,
            "key_contributions": list(self.key_contributions),
            "manuscript_connections": [m.to_dict() for m in self.manuscript_connections],
            "reading_roadmap": [s.to_dict() for s in self.reading_roadmap],
            "summary_points": [p.to_dict() for p in self.summary_points],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PaperAnalysis":
        return cls(
            ref_id=str(data.get("ref_id", "")),
            backend=str(data.get("backend", "local")),
            model=str(data.get("model", "")),
            reasoning_effort=str(data.get("reasoning_effort", "N/A")),
            elapsed_sec=float(data.get("elapsed_sec", 0.0)),
            grounded_count=int(data.get("grounded_count", 0)),
            total_evidence_count=int(data.get("total_evidence_count", 0)),
            generated_at=str(data.get("generated_at", "")),
            tldr=str(data.get("tldr", "")),
            reading_priority=str(data.get("reading_priority", "권장")),
            priority_reason=str(data.get("priority_reason", "")),
            relevance_to_my_paper=str(data.get("relevance_to_my_paper", "")),
            key_contributions=list(data.get("key_contributions", [])),
            manuscript_connections=[
                m if isinstance(m, ManuscriptConnection) else ManuscriptConnection.from_dict(m)
                for m in data.get("manuscript_connections", [])
            ],
            reading_roadmap=[
                s if isinstance(s, ReadingStep) else ReadingStep.from_dict(s)
                for s in data.get("reading_roadmap", [])
            ],
            summary_points=[
                p if isinstance(p, SummaryPoint) else SummaryPoint.from_dict(p)
                for p in data.get("summary_points", [])
            ],
        )


@dataclass
class ChatMessage:
    id: str
    ref_id: str
    role: str  # "user" | "assistant"
    content: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChatMessage":
        return cls(
            id=str(data.get("id", "")),
            ref_id=str(data.get("ref_id", "")),
            role=str(data.get("role", "user")),
            content=str(data.get("content", "")),
            citations=list(data.get("citations", [])),
            created_at=str(data.get("created_at", "")),
        )
