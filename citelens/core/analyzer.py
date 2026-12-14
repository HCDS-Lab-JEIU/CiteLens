"""Grounded paper summarization, multi-sentence must-read highlights, manuscript linkage, and Q&A."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from citelens import ROOT_DIR
from citelens.core.pdf_engine import PDFDocumentEngine, PassageUnit, merge_line_rects
from citelens.models import (
    EvidenceLink,
    HIGHLIGHT_CATEGORIES,
    HighlightSpan,
    ManuscriptConnection,
    PaperAnalysis,
    ProjectInfo,
    ReadingStep,
    ReferenceEntry,
    SummaryPoint,
    utc_now_iso,
)

CODEX_EFFORT_LEVELS: dict[str, str] = {
    "": "기본",
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
    "ultra": "Ultra",
}

_STOPWORDS = {
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "can", "into", "our", "their", "which",
    "such", "also", "more", "than", "these", "those", "been", "being", "using",
    "used", "use", "based", "each", "both", "between", "over", "under", "where",
    "when", "while", "only", "most", "some", "many", "very", "well", "other",
    "paper", "study", "work", "show", "shows", "shown", "results", "method",
    "figure", "table", "section", "et", "al",
}

_CORE_CUES = [
    "we propose", "we present", "we introduce", "in this paper", "our key",
    "our main", "contribution", "novel", "problem", "challenge", "motivation",
    "goal of this", "to address", "we formulate", "we develop", "key idea",
]
_METHOD_CUES = [
    "algorithm", "pipeline", "architecture", "framework", "formulate", "energy",
    "optimization", "optimize", "network", "step", "stage", "phase", "parallel",
    "gpu", "cuda", "hardware", "ray", "bvh", "tree", "graph", "matrix", "loss",
    "compute", "complexity", "data structure", "module", "representation", "training",
]
_RESULT_CUES = [
    "speedup", "faster", "outperform", "achieve", "achieves", "achieved", "improve",
    "improvement", "accuracy", "precision", "recall", "error", "psnr", "ssim",
    "fps", "runtime", "memory", "benchmark", "dataset", "experiment", "evaluation",
    "compared to", "compared with", "baseline", "state-of-the-art", "ablation",
]
_LIMITATION_CUES = [
    "limitation", "limitations", "however", "drawback", "bottleneck", "overhead",
    "future work", "fail", "fails", "failure", "assume", "assumption", "restrict",
    "difficult", "struggle", "sensitive", "trade-off", "tradeoff", "memory footprint",
    "degrade", "remain", "challenging",
]


@dataclass
class AIConfig:
    backend: str = "auto"  # "auto" | "codex" | "openai" | "gemini" | "anthropic" | "local"
    api_key: str = ""
    base_url: str = ""  # Custom OpenAI-compatible URL (e.g. Ollama http://localhost:11434/v1)
    model: str = ""
    codex_path: str = ""
    codex_effort: str = "high"
    language: str = "ko"

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "api_key": self.api_key,
            "base_url": self.base_url,
            "model": self.model,
            "codex_path": self.codex_path,
            "codex_effort": self.codex_effort,
            "language": self.language,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AIConfig":
        if not isinstance(data, dict):
            return cls()
        return cls(
            backend=str(data.get("backend", "auto")),
            api_key=str(data.get("api_key", "")),
            base_url=str(data.get("base_url", "")),
            model=str(data.get("model", "")),
            codex_path=str(data.get("codex_path", "")),
            codex_effort=str(data.get("codex_effort", "high")),
            language=str(data.get("language", "ko")),
        )


_CODEX_EXE_CACHE: str | None = None


def detect_codex_executable(custom_path: str = "") -> str:
    """Find codex CLI executable via custom path, PATH, Folio tools.txt, or Windows Store AppxPackage."""
    global _CODEX_EXE_CACHE
    candidates: list[str] = []
    if custom_path:
        candidates.append(custom_path)
    for name in ("codex.exe", "codex"):
        w = shutil.which(name)
        if w:
            candidates.append(w)
    folio_tools = ROOT_DIR.parent / "Folio" / "tools.txt"
    if folio_tools.is_file():
        try:
            lines = folio_tools.read_text(encoding="utf-8-sig").splitlines()
            for line in lines:
                if "codex" in line.lower() and Path(line.strip()).is_file():
                    candidates.append(line.strip())
        except OSError:
            pass
    for c in candidates:
        if c and Path(c).is_file():
            return str(Path(c))

    if _CODEX_EXE_CACHE is not None:
        return _CODEX_EXE_CACHE

    # Windows Store OpenAI.Codex package auto-discovery (survives automatic MSIX version bumps!)
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [
                    "powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "(Get-AppxPackage -Name 'OpenAI.Codex' | Select-Object -First 1).InstallLocation",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
                creationflags=creationflags,
            )
            install_loc = (proc.stdout or "").strip()
            if install_loc:
                for rel in ("app\\resources\\codex.exe", "codex.exe"):
                    cand = Path(install_loc) / rel
                    if cand.is_file():
                        _CODEX_EXE_CACHE = str(cand)
                        return _CODEX_EXE_CACHE
        except Exception:
            pass

    _CODEX_EXE_CACHE = ""
    return ""


def fetch_codex_model_catalog(
    custom_path: str = "",
    bundled: bool = True,
) -> dict[str, tuple[str, list[str], str]]:
    """Query `codex debug models [--bundled]` and return {slug: (display_name, efforts, default_effort)}."""
    exe = detect_codex_executable(custom_path)
    if not exe:
        return {}
    cmd = [exe, "debug", "models"] + (["--bundled"] if bundled else [])
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            cwd=tempfile.gettempdir(),
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            return {}
        data = json.loads(proc.stdout)
    except Exception:
        return {}

    catalog: dict[str, tuple[str, list[str], str]] = {}
    for row in data.get("models") or []:
        if not isinstance(row, dict):
            continue
        if row.get("visibility", "list") != "list":
            continue
        slug = str(row.get("slug") or "").strip()
        if not slug:
            continue
        disp = str(row.get("display_name") or slug).strip()[:80]
        raw_levels = row.get("supported_reasoning_levels") or []
        efforts = []
        for lv in raw_levels:
            ef = lv.get("effort") if isinstance(lv, dict) else lv
            if isinstance(ef, str) and ef in CODEX_EFFORT_LEVELS and ef:
                efforts.append(ef)
        default_ef = str(row.get("default_reasoning_level") or "")
        catalog[slug] = (disp, efforts, default_ef)
    return catalog


def read_codex_user_defaults() -> tuple[str, str]:
    """Read default model/reasoning effort from ~/.codex/config.toml if accessible."""
    cfg_path = Path.home() / ".codex" / "config.toml"
    if not cfg_path.is_file():
        return "", ""
    try:
        txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", ""
    m_mod = re.search(r'(?m)^\s*model\s*=\s*"([^"]+)"', txt)
    m_eff = re.search(r'(?m)^\s*model_reasoning_effort\s*=\s*"([^"]+)"', txt)
    return (m_mod.group(1) if m_mod else ""), (m_eff.group(1) if m_eff else "")


def resolve_effective_backend(cfg: AIConfig) -> tuple[str, str, str]:
    """Resolve (backend_key, human_model_label, human_effort_label) for UI transparency."""
    eff_backend = cfg.backend
    if eff_backend == "auto":
        if cfg.api_key:
            eff_backend = "openai" if (cfg.base_url or cfg.api_key.startswith("sk-")) else "gemini"
        elif detect_codex_executable(cfg.codex_path):
            eff_backend = "codex"
        else:
            eff_backend = "local"

    if eff_backend == "local":
        return "local", "오프라인 규칙기반 추출기 (LLM 미사용)", "N/A (규칙 기반)"
    if eff_backend == "codex":
        user_m, user_e = read_codex_user_defaults()
        model_lbl = cfg.model or user_m or "Codex 기본 모델"
        effort_val = cfg.codex_effort or user_e or ""
        effort_lbl = CODEX_EFFORT_LEVELS.get(effort_val, effort_val or "기본")
        return "codex", model_lbl, effort_lbl
    if eff_backend == "openai":
        model_lbl = cfg.model or "gpt-4o-mini"
        effort_lbl = CODEX_EFFORT_LEVELS.get(cfg.codex_effort, cfg.codex_effort or "기본") if any(
            model_lbl.lower().startswith(p) for p in ("o1", "o3", "o4", "gpt-5", "gpt-6")
        ) else "표준"
        return "openai", model_lbl, effort_lbl
    if eff_backend == "gemini":
        return "gemini", cfg.model or "gemini-2.5-flash", "표준/Thinking"
    if eff_backend == "anthropic":
        return "anthropic", cfg.model or "claude-sonnet-4-20250514", "표준"
    return "local", "오프라인 규칙기반 추출기 (LLM 미사용)", "N/A (규칙 기반)"


def _tokenize(text: str) -> list[str]:
    return [
        t for t in re.findall(r"[a-z0-9가-힣]{2,}", (text or "").lower())
        if t not in _STOPWORDS and not t.isdigit()
    ]


def _select_budgeted_passages(
    passages: list[PassageUnit],
    manuscript_query_tokens: Counter[str],
    max_chars: int = 42000,
) -> list[PassageUnit]:
    """Select rich, contiguous academic passages across the whole paper within prompt budget."""
    body_units = [u for u in passages if not u.is_heading and len(u.text) >= 20]
    if not body_units:
        return passages[:80]

    total_chars = sum(len(u.text) + 34 for u in body_units)
    if total_chars <= max_chars:
        return body_units

    max_page = max(u.page for u in body_units)
    scored: list[tuple[float, int, PassageUnit]] = []
    for idx, u in enumerate(body_units):
        low = u.text.lower()
        sec_low = u.section.lower()
        score = 0.0
        if u.page <= 2 or "abstract" in sec_low or "introduction" in sec_low:
            score += 3.5
        if u.page >= max_page - 1 or "conclusion" in sec_low or "limitation" in sec_low or "discussion" in sec_low:
            score += 3.0
        if any(k in sec_low for k in ("method", "approach", "algorithm", "result", "experiment", "evaluation", "related")):
            score += 2.3
        if any(c in low for c in _CORE_CUES):
            score += 2.2
        if any(c in low for c in _RESULT_CUES):
            score += 1.9
        if any(c in low for c in _LIMITATION_CUES):
            score += 2.0
        if re.search(r"\b\d+(?:\.\d+)?\s*(?:%|x|×|ms|fps|gb|mb|db)\b", low):
            score += 1.9
        if manuscript_query_tokens:
            u_toks = set(_tokenize(u.text))
            overlap = sum(manuscript_query_tokens[t] for t in u_toks if t in manuscript_query_tokens)
            score += min(5.5, overlap * 1.0)
        scored.append((score, idx, u))

    scored.sort(key=lambda x: x[0], reverse=True)
    chosen_set: set[int] = set()
    used_chars = 0
    for _, idx, u in scored:
        # Include the sentence AND its immediate neighbor in the same paragraph so LLM sees multi-sentence flow!
        bundle = [idx]
        if idx + 1 < len(body_units) and body_units[idx + 1].page == u.page and body_units[idx + 1].block_idx == u.block_idx:
            bundle.append(idx + 1)
        bundle_cost = sum(len(body_units[b].text) + 36 for b in bundle if b not in chosen_set)
        if used_chars + bundle_cost > max_chars:
            continue
        for b in bundle:
            if b not in chosen_set:
                chosen_set.add(b)
                used_chars += len(body_units[b].text) + 36

    return [body_units[i] for i in sorted(chosen_set)]


def _build_analysis_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "tldr",
            "reading_priority",
            "priority_reason",
            "relevance_to_my_paper",
            "key_contributions",
            "manuscript_connections",
            "reading_roadmap",
            "summary_points",
        ],
        "properties": {
            "tldr": {"type": "string"},
            "reading_priority": {"type": "string", "enum": ["필독", "권장", "참고"]},
            "priority_reason": {"type": "string"},
            "relevance_to_my_paper": {"type": "string"},
            "key_contributions": {"type": "array", "items": {"type": "string"}},
            "manuscript_connections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "tex_file",
                        "line_no",
                        "tex_section",
                        "my_citation_snippet",
                        "relationship_type",
                        "connection_analysis",
                        "suggested_writing_tip",
                        "supporting_passage_id",
                        "supporting_end_passage_id",
                        "supporting_page",
                        "supporting_quote",
                    ],
                    "properties": {
                        "tex_file": {"type": "string"},
                        "line_no": {"type": "integer"},
                        "tex_section": {"type": "string"},
                        "my_citation_snippet": {"type": "string"},
                        "relationship_type": {"type": "string"},
                        "connection_analysis": {"type": "string"},
                        "suggested_writing_tip": {"type": "string"},
                        "supporting_passage_id": {"type": "string"},
                        "supporting_end_passage_id": {"type": "string"},
                        "supporting_page": {"type": "integer"},
                        "supporting_quote": {"type": "string"},
                    },
                },
            },
            "reading_roadmap": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["order", "label", "page", "section", "goal", "passage_id", "est_minutes"],
                    "properties": {
                        "order": {"type": "integer"},
                        "label": {"type": "string"},
                        "page": {"type": "integer"},
                        "section": {"type": "string"},
                        "goal": {"type": "string"},
                        "passage_id": {"type": "string"},
                        "est_minutes": {"type": "integer"},
                    },
                },
            },
            "summary_points": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "category",
                        "title",
                        "summary",
                        "must_read_reason",
                        "importance",
                        "manuscript_link_note",
                        "evidences",
                    ],
                    "properties": {
                        "category": {
                            "type": "string",
                            "enum": ["relevance", "core", "method", "result", "limitation"],
                        },
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "must_read_reason": {"type": "string"},
                        "importance": {"type": "integer"},
                        "manuscript_link_note": {"type": "string"},
                        "evidences": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": [
                                    "passage_id",
                                    "end_passage_id",
                                    "page",
                                    "quote",
                                    "derivation_note",
                                ],
                                "properties": {
                                    "passage_id": {"type": "string"},
                                    "end_passage_id": {"type": "string"},
                                    "page": {"type": "integer"},
                                    "quote": {"type": "string"},
                                    "derivation_note": {"type": "string"},
                                },
                            },
                        },
                    },
                },
            },
        },
    }


def _build_qa_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["answer", "citations"],
        "properties": {
            "answer": {"type": "string"},
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["passage_id", "end_passage_id", "page", "quote", "explanation"],
                    "properties": {
                        "passage_id": {"type": "string"},
                        "end_passage_id": {"type": "string"},
                        "page": {"type": "integer"},
                        "quote": {"type": "string"},
                        "explanation": {"type": "string"},
                    },
                },
            },
        },
    }


def _build_analysis_prompt(
    ref: ReferenceEntry,
    project: ProjectInfo | None,
    passages: list[PassageUnit],
) -> str:
    manuscript_block = "현재 작업 중인 논문 정보 없음."
    if project:
        cite_lines = []
        for idx, c in enumerate(ref.citations[:8], 1):
            cite_lines.append(f"  {idx}. file=\"{c.file_path}\", line={c.line_no}, section=\"{c.section}\": {c.snippet}")
        cites_txt = "\n".join(cite_lines) if cite_lines else "  (아직 본문에서 직접 인용되지 않음 — 내 논문 초록/주제 기준으로 연결점 분석)"
        manuscript_block = (
            f"- 내 논문 제목: {project.manuscript_title}\n"
            f"- 내 논문 초록: {project.manuscript_abstract[:1200] or '(없음)'}\n"
            f"- 내 논문에서 이 참고문헌({ref.cite_key})을 인용한 실제 위치 ({ref.cited_count}회):\n{cites_txt}"
        )

    passage_lines = [
        f"[{u.passage_id} | p.{u.page} | {u.section}] {u.text}"
        for u in passages
    ]
    passages_block = "\n".join(passage_lines)

    return f"""당신은 최상위 학술 논문 심층 리뷰어이자 정밀 근거 하이라이트 전문가입니다.
