"""配置"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"
UPLOADS_ROOT = BASE_DIR / "uploads"

# 本地模型服务地址，可通过环境变量覆盖
MODEL_STANDARD_URL = os.getenv("MODEL_STANDARD_URL", "http://127.0.0.1:8001/segment")
MODEL_CUSTOM_URL = os.getenv("MODEL_CUSTOM_URL", "http://127.0.0.1:8002/segment")
