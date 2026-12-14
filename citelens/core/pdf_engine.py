"""PyMuPDF-based document engine: structured passage extraction, precision quote grounding, rendering, and annotated PDF export."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

try:
    import pymupdf
except ImportError:  # pragma: no cover
    import fitz as pymupdf  # type: ignore

from citelens.models import HIGHLIGHT_CATEGORIES, HighlightSpan

_HEADING_NUMBER_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?("
    r"abstract|introduction|background|related\s+work|preliminaries|overview|"
    r"method(?:ology|s)?|approach|algorithm|architecture|framework|design|implementation|"
    r"experiments?|evaluation|results?|ablation|analysis|discussion|limitations?|"
    r"future\s+work|conclusion(?:s)?|acknowledg(?:e)?ments?|references?|appendix)\b",
    re.I,
)
_NUMBERED_SECTION_RE = re.compile(r"^(?:\d+(?:\.\d+){0,2}|[IVX]+)\.?\s+[A-Z][A-Za-z0-9\s\-:,/]{2,70}$")

# Abbreviations that should NOT end a sentence
_ABBREV_RE = re.compile(
    r"\b(?:fig|figs|eq|eqs|sec|secs|tab|tabs|al|e\.g|i\.e|vs|etc|dr|prof|mr|ms|inc|no|vol|pp|ref|refs|cf|approx)\.$",
    re.I,
)


@dataclass
class PassageUnit:
    passage_id: str  # e.g. "P1-S3"
    page: int  # 1-indexed
    section: str
    text: str
    rects: list[list[float]]  # [[x0, y0, x1, y1], ...] in PDF points
    is_heading: bool = False
    block_idx: int = 0


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _normalize_token(tok: str) -> str:
    s = unicodedata.normalize("NFKD", tok).lower()
    # Expand common PDF ligatures
    s = s.replace("\ufb01", "fi").replace("\ufb02", "fl").replace("\ufb00", "ff").replace("\ufb03", "ffi").replace("\ufb04", "ffl")
    return re.sub(r"[^a-z0-9가-힣]+", "", s)


def merge_line_rects(rects: list[list[float]], y_tol: float = 4.0, x_gap: float = 16.0) -> list[list[float]]:
    """Merge word/span rectangles sitting on the same visual line into crisp highlight strips."""
    if not rects:
        return []
    ordered = sorted(rects, key=lambda r: (round(r[1] / max(y_tol, 1.0)), r[0]))
    merged: list[list[float]] = [list(ordered[0])]
    for r in ordered[1:]:
        prev = merged[-1]
        same_line = abs(r[1] - prev[1]) <= y_tol and abs(r[3] - prev[3]) <= y_tol + 3.0
        close_x = r[0] <= prev[2] + x_gap and r[2] >= prev[0] - 4.0
        if same_line and close_x:
            prev[0] = min(prev[0], r[0])
            prev[1] = min(prev[1], r[1])
            prev[2] = max(prev[2], r[2])
            prev[3] = max(prev[3], r[3])
        else:
            merged.append(list(r))
    return [[round(v, 2) for v in m] for m in merged]


def _split_sentences_with_spans(text: str) -> list[tuple[int, int, str]]:
    """Split block text into sentences, returning (start_char, end_char, sentence_text)."""
    if not text.strip():
        return []
    results: list[tuple[int, int, str]] = []
    start = 0
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in ".!?":
            # Look ahead: must be end of string or followed by whitespace + uppercase/digit/quote
            nxt = i + 1
            while nxt < n and text[nxt] in '"\')]':
                nxt += 1
            is_end = nxt >= n or (
                text[nxt].isspace()
                and (nxt + 1 >= n or text[nxt + 1].isupper() or text[nxt + 1].isdigit() or text[nxt + 1] in '(["\u201c')
            )
            if is_end:
                cand = text[start:nxt].strip()
                # Skip abbreviations & decimals like "3.14" or "Fig."
                prev_word_ok = not _ABBREV_RE.search(text[max(0, i - 12):i + 1])
                not_decimal = not (ch == "." and i > 0 and i + 1 < n and text[i - 1].isdigit() and text[i + 1].isdigit())
                if prev_word_ok and not_decimal and len(cand) >= 18:
                    results.append((start, nxt, cand))
                    start = nxt
                    while start < n and text[start].isspace():
                        start += 1
                    i = start
                    continue
        i += 1
    rem = text[start:].strip()
    if rem:
        if results and len(rem) < 20:
            ps, _, pt = results[-1]
            results[-1] = (ps, n, (pt + " " + rem).strip())
        else:
            results.append((start, n, rem))
    return results


class PDFDocumentEngine:
    """Wrapper around a PyMuPDF document providing structured reading, grounding, and rendering."""

    def __init__(self, pdf_path: str | Path):
        self.pdf_path = Path(pdf_path)
        if not self.pdf_path.is_file():
            raise FileNotFoundError(f"PDF 파일을 찾을 수 없습니다: {self.pdf_path}")
        self.doc = pymupdf.open(str(self.pdf_path))
        self._passages: list[PassageUnit] | None = None
        self._passage_map: dict[str, PassageUnit] = {}
        self._words_cache: dict[int, list[tuple]] = {}

    def close(self) -> None:
        try:
            self.doc.close()
        except Exception:
            pass

    @property
    def page_count(self) -> int:
        return len(self.doc)

    def page_size(self, page_num: int) -> tuple[float, float]:
        """Return (width, height) in PDF points for 1-indexed page_num."""
        rect = self.doc[page_num - 1].rect
        return float(rect.width), float(rect.height)

    def get_toc(self) -> list[tuple[int, str, int]]:
        """Return PDF outline entries as [(level, title, page_1_indexed), ...]."""
        toc = self.doc.get_toc(simple=True) or []
        return [(int(lvl), str(title).strip(), max(1, int(pg))) for lvl, title, pg in toc]

    def get_page_words(self, page_num: int) -> list[tuple]:
        if page_num not in self._words_cache:
            self._words_cache[page_num] = self.doc[page_num - 1].get_text("words", sort=True)
        return self._words_cache[page_num]

    def extract_passages(self, max_pages: int = 80) -> list[PassageUnit]:
        """Extract structured section-aware PassageUnits with exact bounding rects."""
        if self._passages is not None:
            return self._passages

        passages: list[PassageUnit] = []
        current_section = "Title / Abstract"
        in_references = False

        # Estimate body font size from first few pages
        font_sizes: list[float] = []
        sample_pages = min(len(self.doc), 4)
        for pno in range(sample_pages):
            pdict = self.doc[pno].get_text("dict")
            for b in pdict.get("blocks", []):
                if b.get("type") != 0:
                    continue
                for line in b.get("lines", []):
                    for span in line.get("spans", []):
                        txt = span.get("text", "").strip()
                        if len(txt) >= 12:
                            font_sizes.append(round(float(span.get("size", 10.0)), 1))
        body_size = sorted(font_sizes)[len(font_sizes) // 2] if font_sizes else 10.0

        total_pages = min(len(self.doc), max_pages)
        for p_idx in range(total_pages):
            page_num = p_idx + 1
            page = self.doc[p_idx]
            pdict = page.get_text("dict", sort=True)
            sent_counter = 0

            for b_idx, block in enumerate(pdict.get("blocks", [])):
                if block.get("type") != 0:
                    continue
                lines = block.get("lines", [])
                if not lines:
                    continue

                # Build block text while tracking line char ranges & bounding rects
                line_records: list[tuple[int, int, list[float], str]] = []
                max_span_size = 0.0
                bold_chars = 0
                total_chars = 0
                text_parts: list[str] = []
                cursor = 0

                for line in lines:
                    l_bbox = [float(v) for v in line.get("bbox", [0, 0, 0, 0])]
                    l_texts: list[str] = []
                    for span in line.get("spans", []):
                        stxt = span.get("text", "")
                        if stxt:
                            l_texts.append(stxt)
                            sz = float(span.get("size", 10.0))
                            max_span_size = max(max_span_size, sz)
                            flags = int(span.get("flags", 0))
                            total_chars += len(stxt.strip())
                            if flags & 16:  # bold bit
                                bold_chars += len(stxt.strip())
                    l_str = "".join(l_texts).strip()
                    if not l_str:
                        continue
                    # De-hyphenate wrapped line endings cleanly
                    if text_parts and text_parts[-1].endswith("-") and len(text_parts[-1]) > 2 and l_str[0].islower():
                        text_parts[-1] = text_parts[-1][:-1]
                        cursor -= 1
                        sep = ""
                    else:
                        sep = " " if text_parts else ""
                    if sep:
                        text_parts.append(sep)
                        cursor += len(sep)
                    start_c = cursor
                    text_parts.append(l_str)
                    cursor += len(l_str)
                    line_records.append((start_c, cursor, l_bbox, l_str))

                block_text = re.sub(r"\s+", " ", "".join(text_parts)).strip()
                if len(block_text) < 4:
                    continue

                # Detect section headings
                is_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.6
                looks_like_heading = (
                    len(block_text) <= 95
                    and (
                        bool(_HEADING_NUMBER_RE.match(block_text))
                        or bool(_NUMBERED_SECTION_RE.match(block_text))
                        or (max_span_size >= body_size + 1.4 and is_bold and not block_text.endswith("."))
                    )
                )
                if looks_like_heading and page_num >= 1:
                    cleaned_h = block_text.strip()
                    # Avoid mistaking page headers/numbers or figure captions for sections
                    if not re.match(r"^(?:fig(?:ure)?|table|algorithm)\s*\d", cleaned_h, re.I):
                        current_section = cleaned_h
                        if re.match(r"^(?:\d+\.?\s+)?references?\b", cleaned_h, re.I):
                            in_references = True
                        sent_counter += 1
                        pid = f"P{page_num}-S{sent_counter}"
                        unit = PassageUnit(
                            passage_id=pid,
                            page=page_num,
                            section=current_section,
                            text=cleaned_h,
                            rects=merge_line_rects([lr[2] for lr in line_records]),
                            is_heading=True,
                            block_idx=b_idx,
                        )
                        passages.append(unit)
                        continue

                if in_references:
                    continue

                # Skip tiny running headers/footers/page numbers
                if len(block_text) < 24 and (block_text.isdigit() or max_span_size < body_size - 1.5):
                    continue

                # Split block into sentences & map each sentence to overlapping line rects
                raw_joined = "".join(text_parts)
                sentences = _split_sentences_with_spans(raw_joined)
                for s_start, s_end, s_text in sentences:
                    s_clean = re.sub(r"\s+", " ", s_text).strip()
                    if len(s_clean) < 18:
                        continue
                    # Map sentence char range to overlapping line bounding boxes
                    s_rects: list[list[float]] = []
                    for l_start, l_end, l_bbox, _ in line_records:
                        if l_end > s_start and l_start < s_end:
                            s_rects.append(l_bbox)
                    if not s_rects:
                        s_rects = [line_records[0][2]]
                    sent_counter += 1
                    pid = f"P{page_num}-S{sent_counter}"
                    unit = PassageUnit(
                        passage_id=pid,
                        page=page_num,
                        section=current_section,
                        text=s_clean,
                        rects=merge_line_rects(s_rects),
                        is_heading=False,
                        block_idx=b_idx,
                    )
                    passages.append(unit)

        self._passages = passages
        self._passage_map = {u.passage_id: u for u in passages}
        return passages

    def get_passage(self, passage_id: str) -> PassageUnit | None:
        if self._passages is None:
            self.extract_passages()
        cleaned = re.sub(r"[\[\]\s]", "", (passage_id or "")).upper()
        return self._passage_map.get(cleaned)

    def resolve_passage_range(self, start_raw: str, end_raw: str = "") -> list[PassageUnit]:
        """Parse passage IDs such as 'P3-S4', '[P3-S4]', 'P3-S4~P3-S6', 'P3-S4, P3-S5', or start+end."""
        if self._passages is None:
            self.extract_passages()
        assert self._passages is not None

        def _extract_ids(raw: str) -> list[str]:
            if not raw:
                return []
            # Support shorthand like P3-S4~S6 or P3-S4-S6
            m_short = re.search(r"P(\d+)-S(\d+)\s*[~\-–—]\s*S(\d+)", raw, re.I)
            if m_short:
                pg, s1, s2 = int(m_short.group(1)), int(m_short.group(2)), int(m_short.group(3))
                if s2 >= s1 and (s2 - s1) <= 8:
                    return [f"P{pg}-S{k}" for k in range(s1, s2 + 1)]
            m_pair = re.search(r"P(\d+)-S(\d+)\s*[~\-–—]\s*P(\d+)-S(\d+)", raw, re.I)
            if m_pair:
                p1, s1, p2, s2 = map(int, m_pair.groups())
                if p1 == p2 and s2 >= s1 and (s2 - s1) <= 8:
                    return [f"P{p1}-S{k}" for k in range(s1, s2 + 1)]
            return [f"P{p}-S{s}" for p, s in re.findall(r"P(\d+)-S(\d+)", raw, re.I)]

        ids = _extract_ids(start_raw)
        end_ids = _extract_ids(end_raw)
        if ids and end_ids:
            # Expand range from first id to last end_id if on same page
            m1 = re.fullmatch(r"P(\d+)-S(\d+)", ids[0])
            m2 = re.fullmatch(r"P(\d+)-S(\d+)", end_ids[-1])
            if m1 and m2 and m1.group(1) == m2.group(1):
                pg = int(m1.group(1))
                s1, s2 = int(m1.group(2)), int(m2.group(2))
                if s2 >= s1 and (s2 - s1) <= 8:
                    ids = [f"P{pg}-S{k}" for k in range(s1, s2 + 1)]
                else:
                    ids.extend(end_ids)
            else:
                ids.extend(end_ids)

        units: list[PassageUnit] = []
        seen: set[str] = set()
        for pid in ids:
            u = self._passage_map.get(pid)
            if u and u.passage_id not in seen:
                seen.add(u.passage_id)
                units.append(u)
        return units

    def expand_to_paragraph_window(
        self,
        passage_id: str,
        max_sentences: int = 3,
        max_chars: int = 560,
    ) -> list[PassageUnit]:
        """Expand a single target sentence to a cohesive 2-3 sentence passage within the same paragraph."""
        if self._passages is None:
            self.extract_passages()
        assert self._passages is not None
        target = self.get_passage(passage_id)
        if not target:
            return []

        idx = next((i for i, u in enumerate(self._passages) if u.passage_id == target.passage_id), -1)
        if idx < 0:
            return [target]

        window = [target]
        total_chars = len(target.text)

        # Prefer expanding forward in the same block/paragraph first, then 1 sentence backward if needed
        for nxt in range(idx + 1, min(len(self._passages), idx + max_sentences)):
            cand = self._passages[nxt]
            if cand.is_heading or cand.page != target.page or cand.block_idx != target.block_idx:
                break
            if len(window) >= max_sentences or total_chars + len(cand.text) > max_chars:
                break
            window.append(cand)
            total_chars += len(cand.text)

        if len(window) < max_sentences and idx - 1 >= 0:
            prev = self._passages[idx - 1]
            if (
                not prev.is_heading
                and prev.page == target.page
                and prev.block_idx == target.block_idx
                and total_chars + len(prev.text) <= max_chars
            ):
                window.insert(0, prev)

        return window

    def _search_quote_on_page(self, page_num: int, q_clean: str) -> tuple[list[list[float]], float, str]:
        """Search a quote on a single 1-indexed page. Returns (rects, confidence, method)."""
        if page_num < 1 or page_num > len(self.doc) or not q_clean:
            return [], 0.0, "none"

        page = self.doc[page_num - 1]

        # Handle quotes with ellipsis ("... first part ... second part ...")
        if "..." in q_clean or "…" in q_clean:
            segs = [s.strip() for s in re.split(r"\.{3,}|…", q_clean) if len(s.strip()) >= 10]
            if len(segs) >= 2:
                seg_rects: list[list[float]] = []
                confs: list[float] = []
                for seg in segs:
                    r, c, _ = self._search_quote_on_page(page_num, seg)
                    if r:
                        seg_rects.extend(r)
                        confs.append(c)
                if seg_rects:
                    return merge_line_rects(seg_rects), round(sum(confs) / len(confs), 2), "exact"

        # Tier 1: Exact PyMuPDF phrase search (supports long quotes via word-boundary chunks!)
        if len(q_clean) >= 8:
            try:
                if len(q_clean) <= 130:
                    hits = page.search_for(q_clean)
                    if hits:
                        rects = merge_line_rects([[h.x0, h.y0, h.x1, h.y1] for h in hits])
                        if rects:
                            return rects, 1.0, "exact"
                else:
                    words_q = q_clean.split()
                    chunks: list[str] = []
                    cur_w: list[str] = []
                    cur_len = 0
                    for w in words_q:
                        if cur_len + len(w) + 1 > 105 and cur_w:
                            chunks.append(" ".join(cur_w))
                            cur_w = [w]
                            cur_len = len(w)
                        else:
                            cur_w.append(w)
                            cur_len += len(w) + 1
                    if cur_w:
                        chunks.append(" ".join(cur_w))

                    all_hits = []
                    matched_chunks = 0
                    for ch in chunks:
                        if len(ch) < 6:
                            continue
                        ch_hits = page.search_for(ch)
                        if ch_hits:
                            matched_chunks += 1
                            all_hits.extend(ch_hits)
                    if all_hits and matched_chunks >= max(1, len(chunks) - 1):
                        if len(all_hits) > 1:
                            ys = sorted(h.y0 for h in all_hits)
                            med_y = ys[len(ys) // 2]
                            all_hits = [h for h in all_hits if abs(h.y0 - med_y) <= 220.0]
                        rects = merge_line_rects([[h.x0, h.y0, h.x1, h.y1] for h in all_hits])
                        if rects:
                            return rects, 0.98, "exact"
            except Exception:
                pass

        # Tier 2: Normalized token sliding-window alignment over page words (handles hyphenation & OCR drift)
        q_tokens = [_normalize_token(t) for t in re.split(r"[\s\-–—/]+", q_clean) if _normalize_token(t)]
        if len(q_tokens) >= 3:
            words = self.get_page_words(page_num)
            w_tokens = [_normalize_token(w[4]) for w in words]
            indexed = [(idx, tok) for idx, tok in enumerate(w_tokens) if tok]
            n_words = len(indexed)
            q_len = len(q_tokens)
            q_set = set(q_tokens)

            if n_words >= 3:
                best_score = 0.0
                best_span: tuple[int, int] | None = None
                win_max = min(n_words, max(q_len + 10, int(q_len * 1.45) + 6))

                # Anchor at first 6 tokens OR distinctive long tokens
                distinctive = sorted({t for t in q_tokens if len(t) >= 6}, key=len, reverse=True)[:4]
                anchors = set(q_tokens[:6]) | set(distinctive)
                candidate_starts = [i for i, (_, tok) in enumerate(indexed) if tok in anchors]
                if not candidate_starts:
                    candidate_starts = list(range(0, n_words, max(1, q_len // 3)))

                for start_i in candidate_starts:
                    end_i = min(n_words, start_i + win_max)
                    window_toks = [indexed[k][1] for k in range(start_i, end_i)]
                    qi = 0
                    matched_positions: list[int] = []
                    last_y: float | None = None
                    for offset, wtok in enumerate(window_toks):
                        w_y = float(words[indexed[start_i + offset][0]][1])
                        if last_y is not None and abs(w_y - last_y) > 56.0:
                            break
                        if qi < q_len and wtok == q_tokens[qi]:
                            matched_positions.append(start_i + offset)
                            last_y = w_y
                            qi += 1
                        elif wtok in q_set:
                            for skip in range(1, min(6, q_len - qi)):
                                if wtok == q_tokens[qi + skip]:
                                    matched_positions.append(start_i + offset)
                                    last_y = w_y
                                    qi = qi + skip + 1
                                    break
                    if not matched_positions:
                        continue
                    seq_ratio = len(matched_positions) / q_len
                    span_start = matched_positions[0]
                    span_end = matched_positions[-1] + 1
                    density = len(matched_positions) / max(1, span_end - span_start)
                    score = 0.72 * seq_ratio + 0.28 * density
                    if score > best_score:
                        best_score = score
                        best_span = (span_start, span_end)

                if best_span and best_score >= 0.42:
                    raw_rects = [
                        [float(words[indexed[k][0]][0]), float(words[indexed[k][0]][1]),
                         float(words[indexed[k][0]][2]), float(words[indexed[k][0]][3])]
                        for k in range(best_span[0], best_span[1])
                    ]
                    merged = merge_line_rects(raw_rects)
                    if merged:
                        return merged, round(min(0.96, best_score), 2), "fuzzy"

        return [], 0.0, "none"

    def find_quote_rects(
        self,
        page_num: int,
        quote: str,
        fallback_passage_id: str = "",
    ) -> tuple[list[list[float]], float]:
        """Backwards-compatible single-page lookup with smart fallback."""
        _, rects, conf, _, _ = self.ground_evidence(
            page_num=page_num,
            quote=quote,
            passage_id=fallback_passage_id,
        )
        return rects, conf

    def ground_evidence(
        self,
        page_num: int,
        quote: str,
        passage_id: str = "",
        end_passage_id: str = "",
        hint_text: str = "",
    ) -> tuple[int, list[list[float]], float, str, str]:
        """Bulletproof multi-tier evidence grounding.

        Returns (resolved_page, rects, confidence, match_method, resolved_section).
        Guarantees real highlight coordinates whenever the PDF has extractable text.
        """
        if self._passages is None:
            self.extract_passages()
        assert self._passages is not None

        q_clean = re.sub(r"\s+", " ", (quote or "").strip())
        range_units = self.resolve_passage_range(passage_id, end_passage_id)

        # Preferred page from valid passage_id first, then explicit page_num
        target_page = range_units[0].page if range_units else max(1, min(len(self.doc), page_num or 1))
        resolved_section = range_units[0].section if range_units else f"Page {target_page}"

        # Tier A: Multi-sentence explicit passage range -> union exact passage rects!
        if len(range_units) >= 2:
            same_page_units = [u for u in range_units if u.page == target_page]
            combined_rects = merge_line_rects([r for u in same_page_units for r in u.rects])
            if combined_rects:
                return target_page, combined_rects, 0.96, "range", resolved_section

        # Tier B: Direct/fuzzy quote search on target_page
        if q_clean:
            rects, conf, method = self._search_quote_on_page(target_page, q_clean)
            if rects:
                return target_page, rects, conf, method, resolved_section

        # Tier C: Single valid passage_id -> use its exact rects (expanding if quote is longer than 1 sentence)
        if len(range_units) == 1:
            u = range_units[0]
            if len(q_clean) > len(u.text) + 35:
                win = self.expand_to_paragraph_window(u.passage_id, max_sentences=3, max_chars=max(560, len(q_clean) + 120))
                rects = merge_line_rects([r for w in win for r in w.rects])
            else:
                rects = u.rects
            if rects:
                return u.page, rects, 0.88, "range", u.section

        # Tier D: Cross-page search (fixes printed-page vs PDF-page offset like pages 7--13!)
        if len(q_clean) >= 16:
            probe_order: list[int] = []
            for delta in (-1, 1, -2, 2):
                p = target_page + delta
                if 1 <= p <= len(self.doc) and p != target_page:
                    probe_order.append(p)
            for p in range(1, len(self.doc) + 1):
                if p != target_page and p not in probe_order:
                    probe_order.append(p)
            for p in probe_order:
                rects, conf, _ = self._search_quote_on_page(p, q_clean)
                if rects and conf >= 0.55:
                    sec = next((u.section for u in self._passages if u.page == p and not u.is_heading), f"Page {p}")
                    return p, rects, conf, "cross_page", sec

        # Tier E: Passage-level lexical fallback (never leave an evidence card unhighlighted!)
        query_toks = {_normalize_token(t) for t in re.split(r"[\s\-–—/]+", f"{q_clean} {hint_text}") if len(_normalize_token(t)) >= 3}
        body_units = [u for u in self._passages if not u.is_heading and u.rects]
        if query_toks and body_units:
            best_u: PassageUnit | None = None
            best_sc = 0.0
            for u in body_units:
                u_toks = {_normalize_token(t) for t in re.split(r"[\s\-–—/]+", u.text) if len(_normalize_token(t)) >= 3}
                if not u_toks:
                    continue
                overlap = len(query_toks & u_toks) / max(1, min(len(query_toks), len(u_toks)))
                if u.page == target_page:
                    overlap += 0.18
                if overlap > best_sc:
                    best_sc = overlap
                    best_u = u
            if best_u and best_sc >= 0.18:
                win = self.expand_to_paragraph_window(best_u.passage_id, max_sentences=2)
                rects = merge_line_rects([r for w in win for r in w.rects])
                return best_u.page, rects, round(min(0.75, best_sc), 2), "paragraph_fallback", best_u.section

        return target_page, [], 0.0, "none", resolved_section

    def render_page_rgb(
        self,
        page_num: int,
        scale: float = 1.5,
        dark_mode: bool = False,
    ) -> tuple[bytes, int, int, int]:
        """Render a 1-indexed page to RGB bytes, returning (bytes, width, height, stride)."""
        page = self.doc[page_num - 1]
        mat = pymupdf.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        if dark_mode:
            # Gentle dark paper tone (invert luminance without blinding contrast)
            pix.invert_irect(pix.irect)
        return pix.samples, pix.width, pix.height, pix.stride

    def extract_text_in_rect(self, page_num: int, rect: list[float]) -> tuple[str, list[list[float]]]:
        """Extract text & clean word-level highlight rects inside a user-selected PDF rect."""
        if page_num < 1 or page_num > len(self.doc):
            return "", []
        x0, y0, x1, y1 = min(rect[0], rect[2]), min(rect[1], rect[3]), max(rect[0], rect[2]), max(rect[1], rect[3])
        sel = pymupdf.Rect(x0, y0, x1, y1)
        words = self.get_page_words(page_num)
        picked_words: list[tuple] = []
        for w in words:
            wr = pymupdf.Rect(w[0], w[1], w[2], w[3])
            inter = wr & sel
            if not inter.is_empty and inter.get_area() >= 0.25 * max(1.0, wr.get_area()):
                picked_words.append(w)
        if not picked_words:
            return "", [[round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]]
        text = " ".join(w[4] for w in picked_words).strip()
        rects = merge_line_rects([[float(w[0]), float(w[1]), float(w[2]), float(w[3])] for w in picked_words])
        return text, rects

    def search_text(self, query: str, max_hits: int = 200) -> list[dict]:
        """Search across all pages, returning [{page, rects, snippet}, ...]."""
        q = (query or "").strip()
        if not q:
            return []
        results: list[dict] = []
        for p_idx in range(len(self.doc)):
            page = self.doc[p_idx]
            hits = page.search_for(q)
            if not hits:
                continue
            page_text = page.get_text("text")
            lower_text = page_text.lower()
            pos = 0
            for h in hits:
                idx = lower_text.find(q.lower(), pos)
                if idx != -1:
                    pos = idx + len(q)
                    snippet = re.sub(r"\s+", " ", page_text[max(0, idx - 45):min(len(page_text), idx + len(q) + 65)]).strip()
                else:
                    snippet = q
                results.append({
                    "page": p_idx + 1,
                    "rects": [[round(h.x0, 2), round(h.y0, 2), round(h.x1, 2), round(h.y1, 2)]],
                    "snippet": snippet,
                })
                if len(results) >= max_hits:
                    return results
        return results

    def export_annotated_pdf(self, output_path: str | Path, highlights: list[HighlightSpan]) -> Path:
        """Save a copy of the PDF with embedded color-coded highlights and explanation popups."""
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        copy_doc = pymupdf.open(str(self.pdf_path))
        try:
            for hl in highlights:
                if hl.page < 1 or hl.page > len(copy_doc) or not hl.rects:
                    continue
                page = copy_doc[hl.page - 1]
                cat_info = HIGHLIGHT_CATEGORIES.get(hl.category, HIGHLIGHT_CATEGORIES["core"])
                rgb = _hex_to_rgb01(cat_info[3])
                quads = [pymupdf.Rect(r[0], r[1], r[2], r[3]).quad for r in hl.rects]
                annot = page.add_highlight_annot(quads)
                annot.set_colors(stroke=rgb)
                annot.set_opacity(0.45)
                note_parts = [f"[{cat_info[0]}] {hl.summary_title}".strip()]
                if hl.derivation_note:
                    note_parts.append(f"요약 근거: {hl.derivation_note}")
                if hl.must_read_reason:
                    note_parts.append(f"읽어야 하는 이유: {hl.must_read_reason}")
                annot.set_info(
                    title="CiteLens",
                    subject=cat_info[0],
                    content="\n\n".join(note_parts),
                )
                annot.update()
            copy_doc.save(str(out), garbage=3, deflate=True)
        finally:
            copy_doc.close()
        return out


def extract_pdf_fingerprint(pdf_path: str | Path) -> tuple[str, str, str]:
    """Quickly extract (doi, title_candidate, head_text) from page 1-2 of a PDF for auto-matching."""
    p = Path(pdf_path)
    if not p.is_file():
        return "", "", ""
    doc = pymupdf.open(str(p))
    try:
        meta_title = (doc.metadata or {}).get("title", "") or ""
        texts: list[str] = []
        title_lines: list[tuple[float, str]] = []
        for idx in range(min(2, len(doc))):
            pg = doc[idx]
            texts.append(pg.get_text("text"))
            if idx == 0:
                pdict = pg.get_text("dict")
                for b in pdict.get("blocks", []):
                    if b.get("type") != 0:
                        continue
                    for line in b.get("lines", []):
                        ltxt = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
                        if len(ltxt) >= 6:
                            max_sz = max((float(s.get("size", 0)) for s in line.get("spans", [])), default=0.0)
                            title_lines.append((max_sz, ltxt))
        head_text = "\n".join(texts)[:5000]
        doi_m = re.search(r"(10\.\d{4,9}/[^\s\"'<>}\]]+)", head_text, re.I)
        doi = doi_m.group(1).rstrip(".,;)") if doi_m else ""

        # Largest font lines on page 1 usually form the paper title
        guessed_title = ""
        if title_lines:
            top_sz = max(sz for sz, _ in title_lines)
            top_parts = [t for sz, t in title_lines if sz >= top_sz - 1.5][:4]
            guessed_title = re.sub(r"\s+", " ", " ".join(top_parts)).strip()
        if len(guessed_title) < 12 and len(meta_title) >= 12:
            guessed_title = meta_title.strip()
        return doi, guessed_title, head_text
    finally:
        doc.close()