제공된 PDF 원문 발췌만 근거로(절대 없는 수치·내용 지어내지 말 것!) 한국어로 **매우 상세하고 깊이 있는 논문 요약**, **다문장 문단 단위 필독 하이라이트**, 그리고 **내 LaTeX 논문과의 구체적 연결 분석**을 생성하세요.

## 반드시 지켜야 할 핵심 규칙
1. **풍부하고 상세한 요약 (총 8~12개의 `summary_points`)**:
   - `relevance` (내 논문·인용 문맥과 직결되는 필독 구간): 2~3개
   - `core` (핵심 문제정의·동기·기여): 2개
   - `method` (구체적 알고리즘 단계·수식/자료구조·구현 디테일): 2~3개
   - `result` (벤치마크 데이터셋·비교군·정량 성능 수치·Ablation): 2개
   - `limitation` (제약사항·실패 케이스·메모리/속도 오버헤드·향후 과제): 1~2개
   - 각 `summary`는 피상적인 한 줄 요약이 아니라, 연구자가 논문을 깊이 이해할 수 있도록 핵심 원리·수치·비교 맥락을 담아 3~5문장(또는 항목별 불릿)으로 충실히 작성하세요.
2. **한 문장이 아닌 '완전한 의미 단위(2~4문장 문단)' 하이라이트**:
   - 각 `summary_point`는 반드시 **2~3개의 `evidences`**를 포함하세요(전체 논문 기준 약 18~28개 하이라이트).
   - 각 `evidence`는 단일 조각 문장만 집지 말고, 같은 페이지의 연속된 2~4문장 범위를 **`passage_id`(시작 ID)와 `end_passage_id`(끝 ID, 1문장만 해당하면 `passage_id`와 동일하게 지정)**로 지정하세요!
   - `passage_id`와 `end_passage_id`는 반드시 아래 원문 목록에 실제 존재하는 ID(예: `"P3-S4"`, `"P3-S6"`, 대괄호 없이)여야 하며, `page`는 해당 passage의 실제 PDF 쪽 번호여야 합니다.
   - `quote`에는 해당 범위의 핵심 원문을 그대로(verbatim) 발췌하세요.
   - `derivation_note`에는 **"하이라이트된 어느 문장·수치·조건에서 어떤 논리로 위 요약을 도출했는지"** 투명하고 구체적으로 한국어로 설명하세요.
