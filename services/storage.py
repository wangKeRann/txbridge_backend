"""文件存储路径逻辑"""
from pathlib import Path

from config import UPLOADS_ROOT


def get_project_path(project_id: int) -> Path:
    return UPLOADS_ROOT / f"project_{project_id}"


def get_cycle_path(project_id: int, cycle_id: int) -> Path:
    return get_project_path(project_id) / f"cycle_{cycle_id}"


def ensure_cycle_dirs(project_id: int, cycle_id: int):
    base = get_cycle_path(project_id, cycle_id)
    (base / "raw").mkdir(parents=True, exist_ok=True)
    (base / "results").mkdir(parents=True, exist_ok=True)
