"""配置"""
import os
from pathlib import Path

# 基础路径
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"
UPLOADS_ROOT = BASE_DIR / "uploads"

# --- 模型服务配置 ---

# 1. 映射标准检测模型 (8001 端口)
# 注意：确保本地 8001 Worker 代码中定义的是 @router.post("/detect")
MODEL_STANDARD_URL = os.getenv("MODEL_STANDARD_URL", "http://127.0.0.1:8001/api/detect")

# 2. 映射魔改版分割模型 (8002 端口)
# 注意：确保本地 8002 Worker 代码中定义的是 @router.post("/segment")
MODEL_CUSTOM_URL = os.getenv("MODEL_CUSTOM_URL", "http://127.0.0.1:8002/api/segment")

# 3. 对外 API 基础地址
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "https://txbridge.cn/api")