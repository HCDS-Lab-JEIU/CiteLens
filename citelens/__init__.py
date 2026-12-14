"""CiteLens — LaTeX Reference Manager & Grounded Smart Paper Reader."""
from pathlib import Path
import os

APP_NAME = "CiteLens"
APP_SUBTITLE = "LaTeX 논문 레퍼런스 취합 & 근거 기반 스마트 리더"
APP_VERSION = "0.1.0"
ROOT_DIR = Path(__file__).resolve().parent.parent


def default_data_dir() -> Path:
    """Store app database and downloaded PDFs outside LaTeX paper folders."""
    override = os.environ.get("CITELENS_DATA_DIR")
    if override:
        path = Path(override)
    else:
        path = ROOT_DIR / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path
