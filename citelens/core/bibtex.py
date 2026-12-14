"""Robust BibTeX parser, LaTeX cleaner, normalizer, deduplicator, and EndNote-style formatter."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Iterable

from citelens.models import ReferenceEntry

# Common BibTeX month macros
STANDARD_STRINGS: dict[str, str] = {
    "jan": "January", "feb": "February", "mar": "March", "apr": "April",
    "may": "May", "jun": "June", "jul": "July", "aug": "August",
    "sep": "September", "oct": "October", "nov": "November", "dec": "December",
}

# LaTeX accent commands -> combining diacritics or direct Unicode
_LATEX_SPECIALS: list[tuple[str, str]] = [
    (r"\\ae\b", "æ"), (r"\\AE\b", "Æ"),
    (r"\\oe\b", "œ"), (r"\\OE\b", "Œ"),
    (r"\\aa\b", "å"), (r"\\AA\b", "Å"),
    (r"\\o\b", "ø"), (r"\\O\b", "Ø"),
    (r"\\l\b", "ł"), (r"\\L\b", "Ł"),
    (r"\\ss\b", "ß"),
    (r"\\&", "&"), (r"\\%", "%"), (r"\\_", "_"), (r"\\#", "#"), (r"\\\$", "$"),
    (r"\\textendash\b", "–"), (r"\\textemdash\b", "—"),
    (r"\\textquoteleft\b", "‘"), (r"\\textquoteright\b", "’"),
    (r"\\textquotedblleft\b", "“"), (r"\\textquotedblright\b", "”"),
    (r"~", " "),
]

_ACCENT_COMBINING: dict[str, str] = {
    '"': "\u0308",
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    "~": "\u0303",
    "=": "\u0304",
    ".": "\u0307",
    "u": "\u0306",
    "v": "\u030c",
    "H": "\u030b",
    "c": "\u0327",
    "k": "\u0328",
    "r": "\u030a",
}

_ARXIV_PATTERNS = [
    re.compile(r"arxiv\.org/(?:abs|pdf)/([a-z\-]+/\d{7}|\d{4}\.\d{4,5}(?:v\d+)?)", re.I),
    re.compile(r"10\.48550/arxiv\.([a-z\-]+/\d{7}|\d{4}\.\d{4,5}(?:v\d+)?)", re.I),
    re.compile(r"\barxiv[:\s]+([a-z\-]+/\d{7}|\d{4}\.\d{4,5}(?:v\d+)?)", re.I),
]

_DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s\"'<>}\]]+)", re.I)


def clean_latex_text(value: str) -> str:
    """Convert BibTeX/LaTeX markup into clean readable Unicode text."""
    if not value:
        return ""
    s = value.strip()
    # Unwrap \url{...}, \href{url}{text}, \emph{...}, \textit{...}, \textbf{...}, \texttt{...}
    s = re.sub(r"\\href\{[^}]*\}\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:url|emph|textit|textbf|texttt|textrm|textsc|textsf)\{([^}]*)\}", r"\1", s)

    # Handle accents like {\"e}, \"{e}, \"e, {\'e}, {\c{c}}, {\v{s}}
    def _replace_accent(m: re.Match[str]) -> str:
        cmd = m.group(1)
        ch = m.group(2)
        if ch == r"\i":
            ch = "i"
        comb = _ACCENT_COMBINING.get(cmd)
        if comb and len(ch) == 1:
            return unicodedata.normalize("NFC", ch + comb)
        return ch

    s = re.sub(r"\{\\([\"'`^~=.])(?:\{(\\i|[A-Za-z])\}|(\\i|[A-Za-z]))\}",
               lambda m: _replace_accent(re.match(r"(.)(.+)", m.group(1) + (m.group(2) or m.group(3)))), s)
    s = re.sub(r"\\([\"'`^~=.])\{(\\i|[A-Za-z])\}", _replace_accent, s)
    s = re.sub(r"\\([\"'`^~=.])([A-Za-z])", _replace_accent, s)
    s = re.sub(r"\{\\([uvHckr])\s*\{?([A-Za-z])\}?\}", _replace_accent, s)
    s = re.sub(r"\\([uvHckr])\{([A-Za-z])\}", _replace_accent, s)

    for pat, repl in _LATEX_SPECIALS:
        s = re.sub(pat, repl, s)

    # Remove remaining grouping braces while preserving content
    s = s.replace("{", "").replace("}", "")
    # Normalize dashes & whitespace
    s = s.replace("---", "—").replace("--", "–")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalize_doi(raw: str) -> str:
    if not raw:
        return ""
    s = clean_latex_text(raw).strip()
    m = _DOI_RE.search(s)
    if not m:
        return ""
    doi = m.group(1).rstrip(".,;)")
    return doi


def extract_arxiv_id(fields: dict[str, str]) -> str:
    """Extract arXiv identifier from eprint, doi, url, journal, or howpublished."""
    eprint = clean_latex_text(fields.get("eprint", "")).strip()
    archive = clean_latex_text(fields.get("archiveprefix", "")).lower()
    if eprint:
        if "arxiv" in archive or re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", eprint):
            return re.sub(r"^arxiv:", "", eprint, flags=re.I)
        for pat in _ARXIV_PATTERNS:
            m = pat.search(eprint)
            if m:
                return m.group(1)

    for key in ("url", "doi", "journal", "booktitle", "howpublished", "note"):
        val = fields.get(key, "")
        if not val:
            continue
        for pat in _ARXIV_PATTERNS:
            m = pat.search(val)
            if m:
                return m.group(1)
    return ""


def split_authors(raw_author: str) -> list[str]:
    """Split a BibTeX author field on top-level 'and' (case-insensitive) and clean names."""
    if not raw_author:
        return []
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    i = 0
    n = len(raw_author)
    while i < n:
        ch = raw_author[i]
        if ch == "{":
            depth += 1
            buf.append(ch)
            i += 1
        elif ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
        elif depth == 0 and raw_author[i:i + 5].lower() in (" and ", "\nand ", " and\n", "\tand ", " and\t", "\nand\n"):
            # check boundary carefully using regex at current index
            m = re.match(r"\s+and\s+", raw_author[i:], flags=re.I)
            if m:
                parts.append("".join(buf))
                buf = []
                i += m.end()
                continue
            buf.append(ch)
            i += 1
        else:
            if depth == 0 and ch.isspace():
                m = re.match(r"\s+and\s+", raw_author[i:], flags=re.I)
                if m:
                    parts.append("".join(buf))
                    buf = []
                    i += m.end()
                    continue
            buf.append(ch)
            i += 1
    if buf:
        parts.append("".join(buf))

    cleaned: list[str] = []
    for p in parts:
        name = clean_latex_text(p).strip()
        if not name:
            continue
        if name.lower() == "others":
            cleaned.append("et al.")
            continue
        # Convert "Last, First" -> "First Last" for consistent display
        if "," in name:
            segs = [seg.strip() for seg in name.split(",")]
            if len(segs) == 2 and segs[1]:
                name = f"{segs[1]} {segs[0]}"
            elif len(segs) == 3 and segs[2]:
                name = f"{segs[2]} {segs[0]} {segs[1]}"
        cleaned.append(re.sub(r"\s+", " ", name).strip())
    return cleaned


def _parse_value(text: str, pos: int, strings: dict[str, str]) -> tuple[str, int]:
    """Parse a BibTeX field value supporting {...}, \"...\", bare tokens, and # concatenation."""
    n = len(text)
    chunks: list[str] = []
    while pos < n:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            break
        ch = text[pos]
        if ch == "{":
            depth = 1
            pos += 1
            start = pos
            while pos < n and depth > 0:
                c = text[pos]
                if c == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                pos += 1
            chunks.append(text[start:pos - 1] if depth == 0 else text[start:pos])
        elif ch == '"':
            pos += 1
            start = pos
            depth = 0
            while pos < n:
                c = text[pos]
                if c == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth = max(0, depth - 1)
                elif c == '"' and depth == 0:
                    pos += 1
                    break
                pos += 1
            chunks.append(text[start:pos - 1])
        else:
            start = pos
            while pos < n and text[pos] not in ",}#)\r\n":
                pos += 1
            token = text[start:pos].strip()
            chunks.append(strings.get(token.lower(), token))

        while pos < n and text[pos].isspace():
            pos += 1
        if pos < n and text[pos] == "#":
            pos += 1
            continue
        break
    return "".join(chunks).strip(), pos


