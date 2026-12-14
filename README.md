# CiteLens

**LaTeX 논문 레퍼런스 취합(EndNote 스타일) · 오픈액세스 PDF 수집 · 근거 기반 스마트 논문 리더**

[HCDS Lab · JEIU](https://github.com/HCDS-Lab-JEIU)에서 LaTeX 논문 집필([HCDS Paper Studio](https://github.com/HCDS-Lab-JEIU/HCDS-Paper-Studio))과 함께 사용할 수 있도록 만든 **Python + PyQt6 + PyMuPDF** 데스크톱 앱입니다. 작업 중인 LaTeX 논문 폴더를 열면 `.bib` 참고문헌과 `.tex` 본문 인용 문맥을 자동으로 취합·정리하고, 오픈액세스 PDF를 내려받거나 로컬 PDF를 자동 매칭하며, **내 논문 기준으로 꼭 읽어야 할 문단을 PDF 위에 직접 하이라이트하고 "어떤 부분에서 어떻게 내용을 요약했는지" 양방향으로 설명**합니다.

[공개 예제 따라 하기](#공개-예제-따라-하기) · [AI 모델과 추론 레벨 설정](#ai-모델과-추론-레벨-설정) · [화면별 사용법](docs/user-guide/README.md) · [설치와 실행](#설치와-실행) · [데이터와 전송 범위](#데이터와-전송-범위) · [MIT 라이선스](LICENSE)

[![CiteLens 라이브러리 화면에서 공개 예제 논문의 참고문헌, 본문 인용 횟수와 인용 문맥을 정리한 모습](docs/images/library.png)](docs/images/library.png)

---

## 핵심 기능 한눈에 보기

| 영역 | 주요 기능 |
| --- | --- |
| **EndNote 스타일 레퍼런스 관리** | LaTeX 폴더 열기/드래그로 `.bib`·`.tex` 자동 스캔, 본문 인용 횟수·섹션·줄번호·문맥 자동 추출, 스마트 컬렉션(인용됨/미인용/PDF 보유/요약 완료/필독★/중복 점검), 사용자 그룹·태그·메모, Crossref·OpenAlex·Semantic Scholar 메타데이터 자동 보완, APA/IEEE/ACM/LaTeX/정규화 BibTeX 복사 및 내보내기 |
| **오픈액세스 PDF 수집 & 자동 매칭** | Direct/arXiv · OpenAlex · CVF Open Access(CVPR/ICCV/WACV) · Unpaywall · Semantic Scholar · HAL · Europe PMC · DBLP · Crossref · 심층 HTML 추출 2단계 탐색, 브라우저 확인이 필요한 OA 논문은 `브라우저 OA` 링크로 분리 보관, **`Downloads`/로컬 폴더 PDF DOI·제목 자동 일괄 매칭** |
| **근거 기반 스마트 PDF 리더** | HiDPI 연속 스크롤 PDF 뷰어, 목차(Outline), 본문 검색(`Ctrl+F`), 다크 페이퍼 모드, 드래그 직접 하이라이트·메모, **6가지 의미별 색상 다문장 문단 하이라이트**, 클릭 시 **원문 발췌 + "어떤 부분에서 어떻게 요약했는지" 양방향 근거 설명**, 추천 필독 로드맵, 근거 페이지 점프 Q&A, **하이라이트 포함 PDF / 마크다운 읽기 노트 내보내기** |
| **내 논문(`.tex`) ↔ PDF 1:1 연결** | 스마트 리더의 **`내 논문`** 탭에서 내 원고의 실제 `\cite` 문장과 이 PDF의 대응 근거 문단을 1:1로 비교하고, 인용 관계 분류(근거 지지 / 비교 대상 / 방법 차용 / 한계 보완)와 원고 보강 팁을 제공 |

[![스마트 리더에서 다문장 문단 하이라이트, 요약 근거 설명 드로어와 분석 엔진 정보를 나란히 본 화면](docs/images/reader.png)](docs/images/reader.png)

---

## 설치와 실행

Windows 64비트와 Python 3.11 이상(권장 Python 3.12) 기준입니다.

| 준비할 도구 | 사용 목적 |
| --- | --- |
| [Python 3.11+](https://www.python.org/downloads/windows/) 또는 [uv](https://docs.astral.sh/uv/) | 앱 실행. `PyQt6`, `PyMuPDF`, `requests`를 설치합니다. |
| [Codex CLI](https://github.com/openai/codex) 또는 LLM API 키 *(선택)* | 심층 AI 요약·필독 하이라이트·Q&A에 사용합니다. 없어도 **오프라인 규칙기반 추출기**와 모든 레퍼런스 관리·PDF 뷰어 기능이 즉시 동작합니다. |

### 방법 1. `uv`로 빠르게 설치·실행 (권장)

```powershell
git clone https://github.com/HCDS-Lab-JEIU/CiteLens.git
cd CiteLens
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.\CiteLens.cmd
```

### 방법 2. 일반 Python(`venv` + `pip`)으로 설치·실행

```powershell
git clone https://github.com/HCDS-Lab-JEIU/CiteLens.git
cd CiteLens
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\CiteLens.cmd
```

- 특정 LaTeX 논문 폴더를 바로 열려면 실행 시 폴더 경로를 인자로 전달할 수 있습니다:
  ```powershell
  .\.venv\Scripts\python.exe app.py "C:\path\to\your-latex-paper"
  ```
- 실행기 `CiteLens.cmd`는 `.venv\Scripts\pythonw.exe`가 있으면 콘솔 창 없이 바로 앱을 띄웁니다.

---

## 공개 예제 따라 하기

처음 실행하면 저장소에 포함된 공개 예제 [Neural-Rendering-Survey](examples/Neural-Rendering-Survey/main.tex)가 자동으로 열립니다. 상단 프로젝트 선택 목록에서 언제든 **`📘 Neural-Rendering-Survey (공개 예제)`**를 다시 열 수 있습니다.

| 화면 | 해볼 작업 | 확인할 결과 |
| --- | --- | --- |
| [라이브러리](docs/user-guide/README.md#라이브러리와-endnote-레퍼런스-정리) · `Ctrl+1` | `kerbl20233dgs` 행을 클릭하고 오른쪽 **개요 · 인용** 탭과 **인용 복사** 탭을 확인합니다. | `main.tex`의 `Explicit Gaussian Primitives`·`Discussion` 절에서 총 2회 인용된 원고 문맥과 APA/IEEE/ACM/LaTeX 인용문이 표시됩니다. |
| [PDF 수집 & 매칭](docs/user-guide/README.md#pdf-자동-다운로드와-로컬-자동-매칭) | 상단 **PDF 일괄 다운**을 누르거나 `kerbl20233dgs`에서 **PDF 받기**를 누릅니다. | arXiv 등 공개 오픈액세스 소스에서 PDF를 받아 `CiteLens/data/pdfs/`에 저장합니다(원본 LaTeX 폴더는 건드리지 않습니다). |
| [스마트 리더](docs/user-guide/README.md#스마트-리더와-양방향-하이라이트-근거-설명) · `Ctrl+2` | PDF가 확보된 행을 더블클릭해 스마트 리더를 열고 **AI 심층 요약** 또는 **규칙 추출**을 누릅니다. | PDF 위에 6색 의미별 **다문장 문단 하이라이트**가 그려지며, 하이라이트나 요약 카드의 `p.X 하이라이트 보기 →`를 클릭하면 원문 발췌와 **요약 도출 설명**이 양방향으로 동기화됩니다. |
| [내 논문 연결](docs/user-guide/README.md#내-논문-인용-연결-탭) | 리더 오른쪽의 **`내 논문(N)`** 탭을 클릭합니다. | 내 `.tex` 원고의 실제 인용 문장과 대응하는 PDF 근거 문단이 1:1 카드로 정리되어 바로 점프할 수 있습니다. |

---

## AI 모델과 추론 레벨 설정

상단 오른쪽 **AI 상태 배지**를 누르거나 `Ctrl+,`를 눌러 분석 엔진·모델·추론 레벨을 자유롭게 선택할 수 있습니다.

<a href="docs/images/models.png"><img src="docs/images/models.png" width="520" alt="Codex CLI 모델 목록과 추론 레벨, API 및 기관 프록시를 설정하는 CiteLens 설정 창"></a>

| 백엔드 | 특징 | 비고 |
| --- | --- | --- |
| **자동 선택 (Auto)** | API 키 → 설치된 Codex CLI → 오프라인 규칙기반 순 자동 선택 | 기본값 |
| **Codex CLI** | Windows Store `OpenAI.Codex` 최신 버전을 자동 감지하고 모델 카탈로그(`codex debug models`)와 추론 레벨(`Low`~`Ultra`) 선택 지원 | 별도 API 키 불필요 (`codex login` 계정 사용) |
| **OpenAI / 호환 API** | OpenAI 공식 API 및 **Ollama · vLLM · DeepSeek** 등 `/v1/chat/completions` 호환 서버 지원 | 로컬 LLM 사용 시 `Base URL`에 `http://localhost:11434/v1` 입력 |
| **Google Gemini / Anthropic Claude** | 각 공식 REST API 직접 연동 | API 키 또는 환경변수(`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`) 인식 |
| **오프라인 규칙기반 추출기** | LLM·네트워크 없이 즉시 다문장 문단 하이라이트 및 인용 매칭 수행 | 무료 · 결과 카드에 `LLM 미사용 / N/A`로 명확히 표기 |

모든 분석 결과 상단에는 **실제 실행된 엔진, 모델명, 추론 레벨, 소요 시간, 하이라이트 매핑 성공률**이 투명하게 기록됩니다.

---

## 데이터와 전송 범위

- **원본 LaTeX 폴더 비오염 원칙**: CiteLens의 SQLite 데이터베이스(`citelens.sqlite3`), 다운로드된 PDF, 하이라이트, 요약·Q&A 기록은 모두 앱 내부 `CiteLens/data/`(또는 환경변수 `CITELENS_DATA_DIR`)에 저장됩니다. 사용자의 LaTeX 논문 폴더 안에는 임시 파일이나 PDF를 생성하지 않습니다.
- **외부 전송 범위**:
  - **메타데이터 보완 · PDF 다운로드**를 실행할 때만 해당 참고문헌의 제목·DOI·arXiv ID가 Crossref, OpenAlex, Unpaywall, Semantic Scholar, HAL, Europe PMC, DBLP, arXiv, CVF Open Access에 조회됩니다.
  - **AI 심층 요약 · Q&A**를 실행할 때만 선택한 AI 백엔드(Codex CLI 또는 설정한 API)로 대상 PDF의 발췌 문단과 작업 중인 원고의 제목·초록·인용 문맥이 전송됩니다. **규칙 추출(오프라인)** 모드에서는 어떠한 외부 전송도 일어나지 않습니다.
- **설정 보안**: API 키를 입력하면 로컬 `CiteLens/data/citelens.sqlite3`에 저장됩니다. 공유 PC에서는 환경변수(`OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`) 사용을 권장합니다.

---

## 개발과 테스트

최상위 [app.py](app.py)가 [citelens/ui/main_window.py](citelens/ui/main_window.py)의 메인 창을 실행합니다.

| 폴더 / 파일 | 담당 기능 |
| --- | --- |
| `citelens/models.py` | 프로젝트, 레퍼런스, 인용 문맥, 하이라이트, 요약, 내 논문 연결 데이터 모델 |
| `citelens/core/bibtex.py` | BibTeX 파서·정규화기, LaTeX 악센트 디코더, 중복/품질 점검, EndNote 인용 포매터 |
| `citelens/core/latex_scanner.py` | LaTeX `.bib`/`.tex` 스캐너, 원고 초록 및 `\cite*` 인용 문맥 추출 |
| `citelens/core/downloader.py` | 10+ 학술 소스 OA PDF 탐색기, 메타데이터 보완기, 로컬 PDF DOI/제목 자동 매처 |
| `citelens/core/pdf_engine.py` | PyMuPDF 문단·문장 추출, 5단계 100% 좌표 매핑, HiDPI 렌더링, 주석 포함 PDF 내보내기 |
| `citelens/core/analyzer.py` | Codex/OpenAI/Gemini/Anthropic 및 오프라인 규칙기반 심층 요약·하이라이트·Q&A 엔진 |
| `citelens/core/storage.py` | SQLite 영속 저장소 (재스캔 시 사용자 PDF·별표·그룹·메모·하이라이트 보존) |
| `citelens/ui/` | PyQt6 라이브러리, 스마트 PDF 뷰어, 근거 설명/내 논문 연결 패널, 설정·내보내기 다이얼로그 |
| `examples/Neural-Rendering-Survey/` | 공개 예제 LaTeX 원고 및 `.bib` 파일 |
| `tests/` | 단위 테스트 및 오프스크린 PyQt6 GUI 통합 스모크 테스트 |

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

기여 전 [개발 지침](AGENTS.md)과 opt-in [공개 파일 목록](.gitignore)을 확인하세요. 이 저장소의 코드와 문서는 [MIT 라이선스](LICENSE)를 따릅니다. 외부 라이브러리(`PyQt6`, `PyMuPDF`, `requests`)에는 각 패키지의 라이선스가 적용됩니다.