3. **내 LaTeX 논문과의 직접 연결 (`manuscript_connections`)**:
   - 내 논문에서 이 참고문헌을 인용한 각 위치(없으면 내 논문 초록의 핵심 주제 기준 1~2개 항목)마다 `manuscript_connections` 항목을 작성하세요.
   - `relationship_type`은 `"근거 지지"`, `"비교 대상 (Baseline)"`, `"방법 차용"`, `"한계 보완"`, `"배경 개념"` 중 선택하세요.
   - `connection_analysis`에 내 원고의 해당 인용 문장이 이 PDF의 실제 내용과 정확히 부합하는지, 내 논문과의 결정적 차이점은 무엇인지 구체적으로 분석하세요.
   - `suggested_writing_tip`에 내 원고(Related Work / Method / Experiments)를 보강할 실질적인 집필 팁을 적으세요.
   - `supporting_passage_id` ~ `supporting_end_passage_id`로 이 인용을 뒷받침/대조하는 PDF 핵심 문단을 반드시 연결하세요!
4. **추천 필독 로드맵 (`reading_roadmap`)**: 4~6단계의 시간 효율적 정독 순서를 실제 `passage_id`와 함께 제시하세요.

## 현재 작업 중인 내 LaTeX 논문 컨텍스트
{manuscript_block}

## 분석 대상 참고문헌
- BibTeX Key: {ref.cite_key}
- 제목: {ref.title}
- 저자: {", ".join(ref.authors[:8])}
- 연도/학회: {ref.year} · {ref.venue}

## PDF 원문 발췌 ([passage_id | p.PDF쪽 | 섹션] 형식)
{passages_block}