def parse_bibtex_text(
    text: str,
    project_id: str = "default",
    source_bib: str = "",
) -> list[ReferenceEntry]:
    """Parse raw BibTeX content into ReferenceEntry objects, tolerant of comments and quirks."""
    entries: list[ReferenceEntry] = []
    strings = dict(STANDARD_STRINGS)
    n = len(text)
    pos = 0
    seen_keys: dict[str, int] = {}

    while pos < n:
        at = text.find("@", pos)
        if at == -1:
            break
        # Ignore @ inside line comments starting with %
        line_start = text.rfind("\n", 0, at) + 1
        line_prefix = text[line_start:at]
        if "%" in line_prefix and not re.search(r"\\\%", line_prefix):
            pos = at + 1
            continue

        m = re.match(r"@([A-Za-z][A-Za-z0-9_-]*)\s*([{(])", text[at:])
        if not m:
            pos = at + 1
            continue

        entry_type = m.group(1).lower()
        open_delim = m.group(2)
        close_delim = "}" if open_delim == "{" else ")"
        body_start = at + m.end()

        # Find matching outer delimiter
        depth = 1
        i = body_start
        in_quote = False
        while i < n and depth > 0:
            c = text[i]
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == '"' and depth == 1:
                in_quote = not in_quote
            elif not in_quote:
                if c == open_delim:
                    depth += 1
                elif c == close_delim:
                    depth -= 1
            i += 1
        raw_entry = text[at:i].strip()
        body = text[body_start:i - 1] if depth == 0 else text[body_start:i]
        pos = i

        if entry_type in ("comment", "preamble"):
            continue
        if entry_type == "string":
            sm = re.match(r"\s*([A-Za-z0-9_-]+)\s*=\s*", body)
            if sm:
                val, _ = _parse_value(body, sm.end(), strings)
                strings[sm.group(1).lower()] = val
            continue

        # Parse citation key before first comma
        comma = body.find(",")
        if comma == -1:
            continue
        cite_key = body[:comma].strip()
        if not cite_key:
            continue

        fields: dict[str, str] = {}
        fpos = comma + 1
        bn = len(body)
        while fpos < bn:
            while fpos < bn and body[fpos] in " \t\r\n,":
                fpos += 1
            if fpos >= bn:
                break
            fm = re.match(r"([A-Za-z0-9_:-]+)\s*=\s*", body[fpos:])
            if not fm:
                # Skip unexpected junk to next newline or comma
                nxt = body.find("\n", fpos)
                fpos = nxt + 1 if nxt != -1 else bn
                continue
            fname = fm.group(1).lower()
            fpos += fm.end()
            fval, fpos = _parse_value(body, fpos, strings)
            fields[fname] = fval

        # Handle duplicate cite_key within same parse cleanly
        base_key = cite_key
        if base_key in seen_keys:
            seen_keys[base_key] += 1
            unique_id_key = f"{base_key}__dup{seen_keys[base_key]}"
        else:
            seen_keys[base_key] = 0
            unique_id_key = base_key

        entry = build_reference_entry(
            project_id=project_id,
            cite_key=cite_key,
            unique_id=f"{project_id}:{unique_id_key}",
            entry_type=entry_type,
            fields=fields,
            raw_bibtex=raw_entry,
            source_bib=source_bib,
        )
        entries.append(entry)

    audit_references(entries)
    return entries


