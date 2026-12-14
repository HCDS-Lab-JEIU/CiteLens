"""Multi-source legal Open-Access PDF downloader, metadata enricher, and local PDF folder auto-matcher."""
from __future__ import annotations

import html
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from citelens.core.bibtex import (
    build_reference_entry,
    compute_quality_issues,
    normalize_doi,
    normalize_title_for_match,
)
from citelens.core.pdf_engine import extract_pdf_fingerprint
from citelens.models import ReferenceEntry

API_USER_AGENT = "CiteLens/0.2.0 (Academic Reference Manager; mailto:citelens-oss@hcds-lab.org)"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT = 16


@dataclass
class DownloadResult:
    success: bool
    status: str  # "downloaded" | "browser_oa" | "paywalled" | "error"
    pdf_path: str = ""
    source: str = ""
    message: str = ""
    oa_browser_url: str = ""
    attempted_urls: list[str] = field(default_factory=list)
    checked_sources: list[str] = field(default_factory=list)


def _api_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": API_USER_AGENT, "Accept": "application/json, application/xml, */*"})
    return s


def _pdf_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": "application/pdf,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
    })
    return s


def _title_similarity(a: str, b: str) -> float:
    na = normalize_title_for_match(a)
    nb = normalize_title_for_match(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if len(na) >= 16 and len(nb) >= 16 and (na in nb or nb in na):
        return min(len(na), len(nb)) / max(len(na), len(nb))
    ta = set(re.findall(r"[a-z0-9가-힣]{2,}", (a or "").lower()))
    tb = set(re.findall(r"[a-z0-9가-힣]{2,}", (b or "").lower()))
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    jaccard = inter / len(ta | tb)
    containment = inter / min(len(ta), len(tb))
    return max(jaccard, 0.85 * containment if min(len(ta), len(tb)) >= 5 else jaccard)


def _sanitize_filename(ref: ReferenceEntry) -> str:
    year = re.sub(r"[^0-9]", "", ref.year or "") or "nd"
    author = re.sub(r"[^A-Za-z0-9가-힣_-]+", "", ref.first_author_surname)[:24] or "paper"
    key = re.sub(r"[^A-Za-z0-9_-]+", "_", ref.cite_key)[:40] or "ref"
    return f"{year}_{author}_{key}.pdf"


def _decode_openalex_abstract(inv_index: dict | None) -> str:
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_index.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int):
                    pairs.append((pos, word))
    pairs.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pairs).strip()


def _extract_pdf_links_from_html(html_text: str, base_url: str) -> list[str]:
    """Deep-extract candidate PDF links from scholarly landing pages (meta tags, DSpace/Eurographics, Springer, ACM, KCI, etc.)."""
    found: list[str] = []
    patterns = [
        # High-priority scholarly meta tags
        r'<meta[^>]+(?:name|property)=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\']citation_pdf_url["\']',
        r'<link[^>]+type=["\']application/pdf["\'][^>]+href=["\']([^"\']+)["\']',
        r'data-pdf-url=["\']([^"\']+)["\']',
        # Direct .pdf links
        r'href=["\']([^"\']+\.pdf(?:\?[^"\']*)?)["\']',
        # DSpace / Eurographics Digital Library / Institutional repositories
        r'href=["\']([^"\']*/bitstream/[^"\']+)["\']',
        r'href=["\']([^"\']*/bitstreams/[^"\']+/download[^"\']*)["\']',
        # Springer / OpenReview / PMLR / KoreaScience / KCI / ACM OA
        r'href=["\']([^"\']*/content/pdf/[^"\']+)["\']',
        r'href=["\']([^"\']*/doi/pdf/[^"\']+)["\']',
        r'href=["\']([^"\']*openreview\.net/pdf\?id=[^"\']+)["\']',
        r'href=["\']([^"\']*(?:pdfDownload|downloadPdf|articlePdf|fulltext\.pdf)[^"\']*)["\']',
        r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>\s*(?:<[^>]+>\s*)*(?:Download\s+PDF|Full\s*Text\s*PDF|PDF\s*다운로드|원문\s*보기|View\s+PDF)',
    ]
    seen: set[str] = set()
    for pat in patterns:
        for m in re.finditer(pat, html_text, flags=re.I):
            cand = html.unescape(m.group(1).strip())
            if not cand or cand.startswith(("javascript:", "mailto:", "#")):
                continue
            low = cand.lower()
            if any(bad in low for bad in ("cookie", "privacy", "terms", "supplement", "slides", "poster", "video")):
                continue
            abs_url = urllib.parse.urljoin(base_url, cand)
            if abs_url not in seen:
                seen.add(abs_url)
                found.append(abs_url)
            if len(found) >= 6:
                return found
    return found