반드시 지정된 JSON 스키마만 출력하세요.
"""


def _extract_json_object(raw: str) -> dict[str, Any]:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        return json.loads(txt)
    except ValueError:
        start = txt.find("{")
        end = txt.rfind("}")
        if start != -1 and end > start:
            return json.loads(txt[start:end + 1])
        raise ValueError(f"AI 응답에서 유효한 JSON을 파싱하지 못했습니다: {txt[:240]}")


def _parse_codex_stderr_telemetry(stderr_text: str) -> tuple[str, str]:
    """Extract actual runtime model and reasoning effort from Codex CLI stderr banner."""
    model = ""
    effort = ""
    if not stderr_text:
        return model, effort
    m_mod = re.search(r"(?im)^\s*model\s*:\s*([^\r\n]+)$", stderr_text)
    if m_mod:
        model = m_mod.group(1).strip()
    m_eff = re.search(r"(?im)^\s*reasoning\s+effort\s*:\s*([^\r\n]+)$", stderr_text)
    if m_eff:
        effort = m_eff.group(1).strip()
    return model, effort


def _call_codex_cli(prompt: str, schema: dict[str, Any], cfg: AIConfig) -> tuple[dict[str, Any], str, str]:
    exe = detect_codex_executable(cfg.codex_path)
    if not exe:
        raise RuntimeError("Codex CLI 실행 파일을 찾을 수 없습니다. 설정에서 경로를 지정하거나 다른 AI 백엔드를 선택하세요.")

    effort = cfg.codex_effort
    timeout_sec = 480 if effort in ("xhigh", "max", "ultra") else (320 if effort == "high" else 220)

    with tempfile.TemporaryDirectory(prefix="citelens_codex_") as tmp:
        tmp_dir = Path(tmp)
        schema_path = tmp_dir / "schema.json"
        out_path = tmp_dir / "output.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")

        cmd = [
            exe, "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-user-config",
            "--sandbox", "read-only",
            "-c", 'approval_policy="never"',
            "-c", 'web_search="disabled"',
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
        ]
        if cfg.model:
            cmd.extend(["--model", cfg.model])
        if effort:
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
        for feat in ("shell_tool", "shell_snapshot", "unified_exec", "apps", "hooks",
                     "plugins", "multi_agent", "computer_use", "browser_use", "image_generation"):
            cmd.extend(["--disable", feat])
        cmd.append("-")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            cmd,
            input=prompt,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            cwd=str(tmp_dir),
            timeout=timeout_sec,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"Codex CLI 실행 실패 (code {proc.returncode}): {err_msg}")

        raw_out = out_path.read_text(encoding="utf-8", errors="replace") if out_path.is_file() else proc.stdout
        actual_m, actual_e = _parse_codex_stderr_telemetry(proc.stderr or "")
        user_m, user_e = read_codex_user_defaults()
        resolved_model = actual_m or cfg.model or user_m or "Codex CLI 기본 모델"
        resolved_effort_key = (actual_e or effort or user_e or "").lower()
        resolved_effort = CODEX_EFFORT_LEVELS.get(resolved_effort_key, actual_e or effort or "기본")
        return _extract_json_object(raw_out), resolved_model, resolved_effort


def _call_openai_compat(prompt: str, cfg: AIConfig) -> tuple[dict[str, Any], str, str]:
    base = (cfg.base_url or "https://api.openai.com/v1").rstrip("/")
    api_key = cfg.api_key or os.environ.get("OPENAI_API_KEY", "")
    model = cfg.model or "gpt-4o-mini"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif "localhost" not in base and "127.0.0.1" not in base:
        raise RuntimeError("OpenAI API 키가 설정되지 않았습니다.")

    is_reasoning = any(model.lower().startswith(p) for p in ("o1", "o3", "o4", "gpt-5", "gpt-6"))
    payload: dict[str, Any] = {
        "model": model,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are a deeply thorough academic paper analysis assistant. Always respond with valid JSON only."},
            {"role": "user", "content": prompt},
        ],
    }
    effort_lbl = "표준"
    if is_reasoning and cfg.codex_effort in ("low", "medium", "high"):
        payload["reasoning_effort"] = cfg.codex_effort
        effort_lbl = CODEX_EFFORT_LEVELS.get(cfg.codex_effort, cfg.codex_effort)
    elif not is_reasoning:
        payload["temperature"] = 0.2

    resp = requests.post(f"{base}/chat/completions", headers=headers, json=payload, timeout=180)
    if resp.status_code != 200:
        raise RuntimeError(f"OpenAI 호환 API 오류 ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    used_model = str(data.get("model") or model)
    return _extract_json_object(content), used_model, effort_lbl


def _call_gemini_api(prompt: str, cfg: AIConfig) -> tuple[dict[str, Any], str, str]:
    api_key = cfg.api_key or os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise RuntimeError("Gemini API 키가 설정되지 않았습니다.")
    model = cfg.model or "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    resp = requests.post(url, params={"key": api_key}, json=payload, timeout=180)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API 오류 ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_json_object(text), model, "표준/Thinking"


def _call_anthropic_api(prompt: str, cfg: AIConfig) -> tuple[dict[str, Any], str, str]:
    api_key = cfg.api_key or os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise RuntimeError("Anthropic API 키가 설정되지 않았습니다.")
    model = cfg.model or "claude-sonnet-4-20250514"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 8192,
        "temperature": 0.2,
        "messages": [{"role": "user", "content": prompt}],
    }
    resp = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload, timeout=180)
    if resp.status_code != 200:
        raise RuntimeError(f"Anthropic API 오류 ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    blocks = data.get("content", [])
    text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    return _extract_json_object(text), str(data.get("model") or model), "표준"


def _materialize_analysis_from_json(
    raw_json: dict[str, Any],
    ref: ReferenceEntry,
    engine: PDFDocumentEngine,
    backend_name: str,
    model_name: str,
    effort_name: str,
    elapsed_sec: float,
) -> tuple[PaperAnalysis, list[HighlightSpan]]:
    """Convert structured LLM JSON into PaperAnalysis + 100%-grounded multi-sentence HighlightSpans."""
    highlights: list[HighlightSpan] = []
    passage_to_hl_id: dict[str, str] = {}
    summary_points: list[SummaryPoint] = []
    total_ev = 0
    grounded_ev = 0

    for p_idx, item in enumerate(raw_json.get("summary_points") or [], 1):
        cat = str(item.get("category", "core"))
        if cat not in HIGHLIGHT_CATEGORIES or cat == "user":
            cat = "core"
        sp_id = f"sp_{p_idx}_{uuid.uuid4().hex[:6]}"
        title = str(item.get("title", "")).strip() or f"핵심 포인트 {p_idx}"
        summary = str(item.get("summary", "")).strip()
        must_reason = str(item.get("must_read_reason", "")).strip()
        importance = max(1, min(3, int(item.get("importance", 2))))
        link_note = str(item.get("manuscript_link_note", "")).strip()

        ev_links: list[EvidenceLink] = []
        for ev in item.get("evidences") or []:
            total_ev += 1
            pid = str(ev.get("passage_id", "")).strip()
            end_pid = str(ev.get("end_passage_id", "")).strip()
            raw_page = int(ev.get("page") or 1)
            quote = str(ev.get("quote", "")).strip()
            derivation = str(ev.get("derivation_note", "")).strip()

            resolved_page, rects, conf, method, section = engine.ground_evidence(
                page_num=raw_page,
                quote=quote,
                passage_id=pid,
                end_passage_id=end_pid,
                hint_text=f"{title} {summary[:120]}",
            )
            # If quote was short/empty, populate from resolved passage range
            if len(quote) < 20:
                rng = engine.resolve_passage_range(pid, end_pid)
                if rng:
                    quote = " ".join(u.text for u in rng)

            hl_id = f"hl_{uuid.uuid4().hex[:10]}" if rects else ""
            if rects:
                grounded_ev += 1
                hl = HighlightSpan(
                    id=hl_id,
                    ref_id=ref.id,
                    page=resolved_page,
                    rects=rects,
                    category=cat,
                    quote=quote,
                    summary_point_id=sp_id,
                    summary_title=title,
                    derivation_note=derivation,
                    must_read_reason=must_reason,
                    section=section,
                    source="ai",
                    importance=importance,
                )
                highlights.append(hl)
                for u in engine.resolve_passage_range(pid, end_pid):
                    passage_to_hl_id.setdefault(u.passage_id, hl_id)
                if pid:
                    passage_to_hl_id.setdefault(re.sub(r"[\[\]\s]", "", pid).upper(), hl_id)

            ev_links.append(
                EvidenceLink(
                    highlight_id=hl_id,
                    passage_id=pid,
                    end_passage_id=end_pid,
                    page=resolved_page,
                    section=section,
                    quote=quote,
                    derivation_note=derivation,
                    match_confidence=conf,
                    match_method=method,
                )
            )

        summary_points.append(
            SummaryPoint(
                id=sp_id,
                category=cat,
                title=title,
                summary=summary,
                must_read_reason=must_reason,
                importance=importance,
                manuscript_link_note=link_note,
                evidences=ev_links,
            )
        )

    # Materialize explicit Manuscript Connections (each backed by a purple PDF highlight!)
    manuscript_connections: list[ManuscriptConnection] = []
    for mc_idx, mc in enumerate(raw_json.get("manuscript_connections") or [], 1):
        pid = str(mc.get("supporting_passage_id", "")).strip()
        end_pid = str(mc.get("supporting_end_passage_id", "")).strip()
        raw_pg = int(mc.get("supporting_page") or 1)
        s_quote = str(mc.get("supporting_quote", "")).strip()
        my_snip = str(mc.get("my_citation_snippet", "")).strip()
        conn_an = str(mc.get("connection_analysis", "")).strip()

        resolved_pg, rects, _, _, sec = engine.ground_evidence(
            page_num=raw_pg,
            quote=s_quote,
            passage_id=pid,
            end_passage_id=end_pid,
            hint_text=my_snip,
        )
        # Reuse existing highlight on same passage if already highlighted, else create a dedicated purple one
        clean_pid = re.sub(r"[\[\]\s]", "", pid).upper()
        hl_id = passage_to_hl_id.get(clean_pid, "")
        if not hl_id and rects:
            hl_id = f"hl_mc_{mc_idx}_{uuid.uuid4().hex[:6]}"
            tex_ref_lbl = f"{mc.get('tex_file', 'manuscript')}:{mc.get('line_no', 0)}"
            highlights.append(
                HighlightSpan(
                    id=hl_id,
                    ref_id=ref.id,
                    page=resolved_pg,
                    rects=rects,
                    category="relevance",
                    quote=s_quote,
                    summary_point_id=summary_points[0].id if summary_points else "",
                    summary_title=f"내 논문 인용 근거 ({tex_ref_lbl})",
                    derivation_note=conn_an,
                    must_read_reason=str(mc.get("suggested_writing_tip", "")).strip(),
                    section=sec,
                    source="ai",
                    importance=3,
                )
            )
            if clean_pid:
                passage_to_hl_id[clean_pid] = hl_id

        manuscript_connections.append(
            ManuscriptConnection(
                tex_file=str(mc.get("tex_file", "")).strip(),
                line_no=int(mc.get("line_no") or 0),
                tex_section=str(mc.get("tex_section", "")).strip(),
                my_citation_snippet=my_snip,
                relationship_type=str(mc.get("relationship_type", "관련 연구")).strip(),
                connection_analysis=conn_an,
                suggested_writing_tip=str(mc.get("suggested_writing_tip", "")).strip(),
                supporting_highlight_id=hl_id,
                supporting_page=resolved_pg,
                supporting_section=sec,
                supporting_quote=s_quote,
            )
        )

    roadmap: list[ReadingStep] = []
    for idx, step in enumerate(raw_json.get("reading_roadmap") or [], 1):
        pid = re.sub(r"[\[\]\s]", "", str(step.get("passage_id", "")).strip()).upper()
        unit = engine.get_passage(pid) if pid else None
        pg = max(1, min(engine.page_count, int(step.get("page") or (unit.page if unit else 1))))
        hl_id = passage_to_hl_id.get(pid, "")
        if not hl_id:
            for h in highlights:
                if h.page == pg:
                    hl_id = h.id
                    break
        roadmap.append(
            ReadingStep(
                order=int(step.get("order", idx)),
                label=str(step.get("label", f"단계 {idx}")),
                page=pg,
                section=str(step.get("section") or (unit.section if unit else f"Page {pg}")),
                goal=str(step.get("goal", "")),
                highlight_id=hl_id,
                est_minutes=max(1, int(step.get("est_minutes", 3))),
            )
        )

    analysis = PaperAnalysis(
        ref_id=ref.id,
        backend=backend_name,
        model=model_name,
        reasoning_effort=effort_name,
        elapsed_sec=round(elapsed_sec, 1),
        grounded_count=grounded_ev,
        total_evidence_count=total_ev,
        generated_at=utc_now_iso(),
        tldr=str(raw_json.get("tldr", "")).strip(),
        reading_priority=str(raw_json.get("reading_priority", "권장")),
        priority_reason=str(raw_json.get("priority_reason", "")).strip(),
        relevance_to_my_paper=str(raw_json.get("relevance_to_my_paper", "")).strip(),
        key_contributions=[str(c).strip() for c in (raw_json.get("key_contributions") or []) if str(c).strip()],
        manuscript_connections=manuscript_connections,
        reading_roadmap=roadmap,
        summary_points=summary_points,
    )
    return analysis, highlights


def _infer_citation_relation(snippet: str, section: str) -> str:
    low = f"{section} {snippet}".lower()
    if any(k in low for k in ("limitation", "suffer", "slow", "bottleneck", "overhead", "drawback", "however", "unable", "fail")):
        return "한계 보완"
    if any(k in low for k in ("baseline", "compare", "outperform", "faster than", "versus", "vs", "benchmark", "evaluation", "result")):
        return "비교 대상 (Baseline)"
    if any(k in low for k in ("build", "adopt", "follow", "extend", "based on", "inspired", "use", "method", "formulat")):
        return "방법 차용"
    if any(k in low for k in ("related", "prior", "previous", "survey", "classic")):
        return "배경 개념"
    return "근거 지지"


def analyze_paper_local(
    ref: ReferenceEntry,
    engine: PDFDocumentEngine,
    project: ProjectInfo | None = None,
) -> tuple[PaperAnalysis, list[HighlightSpan]]:
    """Fast offline rule-based academic extractive analyzer with multi-sentence paragraph highlights."""
    t0 = time.perf_counter()
    passages = [u for u in engine.extract_passages() if not u.is_heading and len(u.text) >= 24]
    if not passages:
        analysis = PaperAnalysis(
            ref_id=ref.id,
            backend="local",
            model="오프라인 규칙기반 추출기 (LLM 미사용)",
            reasoning_effort="N/A (규칙 기반)",
            elapsed_sec=round(time.perf_counter() - t0, 2),
            tldr="PDF에서 추출 가능한 텍스트가 매우 적습니다(스캔 PDF이거나 이미지 위주일 수 있습니다).",
            reading_priority="참고",
            priority_reason="텍스트 레이어가 부족하여 직접 PDF 페이지를 확인하는 것이 좋습니다.",
        )
        return analysis, []

    doc_freq: Counter[str] = Counter()
    unit_tokens: dict[str, list[str]] = {}
    for u in passages:
        toks = _tokenize(u.text)
        unit_tokens[u.passage_id] = toks
        for t in set(toks):
            doc_freq[t] += 1
    n_docs = len(passages)
    idf = {t: math.log((n_docs + 1) / (df + 1)) + 1.0 for t, df in doc_freq.items()}

    my_text_parts: list[str] = []
    if project:
        my_text_parts.append(project.manuscript_title)
        my_text_parts.append(project.manuscript_abstract)
    for c in ref.citations:
        my_text_parts.append(c.snippet)
    my_tokens = Counter(_tokenize(" ".join(my_text_parts)))

    def score_overlap(toks: list[str], query: Counter[str]) -> tuple[float, list[str]]:
        if not query or not toks:
            return 0.0, []
        matched = []
        s = 0.0
        for t in set(toks):
            if t in query:
                w = idf.get(t, 1.0) * (1.0 + math.log(1 + query[t]))
                s += w
                matched.append((w, t))
        matched.sort(reverse=True)
        return s / math.sqrt(len(toks) + 4), [t for _, t in matched[:6]]

    cat_candidates: dict[str, list[tuple[float, PassageUnit, list[str]]]] = {
        "relevance": [],
        "core": [],
        "method": [],
        "result": [],
        "limitation": [],
    }
    max_page = max(u.page for u in passages)

    for u in passages:
        low = u.text.lower()
        sec_low = u.section.lower()
        toks = unit_tokens[u.passage_id]
        if len(toks) < 8 or (u.page == 1 and u.section == "Title / Abstract" and not u.text.endswith((".", "!", "?"))):
            continue

        rel_score, rel_terms = score_overlap(toks, my_tokens)
        if rel_score > 0.30:
            if any(k in sec_low for k in ("abstract", "introduction", "method", "result", "conclusion")):
                rel_score += 0.45
            cat_candidates["relevance"].append((rel_score, u, rel_terms))

        core_hits = [c for c in _CORE_CUES if c in low]
        core_score = len(core_hits) * 2.2
        if u.page == 1 or "abstract" in sec_low:
            core_score += 2.6
        elif "introduction" in sec_low or u.page == 2:
            core_score += 1.4
        if core_score >= 2.2:
            cat_candidates["core"].append((core_score, u, core_hits[:4] or ["초반 핵심 단락"]))

        meth_hits = [c for c in _METHOD_CUES if c in low]
        meth_score = len(meth_hits) * 1.4
        if any(k in sec_low for k in ("method", "approach", "algorithm", "architecture", "framework", "design", "overview", "system")):
            meth_score += 2.8
        if meth_score >= 2.4:
            cat_candidates["method"].append((meth_score, u, meth_hits[:4] or ["방법론 섹션"]))

        res_hits = [c for c in _RESULT_CUES if c in low]
        nums = re.findall(r"\b\d+(?:\.\d+)?\s*(?:%|x|×|ms|s|fps|gb|mb|kb|db|times)\b", low)
        res_score = len(res_hits) * 1.5 + len(nums) * 1.9
        if any(k in sec_low for k in ("result", "experiment", "evaluation", "ablation", "performance")):
            res_score += 2.4
        if res_score >= 2.4:
            cat_candidates["result"].append((res_score, u, (nums[:3] + res_hits[:3])[:4]))

        lim_hits = [c for c in _LIMITATION_CUES if c in low]
        lim_score = len(lim_hits) * 2.3
        if any(k in sec_low for k in ("limitation", "discussion", "conclusion", "future")):
            lim_score += 2.2
        elif u.page >= max_page - 1:
            lim_score += 0.8
        if lim_score >= 2.1:
            cat_candidates["limitation"].append((lim_score, u, lim_hits[:4]))

    used_pids: set[str] = set()
    summary_points: list[SummaryPoint] = []
    highlights: list[HighlightSpan] = []
    passage_to_hl_id: dict[str, str] = {}

    def pick_windows(cat: str, limit: int) -> list[tuple[float, list[PassageUnit], list[str]]]:
        items = sorted(cat_candidates[cat], key=lambda x: x[0], reverse=True)
        picked: list[tuple[float, list[PassageUnit], list[str]]] = []
        for sc, u, cues in items:
            if u.passage_id in used_pids:
                continue
            win = engine.expand_to_paragraph_window(u.passage_id, max_sentences=3, max_chars=580)
            if not win:
                win = [u]
            # Skip if already heavily covered by another highlight
            if sum(1 for w in win if w.passage_id in used_pids) >= len(win):
                continue
            for w in win:
                used_pids.add(w.passage_id)
            picked.append((sc, win, cues))
            if len(picked) >= limit:
                break
        return picked

    # Adapt per-category quotas on short papers so no single category starves core/method/result/limitation
    n_body = len([u for u in passages if len(unit_tokens[u.passage_id]) >= 8])
    if n_body <= 14:
        specs = [
            ("relevance", 1, "내 논문과 직결되는 필독 문단", 3),
            ("core", 1, "핵심 문제정의 및 연구 기여", 3),
            ("method", 1, "핵심 방법론 · 알고리즘 상세 구조", 2),
            ("result", 1, "주요 실험 결과 및 정량 비교 수치", 2),
            ("limitation", 1, "한계점 · 병목 및 적용 시 주의사항", 2),
        ]
    else:
        specs = [
            ("relevance", 3, "내 논문과 직결되는 필독 문단", 3),
            ("core", 2, "핵심 문제정의 및 연구 기여", 3),
            ("method", 3, "핵심 방법론 · 알고리즘 상세 구조", 2),
            ("result", 3, "주요 실험 결과 및 정량 비교 수치", 2),
            ("limitation", 2, "한계점 · 병목 및 적용 시 주의사항", 2),
        ]

    total_ev = 0
    grounded_ev = 0
    for cat, quota, default_title, imp in specs:
        chosen_windows = pick_windows(cat, quota)
        if not chosen_windows and cat == "core":
            for u in passages:
                if u.passage_id not in used_pids and u.text.endswith((".", "!", "?")):
                    win = engine.expand_to_paragraph_window(u.passage_id, max_sentences=3) or [u]
                    for w in win:
                        used_pids.add(w.passage_id)
                    chosen_windows = [(1.0, win, ["도입부 핵심 문단"])]
                    break
        if not chosen_windows:
            continue

        sp_id = f"sp_{cat}_{uuid.uuid4().hex[:6]}"
        ev_links: list[EvidenceLink] = []
        summary_snippets: list[str] = []
        cue_summary: list[str] = []

        for _, win, cues in chosen_windows:
            total_ev += 1
            first_u, last_u = win[0], win[-1]
            combined_quote = " ".join(w.text for w in win)
            resolved_pg, rects, conf, method, sec = engine.ground_evidence(
                page_num=first_u.page,
                quote=combined_quote,
                passage_id=first_u.passage_id,
                end_passage_id=last_u.passage_id,
                hint_text=default_title,
            )
            if not rects:
                rects = merge_line_rects([r for w in win for r in w.rects])
                conf = 0.90
                method = "range"

            cues_txt = ", ".join(str(c) for c in cues if c)
            cue_summary.append(cues_txt)
            sent_cnt = len(win)
            if cat == "relevance":
                proj_label = project.name if project else "현재 프로젝트"
                deriv = (
                    f"{resolved_pg}쪽 [{sec}] 섹션의 연속 {sent_cnt}문장 구간에서 내 논문('{proj_label}') 및 본문 인용 문맥과 "
                    f"핵심 용어({cues_txt})가 집중 중첩되어 최우선 필독 문단으로 하이라이트했습니다."
                )
                reason = "내 원고의 Related Work 서술·차별성 비교에 직접 근거로 인용할 핵심 문단입니다."
            elif cat == "core":
                deriv = (
                    f"{resolved_pg}쪽 [{sec}] 섹션의 {sent_cnt}문장 단락에서 연구 동기·핵심 기여 표현({cues_txt})을 감지해 "
                    "논문의 중심 주장과 해결 과제를 추출했습니다."
                )
                reason = "이 논문의 문제정의와 핵심 기여 전체 맥락을 빠르게 파악하는 출발점입니다."
            elif cat == "method":
                deriv = (
                    f"{resolved_pg}쪽 [{sec}] 섹션의 {sent_cnt}문장 방법론 문단({cues_txt})에서 "
                    "알고리즘 파이프라인과 핵심 연산 메커니즘을 추출했습니다."
                )
                reason = "제안 기법의 실제 구현 원리와 내 방법론과의 구조적 차이를 비교할 때 필독하세요."
            elif cat == "result":
                deriv = (
                    f"{resolved_pg}쪽 [{sec}] 섹션의 {sent_cnt}문장 실험 구간에서 정량 수치·비교 표현({cues_txt})을 포착해 "
                    "성능 검증 결과로 연결했습니다."
                )
                reason = "제안 기법의 정량 개선 폭과 실험 조건을 확인해 비교표/논의에 활용하세요."
            else:
                deriv = (
                    f"{resolved_pg}쪽 [{sec}] 섹션의 {sent_cnt}문장 논의 구간에서 한계·제약 신호({cues_txt})를 포착해 "
                    "적용 제약 및 향후 과제를 정리했습니다."
                )
                reason = "기존 연구의 약점을 정확히 지적해 내 논문의 필요성을 뒷받침하는 근거로 쓰기 좋습니다."

            hl_id = f"hl_{uuid.uuid4().hex[:10]}"
            if rects:
                grounded_ev += 1
                hl = HighlightSpan(
                    id=hl_id,
                    ref_id=ref.id,
                    page=resolved_pg,
                    rects=rects,
                    category=cat,
                    quote=combined_quote,
                    summary_point_id=sp_id,
                    summary_title=default_title,
                    derivation_note=deriv,
                    must_read_reason=reason,
                    section=sec,
                    source="local",
                    importance=imp,
                )
                highlights.append(hl)
                for w in win:
                    passage_to_hl_id.setdefault(w.passage_id, hl_id)

            ev_links.append(
                EvidenceLink(
                    highlight_id=hl_id if rects else "",
                    passage_id=first_u.passage_id,
                    end_passage_id=last_u.passage_id,
                    page=resolved_pg,
                    section=sec,
                    quote=combined_quote,
                    derivation_note=deriv,
                    match_confidence=conf,
                    match_method=method,
                )
            )
            summary_snippets.append(f"(p.{resolved_pg} · {sec}, {sent_cnt}문장) {combined_quote[:260]}{'...' if len(combined_quote) > 260 else ''}")

        link_note = ""
        if cat == "relevance" and ref.citations:
            c0 = ref.citations[0]
            link_note = f"내 논문 {c0.file_path}:{c0.line_no} ({c0.section}) 인용 문맥과 직접 연결됨"

        intro_map = {
            "relevance": f"작업 중인 논문 컨텍스트와 핵심 개념({', '.join(dict.fromkeys(c for c in cue_summary if c))})이 강하게 겹치는 {len(chosen_windows)}개 핵심 문단을 추출했습니다.",
            "core": f"논문의 문제정의와 핵심 기여가 서술된 {len(chosen_windows)}개 주요 문단입니다.",
            "method": f"제안 알고리즘과 핵심 설계 구조가 설명된 {len(chosen_windows)}개 방법론 문단입니다.",
            "result": f"정량 실험 결과와 성능 비교 수치가 집중된 {len(chosen_windows)}개 평가 문단입니다.",
            "limitation": f"저자가 명시한 한계·오버헤드·향후 과제가 담긴 {len(chosen_windows)}개 논의 문단입니다.",
        }
        reason_map = {
            "relevance": "내 논문의 인용 문맥을 검증하고 비교 서술을 작성하기 위해 최우선으로 읽어야 할 문단들입니다.",
            "core": "논문 전체의 목적과 기여를 맥락 끊김 없이 파악할 수 있습니다.",
            "method": "내 방법론과 기술적 차별점·구현 난이도를 대조할 때 필수입니다.",
            "result": "성능 수치와 비교 기준선 조건을 정확히 인용할 때 확인하세요.",
            "limitation": "기존 연구의 한계를 근거 있게 지적할 때 바로 참고할 수 있습니다.",
        }

        summary_points.append(
            SummaryPoint(
                id=sp_id,
                category=cat,
                title=default_title,
                summary=intro_map[cat] + "\n• " + "\n• ".join(summary_snippets),
                must_read_reason=reason_map[cat],
                importance=imp,
                manuscript_link_note=link_note,
                evidences=ev_links,
            )
        )

    # Build Manuscript Connections for EVERY .tex citation in user's working paper!
    manuscript_connections: list[ManuscriptConnection] = []
    for idx_c, cit in enumerate(ref.citations[:8], 1):
        c_toks = Counter(_tokenize(cit.snippet + " " + cit.section))
        best_u: PassageUnit | None = None
        best_sc = -1.0
        best_terms: list[str] = []
        for u in passages:
            if len(unit_tokens[u.passage_id]) < 7:
                continue
            sc, terms = score_overlap(unit_tokens[u.passage_id], c_toks)
            if sc > best_sc:
                best_sc = sc
                best_u = u
                best_terms = terms
        if best_u is None:
            best_u = passages[0]

        win = engine.expand_to_paragraph_window(best_u.passage_id, max_sentences=3, max_chars=560) or [best_u]
        comb_q = " ".join(w.text for w in win)
        rects = merge_line_rects([r for w in win for r in w.rects])
        rel_type = _infer_citation_relation(cit.snippet, cit.section)
        terms_txt = ", ".join(best_terms[:5]) if best_terms else "핵심 주제"
        conn_desc = (
            f"내 논문 `{cit.file_path}:{cit.line_no}` ({cit.section})의 인용 문장이 이 PDF의 "
            f"{best_u.page}쪽 [{best_u.section}] 문단과 핵심 용어({terms_txt})로 가장 강하게 연결됩니다. "
            f"인용 성격은 '{rel_type}'로 분류되었습니다."
        )
        tip = (
            f"PDF {best_u.page}쪽 하이라이트 원문을 확인해 내 원고의 표현('{cit.snippet[:70]}...')이 "
            "저자의 실제 주장·수치와 정확히 일치하는지 점검하세요."
        )
        hl_id = passage_to_hl_id.get(best_u.passage_id, "")
        if not hl_id and rects:
            hl_id = f"hl_mc_{idx_c}_{uuid.uuid4().hex[:6]}"
            highlights.append(
                HighlightSpan(
                    id=hl_id,
                    ref_id=ref.id,
                    page=best_u.page,
                    rects=rects,
                    category="relevance",
                    quote=comb_q,
                    summary_point_id=summary_points[0].id if summary_points else "",
                    summary_title=f"내 논문 인용 근거 ({cit.file_path}:{cit.line_no})",
                    derivation_note=conn_desc,
                    must_read_reason=tip,
                    section=best_u.section,
                    source="local",
                    importance=3,
                )
            )
            passage_to_hl_id[best_u.passage_id] = hl_id

        manuscript_connections.append(
            ManuscriptConnection(
                tex_file=cit.file_path,
                line_no=cit.line_no,
                tex_section=cit.section,
                my_citation_snippet=cit.snippet,
                relationship_type=rel_type,
                connection_analysis=conn_desc,
                suggested_writing_tip=tip,
                supporting_highlight_id=hl_id,
                supporting_page=best_u.page,
                supporting_section=best_u.section,
                supporting_quote=comb_q,
            )
        )

    # Reading priority
    has_rel = any(sp.category == "relevance" for sp in summary_points)
    if ref.cited_count >= 2 or (ref.cited_count >= 1 and has_rel):
        priority = "필독"
        p_reason = f"현재 논문에서 {ref.cited_count}회 인용되었으며, 작업 중인 원고와 핵심 주제가 강하게 겹칩니다."
    elif ref.cited_count == 1 or has_rel:
        priority = "권장"
        p_reason = "원고와 연관된 핵심 방법론 또는 비교 결과가 포함되어 있어 주요 문단 하이라이트 중심 정독을 권장합니다."
    else:
        priority = "참고"
        p_reason = "현재 원고에서 직접 인용되지 않았습니다. TL;DR과 핵심 기여 하이라이트 위주로 빠르게 훑어보세요."

    if ref.abstract:
        first_sents = re.split(r"(?<=[.!?])\s+", ref.abstract.strip())
        tldr = " ".join(first_sents[:3])
    elif summary_points and summary_points[0].evidences:
        tldr = summary_points[0].evidences[0].quote
    else:
        tldr = f"{ref.title or ref.cite_key} 논문의 핵심 문단 {len(highlights)}곳을 자동으로 하이라이트했습니다."

    if project and ref.citations:
        cite_secs = ", ".join(dict.fromkeys(c.section for c in ref.citations if c.section))
        relevance_txt = (
            f"내 논문 '{project.manuscript_title}'의 [{cite_secs}] 섹션에서 총 {ref.cited_count}회 인용되었습니다. "
            "상단 '내 논문 연결' 탭에서 내 원고의 각 인용 문장과 이 PDF의 근거 문단을 1:1로 비교하고 바로 이동할 수 있습니다."
        )
    elif project:
        relevance_txt = (
            f"내 논문 '{project.manuscript_title}'의 제목·초록 키워드를 기준으로 관련성 높은 핵심 문단을 자동 탐색했습니다."
        )
    else:
        relevance_txt = "LaTeX 논문 프로젝트를 열면 본문 인용 문맥에 맞춰 필독 문단이 자동 최적화됩니다."

    roadmap: list[ReadingStep] = []
    seen_pages: set[int] = set()
    ordered_hls = sorted(highlights, key=lambda h: (-1 if h.category == "relevance" else 0, h.page))
    for h in ordered_hls:
        if h.page in seen_pages and len(roadmap) >= 4:
            continue
        seen_pages.add(h.page)
        cat_label = HIGHLIGHT_CATEGORIES.get(h.category, ("핵심",))[0]
        roadmap.append(
            ReadingStep(
                order=len(roadmap) + 1,
                label=f"{cat_label} — {h.summary_title}",
                page=h.page,
                section=h.section or f"Page {h.page}",
                goal=h.must_read_reason or h.summary_title,
                highlight_id=h.id,
                est_minutes=3 if h.category in ("core", "limitation") else 5,
            )
        )
        if len(roadmap) >= 5:
            break

    key_contribs = [
        f"[{HIGHLIGHT_CATEGORIES[sp.category][0]}] {sp.evidences[0].quote[:160]} (p.{sp.evidences[0].page})"
        for sp in summary_points
        if sp.evidences
    ][:5]

    analysis = PaperAnalysis(
        ref_id=ref.id,
        backend="local",
        model="오프라인 규칙기반 추출기 (LLM 미사용)",
        reasoning_effort="N/A (규칙 기반)",
        elapsed_sec=round(time.perf_counter() - t0, 2),
        grounded_count=grounded_ev,
        total_evidence_count=total_ev,
        generated_at=utc_now_iso(),
        tldr=tldr,
        reading_priority=priority,
        priority_reason=p_reason,
        relevance_to_my_paper=relevance_txt,
        key_contributions=key_contribs,
        manuscript_connections=manuscript_connections,
        reading_roadmap=roadmap,
        summary_points=summary_points,
    )
    return analysis, highlights


def analyze_paper(
    ref: ReferenceEntry,
    engine: PDFDocumentEngine,
    project: ProjectInfo | None = None,
    config: AIConfig | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[PaperAnalysis, list[HighlightSpan]]:
    """Run grounded summarization & multi-sentence highlight extraction with full telemetry."""
    cfg = config or AIConfig()
    t0 = time.perf_counter()

    def report(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    report("PDF 문단 및 문장 좌표 인덱스 추출 중...")
    passages = engine.extract_passages()

    effective, model_lbl, effort_lbl = resolve_effective_backend(cfg)

    if effective == "local":
        report(f"오프라인 규칙기반 추출기 실행 중 (LLM 미사용 · 추론 레벨: N/A)...")
        return analyze_paper_local(ref, engine, project)

    my_parts = ([project.manuscript_title, project.manuscript_abstract] if project else []) + [c.snippet for c in ref.citations]
    my_tokens = Counter(_tokenize(" ".join(my_parts)))
    budgeted = _select_budgeted_passages(passages, my_tokens, max_chars=42000)
    prompt = _build_analysis_prompt(ref, project, budgeted)
    schema = _build_analysis_schema()

    report(f"{effective.upper()} 분석 실행 중 · 모델: {model_lbl} · 추론 레벨: {effort_lbl} (발췌 {len(budgeted)}문장)...")
    if effective == "codex":
        raw_json, model_used, effort_used = _call_codex_cli(prompt, schema, cfg)
    elif effective == "openai":
        raw_json, model_used, effort_used = _call_openai_compat(prompt, cfg)
    elif effective == "gemini":
        raw_json, model_used, effort_used = _call_gemini_api(prompt, cfg)
    elif effective == "anthropic":
        raw_json, model_used, effort_used = _call_anthropic_api(prompt, cfg)
    else:
        return analyze_paper_local(ref, engine, project)

    report(f"AI 요약 근거를 PDF 다문장 좌표에 100% 정밀 매핑 중 ({model_used} · {effort_used})...")
    elapsed = time.perf_counter() - t0
    return _materialize_analysis_from_json(raw_json, ref, engine, effective, model_used, effort_used, elapsed)


def answer_paper_question(
    question: str,
    ref: ReferenceEntry,
    engine: PDFDocumentEngine,
    project: ProjectInfo | None = None,
    config: AIConfig | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Answer a question about the open PDF with exact clickable multi-sentence page citations."""
    cfg = config or AIConfig()
    passages = [u for u in engine.extract_passages() if not u.is_heading and len(u.text) >= 20]
    q_tokens = Counter(_tokenize(question))

    ranked: list[tuple[float, PassageUnit]] = []
    for u in passages:
        u_toks = _tokenize(u.text)
        if not u_toks:
            continue
        overlap = sum(1.0 + math.log(1 + q_tokens[t]) for t in set(u_toks) if t in q_tokens)
        score = overlap / math.sqrt(len(u_toks) + 3)
        if question.lower() in u.text.lower():
            score += 5.0
        ranked.append((score, u))
    ranked.sort(key=lambda x: x[0], reverse=True)
    top_passages = [u for _, u in ranked[:36]] or passages[:30]

    effective, _, _ = resolve_effective_backend(cfg)

    if effective == "local":
        hits = [u for sc, u in ranked[:4] if sc > 0.15] or passages[:3]
        citations: list[dict[str, Any]] = []
        lines = [f"[오프라인 규칙기반 검색 · LLM 미사용]\n질문 \"{question}\"과 가장 관련이 높은 PDF 근거 문단 {len(hits)}곳입니다:\n"]
        for idx, u in enumerate(hits, 1):
            win = engine.expand_to_paragraph_window(u.passage_id, max_sentences=2) or [u]
            q_txt = " ".join(w.text for w in win)
            rects = merge_line_rects([r for w in win for r in w.rects])
            citations.append({
                "passage_id": u.passage_id,
                "page": u.page,
                "section": u.section,
                "quote": q_txt,
                "rects": rects,
                "explanation": f"{u.page}쪽 [{u.section}] 섹션에서 질문 키워드와 일치하는 문단입니다.",
            })
            lines.append(f"{idx}. [p.{u.page} · {u.section}] {q_txt}")
        lines.append("\n(AI 백엔드를 Codex/OpenAI/Gemini/Anthropic으로 설정하면 이 근거 문단들을 종합해 한국어로 심층 답변합니다.)")
        return "\n".join(lines), citations

    p_text = "\n".join(f"[{u.passage_id} | p.{u.page} | {u.section}] {u.text}" for u in top_passages)
    manuscript_hint = ""
    if project:
        manuscript_hint = f"\n## 참고: 사용자가 작업 중인 내 논문\n- 제목: {project.manuscript_title}\n- 초록: {project.manuscript_abstract[:600]}\n"
    prompt = f"""당신은 학술 논문 정밀 Q&A 어시스턴트입니다. 아래 PDF 원문 발췌만 근거로 한국어로 정확하고 상세하게 답변하세요.
답변에 사용한 근거는 `citations` 배열에 실제 `passage_id`, `end_passage_id`, `page`, 원문 `quote`, 한국어 `explanation`으로 포함하세요.
원문에 없는 내용은 추측하지 말고 명시적으로 "제공된 본문에서 확인되지 않음"이라고 답하세요.
{manuscript_hint}
## 논문: {ref.title} ({ref.year})
## 사용자 질문: {question}

## 관련 PDF 발췌
{p_text}

지정된 JSON 스키마만 출력하세요.
"""
    schema = _build_qa_schema()
    if effective == "codex":
        data, used_m, used_e = _call_codex_cli(prompt, schema, cfg)
    elif effective == "openai":
        data, used_m, used_e = _call_openai_compat(prompt, cfg)
    elif effective == "gemini":
        data, used_m, used_e = _call_gemini_api(prompt, cfg)
    elif effective == "anthropic":
        data, used_m, used_e = _call_anthropic_api(prompt, cfg)
    else:
        return answer_paper_question(question, ref, engine, project, AIConfig(backend="local"))

    citations = []
    for c in data.get("citations") or []:
        pid = str(c.get("passage_id", "")).strip()
        end_pid = str(c.get("end_passage_id", "")).strip()
        raw_pg = int(c.get("page") or 1)
        quote = str(c.get("quote", "")).strip()
        pg, rects, _, _, sec = engine.ground_evidence(raw_pg, quote, passage_id=pid, end_passage_id=end_pid, hint_text=question)
        citations.append({
            "passage_id": pid,
            "page": pg,
            "section": sec,
            "quote": quote,
            "rects": rects,
            "explanation": str(c.get("explanation", "")).strip(),
        })
    ans_header = f"[{effective.upper()} · {used_m} · 추론: {used_e}]\n"
    return ans_header + str(data.get("answer", "")).strip(), citations