def parse_bibtex_file(
    path: Path,
    project_id: str = "default",
    relative_name: str = "",
) -> list[ReferenceEntry]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    return parse_bibtex_text(raw, project_id=project_id, source_bib=relative_name or path.name)


def build_reference_entry(
    project_id: str,
    cite_key: str,
    entry_type: str,
    fields: dict[str, str],
    raw_bibtex: str = "",
    source_bib: str = "",
    unique_id: str = "",
) -> ReferenceEntry:
    title = clean_latex_text(fields.get("title", ""))
    authors = split_authors(fields.get("author", "") or fields.get("editor", ""))
    year_raw = clean_latex_text(fields.get("year", ""))
    ym = re.search(r"\b(19|20)\d{2}\b", year_raw)
    year = ym.group(0) if ym else year_raw

    venue = clean_latex_text(
        fields.get("journal")
        or fields.get("booktitle")
        or fields.get("series")
        or fields.get("publisher")
        or fields.get("school")
        or fields.get("institution")
        or fields.get("howpublished")
        or ""
    )
    doi = normalize_doi(fields.get("doi", "") or fields.get("url", ""))
    arxiv_id = extract_arxiv_id(fields)
    url = clean_latex_text(fields.get("url", "")).strip()
    if not url and fields.get("howpublished", ""):
        um = re.search(r"https?://[^\s}]+", fields["howpublished"])
        if um:
            url = um.group(0)
    if not url and doi:
        url = f"https://doi.org/{doi}"

    abstract = clean_latex_text(fields.get("abstract", ""))
    abstract = re.sub(r"^Abstract[:\s]+", "", abstract, flags=re.I)

    kw_raw = clean_latex_text(fields.get("keywords", ""))
    keywords = [k.strip() for k in re.split(r"[,;]", kw_raw) if k.strip()] if kw_raw else []

    ref = ReferenceEntry(
        id=unique_id or f"{project_id}:{cite_key}",
        project_id=project_id,
        cite_key=cite_key,
        entry_type=entry_type.lower(),
        title=title,
        authors=authors,
        year=year,
        venue=venue,
        volume=clean_latex_text(fields.get("volume", "")),
        number=clean_latex_text(fields.get("number", "") or fields.get("issue", "")),
        pages=clean_latex_text(fields.get("pages", "")),
        doi=doi,
        arxiv_id=arxiv_id,
        url=url,
        abstract=abstract,
        keywords=keywords,
        source_bib=source_bib,
        raw_fields=dict(fields),
        raw_bibtex=raw_bibtex or format_bibtex_entry_from_fields(entry_type, cite_key, fields),
    )
    ref.quality_issues = compute_quality_issues(ref)
    return ref