def _try_download_url(
    pdf_sess: requests.Session,
    url: str,
    dest_path: Path,
    allow_html_meta: bool = True,
    referer: str = "",
) -> tuple[bool, str]:
    """Download a candidate URL with browser headers and validate %PDF- signature."""
    if not url or not url.startswith(("http://", "https://")):
        return False, "잘못된 URL"
    headers = {"Referer": referer} if referer else {}
    try:
        resp = pdf_sess.get(url, timeout=REQUEST_TIMEOUT, stream=True, allow_redirects=True, headers=headers)
    except requests.RequestException as exc:
        return False, f"연결 오류: {exc}"

    if resp.status_code != 200:
        code = resp.status_code
        resp.close()
        return False, f"HTTP {code}"

    ctype = (resp.headers.get("Content-Type") or "").lower()
    chunks: list[bytes] = []
    first_chunk = b""
    total = 0
    try:
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            if not first_chunk:
                first_chunk = chunk
                stripped = first_chunk.lstrip()
                if not stripped.startswith(b"%PDF-") and (
                    "html" in ctype or stripped.startswith((b"<!", b"<html", b"<HTML", b"<?xml"))
                ):
                    html_buf = first_chunk
                    for extra in resp.iter_content(chunk_size=16384):
                        html_buf += extra
                        if len(html_buf) > 260_000:
                            break
                    final_url = resp.url
                    resp.close()
                    if allow_html_meta:
                        html_str = html_buf.decode("utf-8", errors="ignore")
                        sub_links = _extract_pdf_links_from_html(html_str, final_url)
                        for sub in sub_links[:4]:
                            if sub != url and sub != final_url:
                                ok, info = _try_download_url(
                                    pdf_sess, sub, dest_path, allow_html_meta=False, referer=final_url
                                )
                                if ok:
                                    return True, "OK"
                    return False, "PDF가 아닌 웹페이지(유료/접근 제한 가능)"
            chunks.append(chunk)
            total += len(chunk)
            if total > 120 * 1024 * 1024:
                resp.close()
                return False, "파일 크기 제한 초과"
    except requests.RequestException as exc:
        return False, f"수신 중단: {exc}"
    finally:
        resp.close()

    data = b"".join(chunks)
    if not data.lstrip()[:5].startswith(b"%PDF-") or len(data) < 4096:
        return False, "유효한 PDF 헤더(%PDF-)가 아님"

    part = dest_path.with_suffix(".pdf.part")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data)
    part.replace(dest_path)
    return True, "OK"


def _query_openalex(sess: requests.Session, ref: ReferenceEntry) -> tuple[list[tuple[str, str]], dict]:
    candidates: list[tuple[str, str]] = []
    meta: dict = {}
    work = None
    try:
        if ref.doi:
            r = sess.get(f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(ref.doi)}", timeout=10)
            if r.status_code == 200:
                work = r.json()
        if not work and ref.title:
            r = sess.get(
                "https://api.openalex.org/works",
                params={"search": ref.title, "per-page": 4},
                timeout=10,
            )
            if r.status_code == 200:
                for item in r.json().get("results", []):
                    if _title_similarity(ref.title, item.get("title", "")) >= 0.76:
                        work = item
                        break
    except (requests.RequestException, ValueError):
        return candidates, meta

    if not isinstance(work, dict):
        return candidates, meta

    meta["doi"] = normalize_doi(work.get("doi") or "")
    meta["year"] = str(work.get("publication_year") or "")
    meta["abstract"] = _decode_openalex_abstract(work.get("abstract_inverted_index"))
    primary = work.get("primary_location") or {}
    source_obj = primary.get("source") or {}
    if source_obj.get("display_name"):
        meta["venue"] = source_obj["display_name"]

    for loc_key in ("best_oa_location", "primary_location"):
        loc = work.get(loc_key) or {}
        if loc.get("pdf_url"):
            candidates.append(("OpenAlex", loc["pdf_url"]))
    for loc in work.get("locations") or []:
        if isinstance(loc, dict):
            if loc.get("pdf_url"):
                candidates.append(("OpenAlex", loc["pdf_url"]))
            elif loc.get("is_oa") and loc.get("landing_page_url"):
                candidates.append(("OpenAlex OA Page", loc["landing_page_url"]))
    oa = work.get("open_access") or {}
    if oa.get("oa_url"):
        candidates.append(("OpenAlex OA", oa["oa_url"]))
    return candidates, meta


def _query_semantic_scholar(
    sess: requests.Session,
    ref: ReferenceEntry,
    resolved_doi: str = "",
) -> tuple[list[tuple[str, str]], dict]:
    candidates: list[tuple[str, str]] = []
    meta: dict = {}
    fields = "title,year,venue,abstract,openAccessPdf,externalIds,authors"
    paper = None

    def _s2_get(url: str, params: dict) -> dict | None:
        for attempt in range(2):
            try:
                r = sess.get(url, params=params, timeout=10)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 429 and attempt == 0:
                    time.sleep(1.2)
                    continue
                return None
            except (requests.RequestException, ValueError):
                return None
        return None

    use_doi = resolved_doi or ref.doi
    if use_doi:
        paper = _s2_get(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{urllib.parse.quote(use_doi)}",
            {"fields": fields},
        )
    elif ref.arxiv_id:
        clean_ax = re.sub(r"v\d+$", "", ref.arxiv_id)
        paper = _s2_get(
            f"https://api.semanticscholar.org/graph/v1/paper/ARXIV:{urllib.parse.quote(clean_ax)}",
            {"fields": fields},
        )
    if not paper and ref.title:
        res = _s2_get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            {"query": ref.title, "limit": 4, "fields": fields},
        )
        if isinstance(res, dict):
            for item in res.get("data", []):
                if _title_similarity(ref.title, item.get("title", "")) >= 0.78:
                    paper = item
                    break

    if not isinstance(paper, dict):
        return candidates, meta

    oa_pdf = paper.get("openAccessPdf") or {}
    if oa_pdf.get("url"):
        candidates.append(("Semantic Scholar", oa_pdf["url"]))
    ext = paper.get("externalIds") or {}
    if ext.get("ArXiv"):
        meta["arxiv_id"] = ext["ArXiv"]
        candidates.append(("arXiv (via S2)", f"https://arxiv.org/pdf/{ext['ArXiv']}.pdf"))
    if ext.get("PubMedCentral"):
        pmc_id = str(ext["PubMedCentral"]).replace("PMC", "")
        candidates.append(("PubMed Central", f"https://pmc.ncbi.nlm.nih.gov/articles/PMC{pmc_id}/pdf/"))
    if ext.get("DOI"):
        meta["doi"] = normalize_doi(ext["DOI"])
    if paper.get("abstract"):
        meta["abstract"] = paper["abstract"]
    if paper.get("venue"):
        meta["venue"] = paper["venue"]
    if paper.get("year"):
        meta["year"] = str(paper["year"])
    return candidates, meta