def export_analysis_markdown(
    ref: ReferenceEntry,
    analysis: PaperAnalysis,
    highlights: list[HighlightSpan],
) -> str:
    """Render a clean Markdown reading note with model telemetry, manuscript connections, and grounded quotes."""
    lines = [
        f"# {ref.title or ref.cite_key}",
        "",
        f"- **BibTeX Key**: `{ref.cite_key}`",
        f"- **Authors**: {', '.join(ref.authors) or 'Unknown'}",
        f"- **Year / Venue**: {ref.year or 'n.d.'} · {ref.venue or '-'}",
        f"- **DOI / URL**: {ref.doi or ref.url or '-'}",
        f"- **Reading Priority**: **{analysis.reading_priority}** — {analysis.priority_reason}",
        f"- **Analyzer**: `{analysis.backend}` · 모델 `{analysis.model}` · 추론 레벨 `{analysis.reasoning_effort}` · 소요 `{analysis.elapsed_sec}s`",
        "",
        "## TL;DR",
        analysis.tldr or "-",
        "",
        "## 내 논문과의 연관성",
        analysis.relevance_to_my_paper or "-",
        "",
    ]

    if analysis.manuscript_connections:
        lines.append("## 내 LaTeX 논문 인용 ↔ 이 PDF 근거 매핑")
        for mc in analysis.manuscript_connections:
            lines.append(f"### `{mc.tex_file}:{mc.line_no}` ({mc.tex_section}) — [{mc.relationship_type}]")
            lines.append(f"- **내 논문 문장**: {mc.my_citation_snippet}")
            lines.append(f"- **연결 분석**: {mc.connection_analysis}")
            if mc.suggested_writing_tip:
                lines.append(f"- **집필 팁**: {mc.suggested_writing_tip}")
            lines.append(f"- **PDF 근거 (p.{mc.supporting_page} · {mc.supporting_section})**: \"{mc.supporting_quote}\"")
            lines.append("")

    if analysis.reading_roadmap:
        lines.append("## 필독 로드맵")
        for s in analysis.reading_roadmap:
            lines.append(f"{s.order}. **p.{s.page} [{s.section}]** — {s.label}: {s.goal} *(약 {s.est_minutes}분)*")
        lines.append("")

    lines.append("## 구조화 요약 & 하이라이트 근거 설명")
    for idx, sp in enumerate(analysis.summary_points, 1):
        cat_label = HIGHLIGHT_CATEGORIES.get(sp.category, (sp.category,))[0]
        lines.append(f"### {idx}. [{cat_label}] {sp.title}")
        lines.append(sp.summary)
        if sp.manuscript_link_note:
            lines.append(f"\n- **내 논문 연결**: {sp.manuscript_link_note}")
        if sp.must_read_reason:
            lines.append(f"\n> **읽어야 하는 이유**: {sp.must_read_reason}")
        for ev in sp.evidences:
            lines.append(f"\n- **근거 위치**: p.{ev.page} (`{ev.section}`)")
            lines.append(f"  - **원문 하이라이트**: \"{ev.quote}\"")
            if ev.derivation_note:
                lines.append(f"  - **요약 도출 설명**: {ev.derivation_note}")
        lines.append("")

    user_hls = [h for h in highlights if h.source == "user"]
    if user_hls:
        lines.append("## 사용자 직접 하이라이트 & 메모")
        for h in user_hls:
            lines.append(f"- **p.{h.page}**: \"{h.quote}\"")
            if h.derivation_note:
                lines.append(f"  - 메모: {h.derivation_note}")
        lines.append("")

    return "\n".join(lines)