def normalize_title_for_match(title: str) -> str:
    s = unicodedata.normalize("NFKD", title or "").lower()
    s = re.sub(r"[^a-z0-9가-힣]+", "", s)
    return s


def compute_quality_issues(ref: ReferenceEntry) -> list[str]:
    issues: list[str] = []
    if not ref.title:
        issues.append("제목 누락")
    if not ref.authors:
        issues.append("저자 누락")
    if not ref.year or not re.fullmatch(r"(19|20)\d{2}", ref.year):
        issues.append("연도 누락/확인 필요")
    if not ref.venue and ref.entry_type not in ("misc", "unpublished", "online"):
        issues.append("학회/저널 누락")
    if not ref.doi and not ref.arxiv_id and ref.entry_type in ("article", "inproceedings"):
        issues.append("DOI/arXiv 누락")
    if not ref.abstract:
        issues.append("초록 누락")
    return issues


def audit_references(entries: list[ReferenceEntry]) -> None:
    """Detect duplicates (by DOI or normalized title) and refresh quality issues."""
    seen_doi: dict[str, str] = {}
    seen_title: dict[str, str] = {}
    for ref in entries:
        ref.duplicate_of = ""
        ref.quality_issues = compute_quality_issues(ref)
        doi_norm = ref.doi.lower().strip()
        title_norm = normalize_title_for_match(ref.title)
        if doi_norm:
            if doi_norm in seen_doi and seen_doi[doi_norm] != ref.cite_key:
                ref.duplicate_of = seen_doi[doi_norm]
                ref.quality_issues.append(f"중복 의심 ({ref.duplicate_of})")
            else:
                seen_doi[doi_norm] = ref.cite_key
        if not ref.duplicate_of and len(title_norm) >= 14:
            if title_norm in seen_title and seen_title[title_norm] != ref.cite_key:
                ref.duplicate_of = seen_title[title_norm]
                ref.quality_issues.append(f"중복 의심 ({ref.duplicate_of})")
            else:
                seen_title[title_norm] = ref.cite_key