def _query_hal(sess: requests.Session, ref: ReferenceEntry) -> list[tuple[str, str]]:
    """Query HAL Open Archive (major OA preprint repository for graphics, vision, and CS papers)."""
    candidates: list[tuple[str, str]] = []
    queries: list[str] = []
    if ref.doi:
        queries.append(f'doiId_s:"{ref.doi}"')
    if ref.title and len(ref.title) >= 10:
        clean_t = re.sub(r'["\\:()\[\]{}]+', " ", ref.title).strip()
        queries.append(f'title_t:("{clean_t}")')

    for q in queries:
        try:
            r = sess.get(
                "https://api.archives-ouvertes.fr/search/",
                params={"q": q, "fq": "submitType_s:file", "wt": "json", "fl": "title_s,fileMain_s,uri_s,doiId_s", "rows": 4},
                timeout=8,
            )
            if r.status_code != 200:
                continue
            docs = r.json().get("response", {}).get("docs", [])
            for d in docs:
                titles = d.get("title_s") or []
                dtitle = titles[0] if isinstance(titles, list) and titles else str(titles)
                doi_ok = bool(ref.doi and d.get("doiId_s") and ref.doi.lower() == str(d["doiId_s"]).lower())
                if doi_ok or _title_similarity(ref.title, dtitle) >= 0.80:
                    if d.get("fileMain_s"):
                        candidates.append(("HAL Open Archive", d["fileMain_s"]))
                    elif d.get("uri_s"):
                        candidates.append(("HAL Open Archive", d["uri_s"].rstrip("/") + "/document"))
            if candidates:
                break
        except (requests.RequestException, ValueError):
            continue
    return candidates


