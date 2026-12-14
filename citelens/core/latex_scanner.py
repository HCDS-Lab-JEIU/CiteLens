"""LaTeX project scanner: discovers .bib/.tex files, manuscript metadata, and citation contexts."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from citelens.core.bibtex import (
    audit_references,
    clean_latex_text,
    parse_bibtex_file,
    project_id_for_path,
)
from citelens.models import CitationUsage, ProjectInfo, ReferenceEntry, utc_now_iso

IGNORED_DIRS = {
    ".git", ".svn", ".hg", "__pycache__", ".venv", "venv", "node_modules",
    "build", "dist", "out", "template-source", "_minted", ".citelens",
}

_SECTION_RE = re.compile(
    r"\\(part|chapter|section|subsection|subsubsection)\*?(?:\[[^\]]*\])?\{([^}]*)\}"
)

_CITE_CMD_RE = re.compile(
    r"\\([a-zA-Z]*cite[a-zA-Z]*)\*?(?:\s*\[[^\]]*\])*\s*\{([^}]+)\}",
    re.I,
)

_TITLE_RE = re.compile(r"\\title(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})+)\}", re.S)
_ABSTRACT_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S | re.I)
_KEYWORDS_RE = re.compile(r"\\keywords\{((?:[^{}]|\{[^{}]*\})+)\}", re.S | re.I)


def strip_tex_comments(text: str) -> str:
    """Remove unescaped % comments line-by-line while keeping line count identical."""
    out_lines: list[str] = []
    for line in text.splitlines():
        i = 0
        n = len(line)
        cut = n
        while i < n:
            if line[i] == "\\":
                i += 2
                continue
            if line[i] == "%":
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


def _should_skip(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        return True
    return any(p in IGNORED_DIRS or p.startswith(".") for p in rel_parts[:-1])


def _clean_snippet(raw: str) -> str:
    s = re.sub(r"\\(?:textbf|textit|emph|texttt|textsc|underline)\{([^}]*)\}", r"\1", raw)
    s = re.sub(r"\\(?:label|ref|eqref|autoref|cref)\{([^}]*)\}", r"[\1]", s)
    s = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", s)
    s = s.replace("{", "").replace("}", "").replace("~", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 340:
        s = s[:337].rstrip() + "..."
    return s


def _extract_context(lines: list[str], line_idx: int) -> str:
    """Grab the paragraph / sentence window around a citation line."""
    start = max(0, line_idx - 2)
    end = min(len(lines), line_idx + 3)
    # Trim at blank lines so we stay inside the same paragraph
    for k in range(line_idx - 1, start - 1, -1):
        if not lines[k].strip():
            start = k + 1
            break
    for k in range(line_idx + 1, end):
        if not lines[k].strip():
            end = k
            break
    chunk = " ".join(l.strip() for l in lines[start:end] if l.strip())
    return _clean_snippet(chunk)


def _extract_manuscript_meta(tex_paths: Iterable[Path]) -> tuple[str, str, list[str]]:
    title = ""
    abstract = ""
    keywords: list[str] = []

    # Prioritize main.tex / paper.tex / files containing \documentclass
    candidates: list[tuple[int, Path, str]] = []
    for p in tex_paths:
        try:
            content = strip_tex_comments(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        score = 0
        if p.name.lower() in ("main.tex", "paper.tex", "manuscript.tex"):
            score += 5
        if r"\documentclass" in content:
            score += 4
        if r"\begin{abstract}" in content:
            score += 3
        if r"\title" in content:
            score += 2
        candidates.append((score, p, content))

    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, _, content in candidates:
        if not title:
            tm = _TITLE_RE.search(content)
            if tm:
                title = clean_latex_text(tm.group(1))
        if not abstract:
            am = _ABSTRACT_RE.search(content)
            if am:
                abstract = _clean_snippet(am.group(1))
                # Keep full abstract up to 1600 chars
                raw_abs = re.sub(r"\s+", " ", clean_latex_text(am.group(1))).strip()
                if len(raw_abs) > len(abstract):
                    abstract = raw_abs[:1600]
        if not keywords:
            km = _KEYWORDS_RE.search(content)
            if km:
                kw_txt = clean_latex_text(km.group(1))
                keywords = [k.strip() for k in re.split(r"[,;]", kw_txt) if k.strip()]
        if title and abstract:
            break
    return title, abstract, keywords


def scan_latex_project(root_path: str | Path) -> tuple[ProjectInfo, list[ReferenceEntry]]:
    """Scan a LaTeX paper folder for .bib entries and .tex citation usages."""
    root = Path(root_path).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"폴더를 찾을 수 없습니다: {root}")

    pid = project_id_for_path(root)
    bib_paths = sorted(
        p for p in root.rglob("*.bib") if p.is_file() and not _should_skip(p, root)
    )
    tex_paths = sorted(
        p for p in root.rglob("*.tex") if p.is_file() and not _should_skip(p, root)
    )

    # 1. Parse all .bib files
    entries: list[ReferenceEntry] = []
    seen_ids: set[str] = set()
    for bib in bib_paths:
        rel = str(bib.relative_to(root)).replace("\\", "/")
        parsed = parse_bibtex_file(bib, project_id=pid, relative_name=rel)
        for entry in parsed:
            if entry.id in seen_ids:
                suffix = 2
                while f"{entry.id}__f{suffix}" in seen_ids:
                    suffix += 1
                entry.id = f"{entry.id}__f{suffix}"
            seen_ids.add(entry.id)
            entries.append(entry)

    # 2. Scan all .tex files for citations & section contexts
    usages_by_key: dict[str, list[CitationUsage]] = {}
    for tex in tex_paths:
        rel = str(tex.relative_to(root)).replace("\\", "/")
        try:
            raw = tex.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        cleaned = strip_tex_comments(raw)
        lines = cleaned.splitlines()
        current_section = Path(rel).stem
        for idx, line in enumerate(lines):
            sm = _SECTION_RE.search(line)
            if sm:
                sec_name = clean_latex_text(sm.group(2))
                if sec_name:
                    current_section = sec_name
            for cm in _CITE_CMD_RE.finditer(line):
                cmd = cm.group(1)
                if cmd.lower() == "nocite":
                    continue
                keys_raw = cm.group(2)
                snippet = _extract_context(lines, idx)
                for key in (k.strip() for k in keys_raw.split(",")):
                    if not key or key == "*":
                        continue
                    usages_by_key.setdefault(key, []).append(
                        CitationUsage(
                            file_path=rel,
                            line_no=idx + 1,
                            section=current_section,
                            command=cmd,
                            snippet=snippet,
                        )
                    )

    # Map citations onto ReferenceEntry objects (case-insensitive fallback)
    lower_map = {k.lower(): v for k, v in usages_by_key.items()}
    for entry in entries:
        cits = usages_by_key.get(entry.cite_key) or lower_map.get(entry.cite_key.lower()) or []
        entry.citations = list(cits)
        entry.cited_count = len(cits)

    audit_references(entries)

    title, abstract, keywords = _extract_manuscript_meta(tex_paths)
    project = ProjectInfo(
        id=pid,
        name=root.name,
        root_path=str(root),
        bib_files=[str(p.relative_to(root)).replace("\\", "/") for p in bib_paths],
        tex_files=[str(p.relative_to(root)).replace("\\", "/") for p in tex_paths],
        manuscript_title=title or root.name,
        manuscript_abstract=abstract,
        manuscript_keywords=keywords,
        last_scanned=utc_now_iso(),
    )
    return project, entries


def discover_sibling_latex_projects(base_dir: Path) -> list[Path]:
    """Find folders in workspace containing .bib or .tex files (excluding CiteLens/Folio)."""
    if not base_dir.is_dir():
        return []
    found: list[Path] = []
    skip_names = {"citelens", "folio", ".git"}
    for child in sorted(base_dir.iterdir()):
        if not child.is_dir() or child.name.lower() in skip_names or child.name.startswith("."):
            continue
        has_bib = any(child.glob("*.bib"))
        has_tex = any(child.glob("*.tex"))
        if has_bib or has_tex:
            found.append(child)
    return found