_FIELD_ORDER = [
    "author", "editor", "title", "booktitle", "journal", "series",
    "year", "month", "volume", "number", "pages", "publisher", "address",
    "organization", "school", "institution", "doi", "eprint", "archiveprefix",
    "primaryclass", "url", "howpublished", "isbn", "issn", "keywords", "note", "abstract",
]


def _protect_title_acronyms(title: str) -> str:
    """Protect all-caps acronyms (like GPU, RTX, 3D, BVH, CUDA) in clean BibTeX output."""
    if "{" in title and "}" in title:
        return title
    return re.sub(r"\b([A-Z0-9]{2,}[A-Za-z0-9-]*)\b", lambda m: "{" + m.group(1) + "}" if any(c.isupper() for c in m.group(1)) and sum(c.isupper() for c in m.group(1)) >= 2 else m.group(1), title)


def format_bibtex_entry_from_fields(entry_type: str, cite_key: str, fields: dict[str, str]) -> str:
    ordered_keys = [k for k in _FIELD_ORDER if k in fields and str(fields[k]).strip()]
    extra_keys = sorted(k for k in fields if k not in ordered_keys and str(fields[k]).strip())
    lines = [f"@{entry_type}{{{cite_key},"]
    all_keys = ordered_keys + extra_keys
    for idx, key in enumerate(all_keys):
        val = str(fields[key]).strip()
        if key == "pages":
            val = re.sub(r"(?<=\d)\s*[-–]\s*(?=\d)", "--", val)
        comma = "," if idx < len(all_keys) - 1 else ""
        lines.append(f"  {key:<13} = {{{val}}}{comma}")
    lines.append("}")
    return "\n".join(lines)


def format_clean_bibtex(ref: ReferenceEntry, include_abstract: bool = False) -> str:
    """Serialize a ReferenceEntry into standardized, clean BibTeX."""
    fields = dict(ref.raw_fields)
    if ref.authors and "author" not in fields:
        fields["author"] = " and ".join(ref.authors)
    if ref.title:
        fields["title"] = fields.get("title") or _protect_title_acronyms(ref.title)
    if ref.year:
        fields["year"] = ref.year
    if ref.venue:
        if ref.entry_type == "inproceedings":
            fields["booktitle"] = fields.get("booktitle") or ref.venue
        elif ref.entry_type == "article":
            fields["journal"] = fields.get("journal") or ref.venue
        elif "journal" not in fields and "booktitle" not in fields:
            fields["howpublished"] = fields.get("howpublished") or ref.venue
    if ref.volume:
        fields["volume"] = ref.volume
    if ref.number:
        fields["number"] = ref.number
    if ref.pages:
        fields["pages"] = ref.pages
    if ref.doi:
        fields["doi"] = ref.doi
    if ref.arxiv_id:
        fields["eprint"] = ref.arxiv_id
        fields["archiveprefix"] = fields.get("archiveprefix") or "arXiv"
    if ref.url:
        fields["url"] = ref.url
    if include_abstract and ref.abstract:
        fields["abstract"] = ref.abstract
    elif not include_abstract:
        fields.pop("abstract", None)

    return format_bibtex_entry_from_fields(ref.entry_type or "article", ref.cite_key, fields)


def export_clean_bibtex_library(
    entries: Iterable[ReferenceEntry],
    deduplicate: bool = True,
    cited_only: bool = False,
    include_abstract: bool = False,
    sort_by: str = "cite_key",
) -> str:
    """Export a clean, sorted, optionally deduplicated .bib document."""
    items = list(entries)
    if cited_only:
        items = [r for r in items if r.cited_count > 0]
    if deduplicate:
        items = [r for r in items if not r.duplicate_of]

    if sort_by == "year":
        items.sort(key=lambda r: (r.year or "0000", r.cite_key.lower()), reverse=True)
    elif sort_by == "author":
        items.sort(key=lambda r: (r.first_author_surname.lower(), r.year or "0000"))
    else:
        items.sort(key=lambda r: r.cite_key.lower())

    header = (
        "% Generated by CiteLens — Cleaned & Normalized BibTeX Library\n"
        f"% Entries: {len(items)}\n\n"
    )
    return header + "\n\n".join(format_clean_bibtex(r, include_abstract=include_abstract) for r in items) + "\n"