def _query_europe_pmc(sess: requests.Session, ref: ReferenceEntry) -> list[tuple[str, str]]:
    """Query Europe PMC (SpringerOpen, BMC, Nature OA, PLOS, PubMed Central)."""
    candidates: list[tuple[str, str]] = []
    q = f'DOI:"{ref.doi}"' if ref.doi else (f'TITLE:"{ref.title}"' if ref.title else "")
    if not q:
        return []
    try:
        r = sess.get(
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={"query": q, "format": "json", "resultType": "core", "pageSize": 3},
            timeout=10,
        )
        if r.status_code != 200:
            return []
        for item in r.json().get("resultList", {}).get("result", []):
            doi_ok = bool(ref.doi and item.get("doi") and ref.doi.lower() == str(item["doi"]).lower())
            if not doi_ok and _title_similarity(ref.title, item.get("title", "")) < 0.80:
                continue
            ft_list = (item.get("fullTextUrlList") or {}).get("fullTextUrl") or []
            for ft in ft_list:
                if isinstance(ft, dict) and ft.get("url"):
                    style = (ft.get("documentStyle") or "").lower()
                    avail = (ft.get("availabilityCode") or "").upper()
                    if style == "pdf" or avail == "OA":
                        candidates.append(("Europe PMC", ft["url"]))
            if item.get("pmcid"):
                candidates.append(("Europe PMC", f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={item['pmcid']}&blobtype=pdf"))
    except (requests.RequestException, ValueError):
        return []
    return candidates


_CVF_INDEX_CACHE: dict[str, list[tuple[str, str]]] = {}


def _query_cvf_openaccess(pdf_sess: requests.Session, ref: ReferenceEntry, resolved_doi: str = "") -> list[tuple[str, str]]:
    """Direct official Open Access PDF lookup on openaccess.thecvf.com for CVPR/ICCV/WACV papers."""
    hay = f"{ref.venue} {resolved_doi or ref.doi}".lower()
    conf = ""
    if "cvpr" in hay or "computer vision and pattern recognition" in hay:
        conf = "CVPR"
    elif "iccv" in hay or "international conference on computer vision" in hay:
        conf = "ICCV"
    elif "wacv" in hay or "applications of computer vision" in hay:
        conf = "WACV"
    if not conf or not (ref.year and ref.year.isdigit()):
        return []

    key = f"{conf}{ref.year}"
    if key not in _CVF_INDEX_CACHE:
        entries: list[tuple[str, str]] = []
        for url in (f"https://openaccess.thecvf.com/{key}?day=all", f"https://openaccess.thecvf.com/{key}"):
            try:
                r = pdf_sess.get(url, timeout=10)
                if r.status_code == 200 and ".pdf" in r.text:
                    # Extract (title_or_slug, href) pairs from CVF listing page
                    for m in re.finditer(r'href=["\']([^"\']+\.pdf)["\']', r.text, re.I):
                        href = m.group(1)
                        if "supp" in href.lower():
                            continue
                        slug = Path(href).stem.replace("_", " ")
                        entries.append((slug, urllib.parse.urljoin("https://openaccess.thecvf.com/", href.lstrip("/"))))
                    if entries:
                        break
            except requests.RequestException:
                continue
        _CVF_INDEX_CACHE[key] = entries

    entries = _CVF_INDEX_CACHE.get(key, [])
    if not entries:
        return []

    surname = re.sub(r"[^a-z]", "", ref.first_author_surname.lower())
    title_words = [w for w in re.findall(r"[a-z0-9]{3,}", (ref.title or "").lower()) if w not in ("the", "and", "for", "with", "from")]
    best_url = ""
    best_sc = 0.0
    for slug, full_url in entries:
        sl = slug.lower()
        # Require author surname or strong title token match
        surname_hit = bool(surname and len(surname) >= 3 and surname in sl)
        word_hits = sum(1 for w in title_words[:6] if w in sl)
        if not title_words:
            continue
        sc = (word_hits / min(6, len(title_words))) + (0.35 if surname_hit else 0.0)
        if sc > best_sc and (word_hits >= 2 or (surname_hit and word_hits >= 1)):
            best_sc = sc
            best_url = full_url

    if best_url and best_sc >= 0.72:
        return [(f"CVF Open Access ({key})", best_url)]
    return []


def _query_dblp(sess: requests.Session, ref: ReferenceEntry) -> tuple[list[tuple[str, str]], str]:
    """Query DBLP for canonical electronic edition (ee) links (CVF, arXiv, Eurographics, PMLR, ACL)."""
    candidates: list[tuple[str, str]] = []
    discovered_doi = ""
    if not ref.title or len(ref.title) < 8:
        return candidates, discovered_doi
    try:
        r = sess.get(
            "https://dblp.org/search/publ/api",
            params={"q": ref.title, "format": "json", "h": 4},
            timeout=4,
        )
        if r.status_code != 200:
            return candidates, discovered_doi
        hits = r.json().get("result", {}).get("hits", {}).get("hit") or []
        for h in hits:
            info = h.get("info") or {}
            if _title_similarity(ref.title, info.get("title", "")) < 0.80:
                continue
            if info.get("doi") and not discovered_doi:
                discovered_doi = normalize_doi(info["doi"])
            ees = info.get("ee")
            if isinstance(ees, str):
                ees = [ees]
            for ee in ees or []:
                if not isinstance(ee, str):
                    continue
                low = ee.lower()
                if "arxiv.org/abs/" in low:
                    candidates.append(("arXiv (DBLP)", ee.replace("/abs/", "/pdf/") + ".pdf"))
                elif any(dom in low for dom in (
                    "openaccess.thecvf.com", "diglib.eg.org", "aclanthology.org",
                    "proceedings.mlr.press", "openreview.net", "hal.", "ceur-ws.org",
                )):
                    candidates.append(("DBLP OA Link", ee))
                elif low.endswith(".pdf"):
                    candidates.append(("DBLP PDF", ee))
    except (requests.RequestException, ValueError):
        return candidates, discovered_doi
    return candidates, discovered_doi


def _query_unpaywall(sess: requests.Session, doi: str, email: str) -> list[tuple[str, str]]:
    if not doi:
        return []
    use_email = email if (email and "@" in email and not email.endswith("@example.org")) else "citelens-oss@hcds-lab.org"
    candidates: list[tuple[str, str]] = []
    try:
        r = sess.get(
            f"https://api.unpaywall.org/v2/{urllib.parse.quote(doi)}",
            params={"email": use_email},
            timeout=10,
        )
        if r.status_code != 200:
            return []
        data = r.json()
    except (requests.RequestException, ValueError):
        return []

    best = data.get("best_oa_location") or {}
    if best.get("url_for_pdf"):
        candidates.append(("Unpaywall", best["url_for_pdf"]))
    for loc in data.get("oa_locations") or []:
        if isinstance(loc, dict):
            if loc.get("url_for_pdf"):
                candidates.append(("Unpaywall", loc["url_for_pdf"]))
            elif loc.get("url"):
                candidates.append(("Unpaywall OA", loc["url"]))
    return candidates


def _query_arxiv_by_title(sess: requests.Session, title: str, first_surname: str = "") -> list[tuple[str, str]]:
    if not title or len(title) < 8:
        return []
    candidates: list[tuple[str, str]] = []
    # Clean colons/punctuation that break arXiv Lucene query syntax
    clean_t = re.sub(r'[^A-Za-z0-9\s\-]+', " ", title)
    clean_t = re.sub(r"\s+", " ", clean_t).strip()
    queries = [f'ti:"{clean_t}"']
    if len(clean_t.split()) >= 5:
        key_words = " AND ".join(f"ti:{w}" for w in clean_t.split()[:6] if len(w) >= 3)
        if key_words:
            q2 = f"({key_words})" + (f" AND au:{first_surname}" if first_surname and first_surname != "unknown" else "")
            queries.append(q2)

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for q in queries:
        try:
            r = sess.get(
                "https://export.arxiv.org/api/query",
                params={"search_query": q, "start": 0, "max_results": 4},
                timeout=10,
            )
            if r.status_code != 200:
                continue
            root = ET.fromstring(r.text)
            for entry in root.findall("atom:entry", ns):
                etitle = re.sub(r"\s+", " ", (entry.findtext("atom:title", default="", namespaces=ns) or "").strip())
                if _title_similarity(title, etitle) >= 0.80:
                    id_url = (entry.findtext("atom:id", default="", namespaces=ns) or "").strip()
                    m = re.search(r"arxiv\.org/abs/(.+)$", id_url)
                    if m:
                        candidates.append(("arXiv", f"https://arxiv.org/pdf/{m.group(1)}.pdf"))
            if candidates:
                break
        except (requests.RequestException, ET.ParseError):
            continue
    return candidates


def _query_crossref(sess: requests.Session, ref: ReferenceEntry) -> tuple[list[tuple[str, str]], dict]:
    candidates: list[tuple[str, str]] = []
    meta: dict = {}
    item = None
    try:
        if ref.doi:
            r = sess.get(f"https://api.crossref.org/works/{urllib.parse.quote(ref.doi)}", timeout=10)
            if r.status_code == 200:
                item = r.json().get("message")
        elif ref.title:
            r = sess.get(
                "https://api.crossref.org/works",
                params={"query.title": ref.title, "rows": 4},
                timeout=10,
            )
            if r.status_code == 200:
                for cand in r.json().get("message", {}).get("items", []):
                    ctitles = cand.get("title") or []
                    if ctitles and _title_similarity(ref.title, ctitles[0]) >= 0.82:
                        item = cand
                        break
    except (requests.RequestException, ValueError):
        return candidates, meta

    if not isinstance(item, dict):
        return candidates, meta

    if item.get("DOI"):
        meta["doi"] = normalize_doi(item["DOI"])
    if item.get("title"):
        meta["title"] = item["title"][0]
    if item.get("container-title"):
        meta["venue"] = item["container-title"][0]
    if item.get("volume"):
        meta["volume"] = str(item["volume"])
    if item.get("issue"):
        meta["number"] = str(item["issue"])
    if item.get("page"):
        meta["pages"] = str(item["page"])
    if item.get("abstract"):
        meta["abstract"] = re.sub(r"<[^>]+>", " ", str(item["abstract"])).strip()
    issued = (item.get("issued") or {}).get("date-parts") or []
    if issued and issued[0]:
        meta["year"] = str(issued[0][0])
    authors = []
    for a in item.get("author") or []:
        given = a.get("given", "").strip()
        family = a.get("family", "").strip()
        full = f"{given} {family}".strip() if given else family
        if full:
            authors.append(full)
    if authors:
        meta["authors"] = authors

    for lnk in item.get("link") or []:
        if isinstance(lnk, dict) and lnk.get("URL"):
            ctype = (lnk.get("content-type") or "").lower()
            if "pdf" in ctype or lnk["URL"].lower().endswith(".pdf"):
                candidates.append(("Crossref", lnk["URL"]))
    return candidates, meta


def _known_oa_publisher_urls(doi: str) -> list[tuple[str, str]]:
    """Construct direct publisher PDF/OA landing URLs for known open-access DOI prefixes."""
    if not doi:
        return []
    out: list[tuple[str, str]] = []
    if doi.startswith(("10.1186/", "10.1038/s41598", "10.1007/")):
        out.append(("Springer PDF", f"https://link.springer.com/content/pdf/{doi}.pdf"))
    if doi.startswith("10.2312/"):
        out.append(("Eurographics DL", f"https://diglib.eg.org/handle/{doi}"))
        out.append(("Eurographics DOI", f"https://doi.org/{doi}"))
    if doi.startswith("10.15701/"):
        out.append(("KoreaScience / KCGS", f"https://doi.org/{doi}"))
    if doi.startswith("10.3390/"):
        out.append(("MDPI OA", f"https://doi.org/{doi}"))
    if doi.startswith("10.1145/"):
        out.append(("ACM Open PDF", f"https://dl.acm.org/doi/pdf/{doi}"))
    return out


def download_paper_pdf(
    ref: ReferenceEntry,
    dest_dir: Path,
    email: str = "citelens-oss@hcds-lab.org",
    progress_cb: Callable[[str], None] | None = None,
    proxy_prefix: str = "",
) -> DownloadResult:
    """Resolve and download a legal Open-Access PDF across 10+ academic sources."""
    api_sess = _api_session()
    pdf_sess = _pdf_session()
    dest_path = dest_dir / _sanitize_filename(ref)
    candidates: list[tuple[str, str]] = []
    checked_sources: list[str] = []

    def report(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    # 1. Direct links already in .bib
    if ref.arxiv_id:
        candidates.append(("arXiv", f"https://arxiv.org/pdf/{ref.arxiv_id}.pdf"))
    for raw_url in (ref.raw_fields.get("pdf", ""), ref.raw_fields.get("eprint", ""), ref.url):
        if raw_url and raw_url.startswith(("http://", "https://")):
            if "arxiv.org/abs/" in raw_url:
                pdf_u = raw_url.replace("/abs/", "/pdf/")
                if not pdf_u.endswith(".pdf"):
                    pdf_u += ".pdf"
                candidates.append(("arXiv", pdf_u))
            elif raw_url.lower().endswith(".pdf") or "/pdf/" in raw_url.lower():
                candidates.append(("Direct BibTeX URL", raw_url))

    def _attempt_candidates(
        batch: list[tuple[str, str]],
        seen: set[str],
        attempted: list[str],
    ) -> tuple[bool, str, str]:
        """Try downloading each unseen candidate URL; return (ok, source, last_err)."""
        last_err = ""
        for src, url in batch:
            u_clean = (url or "").strip()
            if not u_clean or u_clean in seen:
                continue
            seen.add(u_clean)
            attempted.append(u_clean)
            report(f"[{ref.cite_key}] {src}에서 PDF 다운로드 시도 중...")
            ok, info = _try_download_url(pdf_sess, u_clean, dest_path)
            if ok:
                return True, src, ""
            last_err = info
            time.sleep(0.08)
        return False, "", last_err

    seen_urls: set[str] = set()
    attempted: list[str] = []
    known_oa_browser_url: str = ""
    last_err = "오픈액세스 PDF 링크를 찾지 못했습니다."

    def _note_oa(batch: list[tuple[str, str]]) -> None:
        nonlocal known_oa_browser_url
        if not known_oa_browser_url and batch:
            known_oa_browser_url = batch[0][1]

    def _finish_ok(src: str, resolved_doi: str, oa_m: dict, s2_m: dict, cr_m: dict) -> DownloadResult:
        if not ref.doi and resolved_doi:
            ref.doi = resolved_doi
        if not ref.abstract:
            ref.abstract = oa_m.get("abstract") or s2_m.get("abstract") or cr_m.get("abstract") or ""
        if not ref.arxiv_id and s2_m.get("arxiv_id"):
            ref.arxiv_id = s2_m["arxiv_id"]
        ref.quality_issues = compute_quality_issues(ref)
        return DownloadResult(
            success=True,
            status="downloaded",
            pdf_path=str(dest_path),
            source=src,
            message=f"{src}에서 PDF를 성공적으로 저장했습니다.",
            attempted_urls=attempted,
            checked_sources=checked_sources,
        )

    # ---- Stage 1 (Fast Path): Direct BibTeX/arXiv -> OpenAlex -> Unpaywall -> Semantic Scholar ----
    if candidates:
        ok, src, err = _attempt_candidates(candidates, seen_urls, attempted)
        if ok:
            return _finish_ok(src, ref.doi, {}, {}, {})
        if err:
            last_err = err
        candidates.clear()

    report(f"[{ref.cite_key}] OpenAlex OA 조회 중...")
    checked_sources.append("OpenAlex")
    oa_cands, oa_meta = _query_openalex(api_sess, ref)
    doi = ref.doi or oa_meta.get("doi", "")
    if oa_cands:
        _note_oa(oa_cands)
        ok, src, err = _attempt_candidates(oa_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, {}, {})
        if err:
            last_err = err

    # CVF Open Access (instant official PDF for CVPR / ICCV / WACV!)
    cvf_cands = _query_cvf_openaccess(pdf_sess, ref, resolved_doi=doi)
    if cvf_cands:
        checked_sources.append("CVF Open Access")
        _note_oa(cvf_cands)
        ok, src, err = _attempt_candidates(cvf_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, {}, {})
        if err:
            last_err = err

    if doi:
        report(f"[{ref.cite_key}] Unpaywall OA 링크 확인 중...")
        checked_sources.append("Unpaywall")
        up_cands = _query_unpaywall(api_sess, doi, email)
        if up_cands:
            _note_oa(up_cands)
            ok, src, err = _attempt_candidates(up_cands, seen_urls, attempted)
            if ok:
                return _finish_ok(src, doi, oa_meta, {}, {})
            if err:
                last_err = err

    report(f"[{ref.cite_key}] Semantic Scholar 조회 중...")
    checked_sources.append("Semantic Scholar")
    s2_cands, s2_meta = _query_semantic_scholar(api_sess, ref, resolved_doi=doi)
    doi = doi or s2_meta.get("doi", "")
    if s2_cands:
        _note_oa(s2_cands)
        ok, src, err = _attempt_candidates(s2_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, s2_meta, {})
        if err:
            last_err = err

    # ---- Stage 2 (Deep Academic OA Repositories): HAL -> Europe PMC -> DBLP -> arXiv -> Crossref -> Publisher HTML ----
    report(f"[{ref.cite_key}] HAL · Europe PMC 오픈아카이브 탐색 중...")
    checked_sources.append("HAL")
    hal_cands = _query_hal(api_sess, ref)
    if hal_cands:
        _note_oa(hal_cands)
        ok, src, err = _attempt_candidates(hal_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, s2_meta, {})
        if err:
            last_err = err

    checked_sources.append("Europe PMC")
    epmc_cands = _query_europe_pmc(api_sess, ref)
    if epmc_cands:
        _note_oa(epmc_cands)
        ok, src, err = _attempt_candidates(epmc_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, s2_meta, {})
        if err:
            last_err = err

    report(f"[{ref.cite_key}] DBLP · arXiv 프리프린트 탐색 중...")
    checked_sources.append("DBLP")
    dblp_cands, dblp_doi = _query_dblp(api_sess, ref)
    if dblp_doi and not doi:
        doi = dblp_doi
        dblp_cands.extend(_query_unpaywall(api_sess, doi, email))
    if dblp_cands:
        ok, src, err = _attempt_candidates(dblp_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, s2_meta, {})
        if err:
            last_err = err

    checked_sources.append("arXiv")
    ax_cands = _query_arxiv_by_title(api_sess, ref.title, ref.first_author_surname)
    if ax_cands:
        ok, src, err = _attempt_candidates(ax_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, s2_meta, {})
        if err:
            last_err = err

    cr_meta: dict = {}
    checked_sources.append("Crossref")
    cr_cands, cr_meta = _query_crossref(api_sess, ref)
    doi = doi or cr_meta.get("doi", "")
    tail_cands: list[tuple[str, str]] = list(cr_cands)
    if doi:
        tail_cands.extend(_known_oa_publisher_urls(doi))
        if proxy_prefix:
            proxied = (
                proxy_prefix.rstrip("/") + "/" + f"https://doi.org/{doi}"
                if "url=" not in proxy_prefix
                else proxy_prefix + urllib.parse.quote(f"https://doi.org/{doi}")
            )
            tail_cands.append(("기관 프록시", proxied))
        tail_cands.append(("DOI Landing Page", f"https://doi.org/{doi}"))
    if ref.url and ref.url.startswith(("http://", "https://")):
        tail_cands.append(("Publisher Page", ref.url))

    if tail_cands:
        ok, src, err = _attempt_candidates(tail_cands, seen_urls, attempted)
        if ok:
            return _finish_ok(src, doi, oa_meta, s2_meta, cr_meta)
        if err:
            last_err = err

    if known_oa_browser_url:
        return DownloadResult(
            success=False,
            status="browser_oa",
            oa_browser_url=known_oa_browser_url,
            message=(
                f"합법적 오픈액세스 PDF 링크를 찾았으나 출판사 브라우저 확인이 필요합니다. "
                f"'브라우저 OA 열기'로 받은 뒤 '로컬 PDF 자동매칭 → Downloads'를 누르면 자동 연결됩니다."
            ),
            attempted_urls=attempted,
            checked_sources=checked_sources,
        )

    return DownloadResult(
        success=False,
        status="paywalled",
        message=(
            f"{len(checked_sources)}개 학술 소스({', '.join(checked_sources[:6])} 등)와 {len(attempted)}개 링크를 확인했으나 "
            f"공개 PDF가 없습니다 ({last_err}). 브라우저(학교/기관 로그인)로 받은 뒤 '로컬 PDF 자동매칭'을 누르면 자동 연결됩니다."
        ),
        attempted_urls=attempted,
        checked_sources=checked_sources,
    )


def match_local_pdfs_to_references(
    folder_path: str | Path,
    references: list[ReferenceEntry],
    only_missing: bool = True,
) -> list[tuple[ReferenceEntry, Path, str]]:
    """Scan a local folder (e.g. Downloads) and automatically match PDFs to BibTeX references by DOI/title/key."""
    folder = Path(folder_path)
    if not folder.is_dir():
        return []

    target_refs = [r for r in references if (not r.has_pdf if only_missing else True)]
    if not target_refs:
        return []

    pdf_files = sorted(
        (p for p in folder.glob("*.pdf") if p.is_file() and p.stat().st_size >= 512),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not pdf_files:
        return []

    # Pre-index references by normalized DOI & cite_key
    doi_map = {r.doi.lower(): r for r in target_refs if r.doi}
    matched_ref_ids: set[str] = set()
    matches: list[tuple[ReferenceEntry, Path, str]] = []

    for pdf in pdf_files:
        try:
            pdf_doi, pdf_title, head_text = extract_pdf_fingerprint(pdf)
        except Exception:
            continue

        # 1. Exact DOI match inside PDF page 1-2
        if pdf_doi and pdf_doi.lower() in doi_map:
            ref = doi_map[pdf_doi.lower()]
            if ref.id not in matched_ref_ids:
                matched_ref_ids.add(ref.id)
                matches.append((ref, pdf, f"DOI 일치 ({pdf_doi})"))
                continue

        # 2. Cite-key / filename match
        stem_low = re.sub(r"[^a-z0-9]+", "", pdf.stem.lower())
        best_ref: ReferenceEntry | None = None
        best_score = 0.0
        best_reason = ""

        head_norm = normalize_title_for_match(head_text[:2500])
        for ref in target_refs:
            if ref.id in matched_ref_ids:
                continue
            key_norm = re.sub(r"[^a-z0-9]+", "", ref.cite_key.lower())
            if len(key_norm) >= 6 and key_norm in stem_low:
                best_ref, best_score, best_reason = ref, 0.95, f"파일명 키 일치 ({ref.cite_key})"
                break

            # Direct normalized title substring inside page 1-2 text
            ref_tnorm = normalize_title_for_match(ref.title)
            if len(ref_tnorm) >= 20 and ref_tnorm in head_norm:
                best_ref, best_score, best_reason = ref, 0.96, "본문 1쪽 제목 정확 일치"
                break

            sim = max(
                _title_similarity(ref.title, pdf_title),
                _title_similarity(ref.title, pdf.stem.replace("_", " ").replace("-", " ")),
            )
            if sim > best_score:
                best_score = sim
                best_ref = ref
                best_reason = f"제목 유사도 {int(sim * 100)}%"

        if best_ref is not None and best_score >= 0.72:
            matched_ref_ids.add(best_ref.id)
            matches.append((best_ref, pdf, best_reason))

    return matches


def enrich_reference_metadata(ref: ReferenceEntry) -> tuple[bool, list[str]]:
    """Enrich missing BibTeX fields using Crossref, OpenAlex, and Semantic Scholar."""
    sess = _api_session()
    updated_fields: list[str] = []

    _, cr = _query_crossref(sess, ref)
    _, oa = _query_openalex(sess, ref)
    _, s2 = _query_semantic_scholar(sess, ref)

    merged: dict = {}
    for src in (s2, oa, cr):
        for k, v in src.items():
            if v:
                merged[k] = v

    abstracts = [s for s in (ref.abstract, oa.get("abstract", ""), s2.get("abstract", ""), cr.get("abstract", "")) if s]
    if abstracts:
        best_abs = max(abstracts, key=len)
        if best_abs != ref.abstract and len(best_abs) > len(ref.abstract) + 20:
            ref.abstract = best_abs
            ref.raw_fields["abstract"] = best_abs
            updated_fields.append("abstract")

    def _fill(attr: str, key: str, raw_key: str | None = None) -> None:
        cur = getattr(ref, attr)
        val = merged.get(key)
        if not cur and val:
            setattr(ref, attr, val)
            if raw_key:
                ref.raw_fields[raw_key] = val if isinstance(val, str) else " and ".join(val)
            updated_fields.append(attr)

    _fill("doi", "doi", "doi")
    _fill("arxiv_id", "arxiv_id", "eprint")
    _fill("year", "year", "year")
    _fill("venue", "venue", "booktitle" if ref.entry_type == "inproceedings" else "journal")
    _fill("volume", "volume", "volume")
    _fill("number", "number", "number")
    _fill("pages", "pages", "pages")
    if not ref.authors and merged.get("authors"):
        ref.authors = list(merged["authors"])
        ref.raw_fields["author"] = " and ".join(ref.authors)
        updated_fields.append("authors")
    if not ref.url and ref.doi:
        ref.url = f"https://doi.org/{ref.doi}"
        ref.raw_fields["url"] = ref.url
        updated_fields.append("url")

    ref.quality_issues = compute_quality_issues(ref)
    return bool(updated_fields), updated_fields


def fetch_reference_by_identifier(identifier: str, project_id: str) -> ReferenceEntry:
    """Create a ReferenceEntry from a DOI or arXiv ID."""
    ident = identifier.strip()
    sess = _api_session()
    doi = normalize_doi(ident)
    ax_m = re.search(r"(\d{4}\.\d{4,5}(?:v\d+)?)", ident)

    if doi:
        r = sess.get(f"https://api.crossref.org/works/{urllib.parse.quote(doi)}", timeout=12)
        if r.status_code != 200:
            raise ValueError(f"Crossref에서 DOI를 찾을 수 없습니다: {doi}")
        item = r.json()["message"]
        authors = []
        for a in item.get("author") or []:
            given = a.get("given", "").strip()
            family = a.get("family", "").strip()
            authors.append(f"{given} {family}".strip() if given else family)
        year = ""
        issued = (item.get("issued") or {}).get("date-parts") or []
        if issued and issued[0]:
            year = str(issued[0][0])
        title = (item.get("title") or ["Untitled"])[0]
        venue = (item.get("container-title") or [""])[0]
        first_last = re.sub(r"[^a-zA-Z0-9]", "", (authors[0].split()[-1] if authors else "paper")).lower()
        first_word = re.sub(r"[^a-zA-Z0-9]", "", (title.split()[0] if title else "ref")).lower()
        cite_key = f"{first_last}{year}{first_word}"
        etype = "inproceedings" if "proceedings" in (item.get("type") or "") else "article"
        fields = {
            "title": title,
            "author": " and ".join(authors),
            "year": year,
            "doi": doi,
            "url": f"https://doi.org/{doi}",
        }
        if venue:
            fields["booktitle" if etype == "inproceedings" else "journal"] = venue
        if item.get("volume"):
            fields["volume"] = str(item["volume"])
        if item.get("page"):
            fields["pages"] = str(item["page"])
        if item.get("abstract"):
            fields["abstract"] = re.sub(r"<[^>]+>", " ", str(item["abstract"])).strip()
        return build_reference_entry(project_id, cite_key, etype, fields, source_bib="manual")

    if ax_m:
        ax_id = ax_m.group(1)
        r = sess.get("https://export.arxiv.org/api/query", params={"id_list": ax_id}, timeout=12)
        if r.status_code != 200:
            raise ValueError(f"arXiv에서 논문을 찾을 수 없습니다: {ax_id}")
        root = ET.fromstring(r.text)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            raise ValueError(f"arXiv 항목을 찾지 못했습니다: {ax_id}")
        title = re.sub(r"\s+", " ", (entry.findtext("atom:title", "", ns) or "").strip())
        abstract = re.sub(r"\s+", " ", (entry.findtext("atom:summary", "", ns) or "").strip())
        published = (entry.findtext("atom:published", "", ns) or "")[:4]
        authors = [a.findtext("atom:name", "", ns).strip() for a in entry.findall("atom:author", ns) if a.findtext("atom:name", "", ns)]
        first_last = re.sub(r"[^a-zA-Z0-9]", "", (authors[0].split()[-1] if authors else "arxiv")).lower()
        first_word = re.sub(r"[^a-zA-Z0-9]", "", (title.split()[0] if title else "paper")).lower()
        cite_key = f"{first_last}{published}{first_word}"
        fields = {
            "title": title,
            "author": " and ".join(authors),
            "year": published,
            "eprint": ax_id,
            "archiveprefix": "arXiv",
            "journal": f"arXiv preprint arXiv:{ax_id}",
            "url": f"https://arxiv.org/abs/{ax_id}",
            "abstract": abstract,
        }
        return build_reference_entry(project_id, cite_key, "article", fields, source_bib="manual")

    raise ValueError("유효한 DOI (예: 10.1145/...) 또는 arXiv ID (예: 2401.12345)를 입력하세요.")


def scholar_search_url(ref: ReferenceEntry, pdf_hint: bool = False) -> str:
    q = ref.title or ref.doi or ref.cite_key
    if pdf_hint:
        q = f'"{q}" filetype:pdf'
    return "https://scholar.google.com/scholar?q=" + urllib.parse.quote(q)
