"""配置"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"
UPLOADS_ROOT = BASE_DIR / "uploads"

# 模型权重（优先使用 split.pt，其次 best.pt）
SEGMENT_MODEL_CANDIDATES = [
    BASE_DIR / "split.pt",
    BASE_DIR / "best.pt",
]