def _author_apa(name: str) -> str:
    if name == "et al.":
        return "et al."
    parts = name.split()
    if len(parts) <= 1:
        return name
    last = parts[-1]
    initials = " ".join(f"{p[0]}." for p in parts[:-1] if p)
    return f"{last}, {initials}"


def _author_ieee(name: str) -> str:
    if name == "et al.":
        return "et al."
    parts = name.split()
    if len(parts) <= 1:
        return name
    last = parts[-1]
    initials = " ".join(f"{p[0]}." for p in parts[:-1] if p)
    return f"{initials} {last}"


def format_citation(ref: ReferenceEntry, style: str = "APA") -> str:
    """EndNote-style citation formatting: APA, IEEE, ACM, BibTeX, LaTeX."""
    st = style.upper()
    if st == "LATEX":
        return f"\\cite{{{ref.cite_key}}}"
    if st == "BIBTEX":
        return format_clean_bibtex(ref, include_abstract=False)

    title = ref.title or "(Untitled)"
    year = ref.year or "n.d."
    venue = ref.venue
    vol = ref.volume
    num = ref.number
    pages = ref.pages.replace("--", "–") if ref.pages else ""
    doi_str = f"https://doi.org/{ref.doi}" if ref.doi else (ref.url or "")

    if st == "APA":
        apa_authors = [_author_apa(a) for a in ref.authors]
        if not apa_authors:
            auth_txt = "(Unknown Author)"
        elif len(apa_authors) == 1:
            auth_txt = apa_authors[0]
        elif len(apa_authors) <= 6:
            auth_txt = ", ".join(apa_authors[:-1]) + ", & " + apa_authors[-1]
        else:
            auth_txt = ", ".join(apa_authors[:6]) + ", ... " + apa_authors[-1]
        venue_part = venue
        if vol:
            venue_part += f", {vol}" + (f"({num})" if num else "")
        if pages:
            venue_part += f", {pages}"
        parts = [f"{auth_txt} ({year}).", f"{title}."]
        if venue_part:
            parts.append(f"{venue_part}.")
        if doi_str:
            parts.append(doi_str)
        return " ".join(parts)

    if st == "IEEE":
        ieee_authors = [_author_ieee(a) for a in ref.authors]
        if not ieee_authors:
            auth_txt = "Unknown Author"
        elif len(ieee_authors) == 1:
            auth_txt = ieee_authors[0]
        elif len(ieee_authors) <= 6:
            auth_txt = ", ".join(ieee_authors[:-1]) + ", and " + ieee_authors[-1]
        else:
            auth_txt = f"{ieee_authors[0]} et al."
        parts = [f'{auth_txt}, "{title},"']
        if venue:
            prefix = "in " if ref.entry_type == "inproceedings" else ""
            parts.append(f"{prefix}{venue},")
        if vol:
            parts.append(f"vol. {vol},")
        if num:
            parts.append(f"no. {num},")
        if pages:
            parts.append(f"pp. {pages},")
        parts.append(f"{year}.")
        if ref.doi:
            parts.append(f"doi: {ref.doi}.")
        return " ".join(parts)

    if st == "ACM":
        if not ref.authors:
            auth_txt = "Unknown Author"
        elif len(ref.authors) == 1:
            auth_txt = ref.authors[0]
        elif len(ref.authors) == 2:
            auth_txt = f"{ref.authors[0]} and {ref.authors[1]}"
        else:
            auth_txt = ", ".join(ref.authors[:-1]) + ", and " + ref.authors[-1]
        parts = [f"{auth_txt}. {year}.", f"{title}."]
        if venue:
            v = f"In {venue}" if ref.entry_type == "inproceedings" else venue
            if vol:
                v += f" {vol}" + (f", {num}" if num else "")
            if pages:
                v += f", {pages}"
            parts.append(v + ".")
        if doi_str:
            parts.append(doi_str)
        return " ".join(parts)

    return format_citation(ref, "APA")


def project_id_for_path(root: Path) -> str:
    canonical = str(root.resolve()).lower()
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]
