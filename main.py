"""
智慧桥梁健康监测平台 - FastAPI 入口
双轨制：SQLite 存结构化数据 + uploads/ 存物理文件
运行命令：python -m uvicorn main:app --reload --host 0.0.0.0 --port 8080
"""
import logging
import os
import time
import base64
import sqlite3
import requests
import uuid
import json
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from config import UPLOADS_ROOT, MODEL_STANDARD_URL, MODEL_CUSTOM_URL
from database import init_db, get_conn
from routers import (
    projects_router,
    cycles_router,
    detect_router,
    reviews_router,
    work_orders_router,
    mini_program_router,
)

# CORS 允许的来源
ALLOWED_ORIGINS = [
    "https://txbridge.cn",
    "http://47.110.239.162:32567",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]

app = FastAPI(title="智慧桥梁监测 API", version="1.0")
logger = logging.getLogger("uvicorn.error")

def _cors_headers(origin: str | None):
    if origin and origin in ALLOWED_ORIGINS:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
        }
    return {}

@app.middleware("http")
async def force_cors_on_all_responses(request: Request, call_next):
    origin = request.headers.get("origin")
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.exception("Request failed: %s", exc)
        response = JSONResponse(
            status_code=500,
            content={"detail": str(exc)},
            headers=_cors_headers(origin),
        )
    for k, v in _cors_headers(origin).items():
        response.headers[k] = v
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==========================================
# 核心功能 1：实时监控视频流抓拍逻辑 (由 capture_stream.py 配合)
# ==========================================
def save_critical_frame_to_db(project_id: int, cycle_id: int, raw_bytes: bytes, result_b64: str, res_json: dict):
    """保存高危帧物理文件并写入 SQLite 数据库"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    uid = uuid.uuid4().hex[:6]
    base_filename = f"dji_{timestamp}_{uid}"
    
    raw_filename = f"{base_filename}_raw.jpg"
    result_filename = f"{base_filename}_det.jpg"
    
    # 1. 保存文件到 uploads/archive_raw (存档)
    archive_dir = UPLOADS_ROOT / "archive_raw"
    archive_dir.mkdir(parents=True, exist_ok=True)
    raw_path = archive_dir / raw_filename
    with open(raw_path, "wb") as f:
        f.write(raw_bytes)
        
    # 2. 保存带框的检测图到 results_detect
    result_path = UPLOADS_ROOT / "results_detect" / result_filename
    with open(result_path, "wb") as f:
        f.write(base64.b64decode(result_b64))
        
    # 3. 写入数据库
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO detection_results 
            (cycle_id, filename, raw_path, result_path, op, total_defects, defect_counts, max_confidence, has_high_conf, is_secondary_processed, remarks)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            cycle_id,
            raw_filename,
            f"/api/uploads/archive_raw/{raw_filename}",
            f"/api/uploads/results_detect/{result_filename}",
            2, # 实时抓拍默认为 op=2 (检测)
            res_json.get("total_defects", 0),
            str(res_json.get("defect_counts", {})).replace("'", '"'),
            res_json.get("max_confidence", 0.0),
            1, # has_high_conf
            0, # 未进行 8002 二次处理
            "无人机实时流高危抓拍"
        ))
        conn.commit()
        print(f"📸 [高危拦截] 已抓拍病害并存入数据库: {raw_filename}")
    except Exception as e:
        print(f"数据库写入异常: {e}")
    finally:
        conn.close()


@app.get("/api/stream/latest")
async def get_latest_stream_frame(project_id: int = 0, cycle_id: int = 0):
    """前端轮询接口，获取由独立进程 capture_stream.py 截取的最新帧并进行 8001 检测"""
    latest_img_path = UPLOADS_ROOT / "raw" / "latest.jpg"
    
    if not latest_img_path.exists():
        return {"status": "waiting", "msg": "等待无人机推流中...", "raw_image": "", "result_image": ""}
        
    with open(latest_img_path, "rb") as f:
        raw_bytes = f.read()
    raw_b64 = base64.b64encode(raw_bytes).decode('utf-8')
    
    result_b64 = ""
    has_high_conf = False
    
    try:
        # 调用 8001 进行实时初筛
        files = {"file": ("frame.jpg", raw_bytes, "image/jpeg")}
        data = {"confidence": 0.5, "iou": 0.45}
        resp = requests.post(MODEL_STANDARD_URL, files=files, data=data, timeout=5)
        
        if resp.status_code == 200:
            res_json = resp.json()
            result_b64 = res_json.get("image_base64", "")
            has_high_conf = res_json.get("has_high_conf", False)
            
            # 只有明确传了有效的 cycle_id 且发现高危病害时，才触发抓拍落库
            if has_high_conf and cycle_id > 0:
                save_critical_frame_to_db(project_id, cycle_id, raw_bytes, result_b64, res_json)
                
    except Exception as e:
        print(f"AI 8001 推理异常: {e}")

    return {
        "status": "success",
        "msg": "发现高危！" if has_high_conf else "巡检正常",
        "raw_image": f"data:image/jpeg;base64,{raw_b64}",
        "result_image": f"data:image/jpeg;base64,{result_b64}" if result_b64 else "",
        "has_high_conf": has_high_conf
    }


# ==========================================
# 核心功能 2：批量触发 8002 级联分割 (后台异步任务)
# ==========================================
def perform_secondary_segmentation():
    """后台任务：扫描数据库中高危且未处理的图片，发送给 8002 进行精细分割"""
    conn = get_conn()
    conn.row_factory = sqlite3.Row # 确保可以通过键名访问字段
    cur = conn.cursor()
    
    # 查找所有高危 (1) 且未被二次处理 (0) 的记录
    cur.execute("""
        SELECT id, filename, raw_path 
        FROM detection_results 
        WHERE has_high_conf = 1 AND is_secondary_processed = 0
    """)
    tasks = cur.fetchall()
    
    if not tasks:
        conn.close()
        return

    print(f"🔍 [级联分割任务] 发现 {len(tasks)} 个待处理高危病害，启动 8002 分割...")

    for task in tasks:
        task_id = task["id"]
        filename = task["filename"]
        raw_path = task["raw_path"] 
        
        # 物理路径转换：去掉数据库中的 /api/uploads/ 前缀
        relative_path = raw_path.replace("/api/uploads/", "")
        local_img_path = UPLOADS_ROOT / relative_path
        
        if not local_img_path.exists():
            print(f"❌ 找不到物理文件: {local_img_path}")
            continue
            
        try:
            with open(local_img_path, "rb") as f:
                raw_bytes = f.read()
                
            # 发送给 8002 进行精细分割，增加 timeout 到 120s 应对复杂分割
            files = {"file": (filename, raw_bytes, "image/jpeg")}
            resp = requests.post(MODEL_CUSTOM_URL, files=files, timeout=120) 
            
            segment_paths_json = None
            if resp.status_code == 200:
                res_json = resp.json()
                seg_b64 = res_json.get("image_base64", "")
                if seg_b64:
                    # 保存结果图到专门的文件夹
                    seg_filename = f"seg_{filename}"
                    seg_local_path = UPLOADS_ROOT / "results_segment" / seg_filename
                    
                    # 🌟 核心修复：在写文件之前，强制创建所有不存在的父级目录！
                    seg_local_path.parent.mkdir(parents=True, exist_ok=True)
                    
                    with open(seg_local_path, "wb") as f:
                        f.write(base64.b64decode(seg_b64))
                    # 路径存入数据库
                    segment_paths_json = json.dumps([f"/api/uploads/results_segment/{seg_filename}"])
                    print(f"✅ 任务 ID [{task_id}] 分割完成，图片已保存！")
                else:
                    print(f"⚠️ 任务 [{task_id}] 8002 未返回图片（可能未识别到目标）。")
            else:
                print(f"❌ 8002 服务请求失败，状态码: {resp.status_code}")
                
            # 🌟 关键修复：无论 8002 返回是否成功，均强制将该记录标记为“已处理”，避免前端轮询死循环
            cur.execute("""
                UPDATE detection_results 
                SET segment_paths = ?, 
                    is_secondary_processed = 1,
                    op = 1
                WHERE id = ?
            """, (segment_paths_json, task_id))
            conn.commit()
                
        except Exception as e:
            print(f"执行 8002 分割任务异常: {e}")

    conn.close()
    print("🏁 [级联分割任务] 批处理结束。")

@app.post("/api/trigger_secondary_segmentation")
async def api_trigger_secondary_segmentation(background_tasks: BackgroundTasks):
    """手动或自动触发后台 8002 分割任务的 API 接口"""
    background_tasks.add_task(perform_secondary_segmentation)
    return {"status": "success", "msg": "级联分割任务已提交到后台执行"}

# ==========================================


# --- 路由挂载 ---
API_PREFIX = "/api"
app.include_router(cycles_router, prefix=API_PREFIX)
app.include_router(projects_router, prefix=API_PREFIX)
app.include_router(detect_router, prefix=API_PREFIX)
app.include_router(reviews_router, prefix=API_PREFIX)
app.include_router(work_orders_router, prefix=API_PREFIX)
app.include_router(mini_program_router, prefix=API_PREFIX)

# --- 静态文件映射 (uploads 目录映射到 /api/uploads 路由) ---
UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/api/uploads", StaticFiles(directory=str(UPLOADS_ROOT.resolve())), name="uploads")

@app.on_event("startup")
def startup():
    init_db()

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errs = exc.errors()
    msg = errs[0].get("msg", "参数校验失败") if errs else "校验失败"
    origin = request.headers.get("origin")
    return JSONResponse(
        status_code=422,
        content={"detail": [{"msg": msg}]},
        headers=_cors_headers(origin),
    )

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled Server Error: %s", exc)
    origin = request.headers.get("origin")
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误，请检查后端控制台日志"},
        headers=_cors_headers(origin),
    )

@app.get("/")
def root():
    return {"msg": "智慧桥梁健康监测平台 API 运行中", "docs": "/docs"}

if __name__ == "__main__":
    import uvicorn
    # 启动 8080 端口服务
    uvicorn.run(app, host="0.0.0.0", port=8080)