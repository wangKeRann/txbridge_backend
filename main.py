"""
智慧桥梁健康监测平台 - 100M 带宽 WSS 极速版
双轨制：SQLite 存结构化数据 + uploads/ 存物理文件
运行命令：python -m uvicorn main:app --reload --host 0.0.0.0 --port 8080
"""
import logging
import os
import time
import base64
import sqlite3
import re
import requests
try:
    import alibabacloud_oss_v2 as oss
except ImportError:
    oss = None
import uuid
import json
import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Request, BackgroundTasks, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from config import UPLOADS_ROOT, MODEL_STANDARD_URL, MODEL_CUSTOM_URL
from database import init_db, get_conn
from services.defect_severity import is_high_risk_detection, severity_from_detection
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
    "http://localhost:5500",
    "http://127.0.0.1:5500",
    "http://localhost:5501",
    "http://127.0.0.1:5501",
]

app = FastAPI(title="智慧桥梁监测 API", version="2.0")
logger = logging.getLogger("uvicorn.error")

# ==========================================
# COPC 点云模型 OSS 配置
# ==========================================
# 生产环境建议通过环境变量注入，不要把 AccessKey 写进代码。
OSS_REGION = os.getenv("OSS_REGION", "cn-hangzhou")
OSS_BUCKET = os.getenv("OSS_BUCKET", "bridge-1")
OSS_COPC_KEY = os.getenv("OSS_COPC_KEY", "pointcloud/copc/model.copc.laz")
OSS_SIGN_EXPIRES_SECONDS = int(os.getenv("OSS_SIGN_EXPIRES_SECONDS", "7200"))
OSS_ALLOWED_PREFIX = os.getenv("OSS_ALLOWED_PREFIX", "pointcloud/copc/")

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
# COPC 点云模型访问接口：生成 OSS 临时签名 URL
# ==========================================
def _validate_copc_key(key: str) -> str:
    """
    只允许前端获取 pointcloud/copc/ 下的 .copc.laz 文件。
    防止用户通过 query 参数请求 bucket 内其他对象。
    """
    key = (key or OSS_COPC_KEY).strip()

    if not key:
        raise ValueError("COPC object key cannot be empty")

    if key.startswith("/") or ".." in key or "\\" in key:
        raise ValueError("Invalid COPC object key")

    if not key.startswith(OSS_ALLOWED_PREFIX):
        raise ValueError(f"COPC object key must start with {OSS_ALLOWED_PREFIX}")

    if not key.lower().endswith(".copc.laz"):
        raise ValueError("Only .copc.laz files are allowed")

    return key


def _get_oss_client():
    """创建 OSS SDK V2 客户端。凭证从环境变量读取。"""
    if oss is None:
        raise RuntimeError(
            "缺少依赖 alibabacloud-oss-v2，请先执行：pip install alibabacloud-oss-v2"
        )

    credentials_provider = oss.credentials.EnvironmentVariableCredentialsProvider()

    cfg = oss.config.load_default()
    cfg.credentials_provider = credentials_provider
    cfg.region = OSS_REGION

    return oss.Client(cfg)


@app.get("/api/pointcloud/copc-url")
async def get_pointcloud_copc_url(key: str | None = None):
    """
    返回 COPC 点云文件的 OSS 临时签名 URL。

    前端使用流程：
    1. 请求 /api/pointcloud/copc-url
    2. 拿到 data.url
    3. 交给 Giro3D / COPC viewer 通过 HTTP Range 按需读取

    默认文件：pointcloud/copc/model.copc.laz
    """
    try:
        object_key = _validate_copc_key(key or OSS_COPC_KEY)
        client = _get_oss_client()

        result = client.presign(
            oss.GetObjectRequest(
                bucket=OSS_BUCKET,
                key=object_key,
            ),
            expires=timedelta(seconds=OSS_SIGN_EXPIRES_SECONDS),
        )

        return JSONResponse(
            content={
                "status": "success",
                "bucket": OSS_BUCKET,
                "region": OSS_REGION,
                "key": object_key,
                "url": result.url,
                "expires_in_seconds": OSS_SIGN_EXPIRES_SECONDS,
            }
        )
    except Exception as exc:
        logger.exception("生成 COPC OSS 签名 URL 失败: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "msg": "生成 COPC OSS 签名 URL 失败",
                "detail": str(exc),
            },
        )


@app.get("/api/pointcloud/copc-config")
async def get_pointcloud_copc_config():
    """给前端查看当前后端默认加载哪个 COPC 对象。不会返回 AccessKey。"""
    return JSONResponse(
        content={
            "status": "success",
            "bucket": OSS_BUCKET,
            "region": OSS_REGION,
            "default_key": OSS_COPC_KEY,
            "allowed_prefix": OSS_ALLOWED_PREFIX,
            "expires_in_seconds": OSS_SIGN_EXPIRES_SECONDS,
        }
    )
# ==========================================
# 核心功能 1：落库逻辑 (存在病害且置信度 >= 0.9 自动触发)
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
    with open(archive_dir / raw_filename, "wb") as f:
        f.write(raw_bytes)
        
    # 2. 保存结果图
    det_dir = UPLOADS_ROOT / "results_detect"
    det_dir.mkdir(parents=True, exist_ok=True)
    with open(det_dir / result_filename, "wb") as f:
        f.write(base64.b64decode(result_b64))
        
    # 3. 写入数据库
    conn = get_conn()
    cur = conn.cursor()
    total_defects = int(res_json.get("total_defects", 0) or 0)
    max_confidence = float(res_json.get("max_confidence", 0.0) or 0.0)
    is_high = is_high_risk_detection(total_defects, max_confidence, threshold=0.9)
    severity_level = severity_from_detection(total_defects, max_confidence, high_threshold=0.9, mid_threshold=0.6)

    try:
        cur.execute("""
            INSERT INTO detection_results 
            (cycle_id, filename, raw_path, result_path, op,
             total_defects, defect_counts, max_confidence, has_high_conf,
             fast_total_defects, fast_defect_counts, fast_max_confidence, fast_has_high_conf,
             is_secondary_processed, confidence, severity, remarks)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            cycle_id,
            raw_filename,
            f"/api/uploads/archive_raw/{raw_filename}",
            f"/api/uploads/results_detect/{result_filename}",
            2, 
            total_defects,
            str(res_json.get("defect_counts", {})).replace("'", '"'),
            max_confidence,
            1 if is_high else 0,
            total_defects,
            str(res_json.get("defect_counts", {})).replace("'", '"'),
            max_confidence,
            1 if is_high else 0,
            0, 
            max_confidence,
            severity_level,
            f"实时流高危抓拍 (置信度:{max_confidence})"
        ))
        conn.commit()
        print(f"📸 [自动落库] 高危帧已入库: {raw_filename}")
    except Exception as e:
        print(f"数据库写入异常: {e}")
    finally:
        conn.close()

# ==========================================
# 核心功能 2：WebSocket 实时推流检测 (取代原来的轮询接口)
# ==========================================
@app.websocket("/api/ws/stream/detect")
async def websocket_stream_detect(websocket: WebSocket, project_id: int = 0, cycle_id: int = 0):
    await websocket.accept()
    print(f"📡 [WSS] 实时检测连接开启 (Project:{project_id})")
    
    latest_img_path = UPLOADS_ROOT / "raw" / "latest.jpg"
    last_mtime = 0

    try:
        while True:
            if not latest_img_path.exists():
                await asyncio.sleep(0.5)
                continue
            
            # 只有在 capture_stream.py 更新了图片时才处理
            curr_mtime = os.path.getmtime(latest_img_path)
            if curr_mtime <= last_mtime:
                await asyncio.sleep(0.05) 
                continue
            
            last_mtime = curr_mtime
            
            with open(latest_img_path, "rb") as f:
                raw_bytes = f.read()
            
            try:
                # 调用 8001 进行实时检测
                files = {"file": ("frame.jpg", raw_bytes, "image/jpeg")}
                resp = requests.post(MODEL_STANDARD_URL, files=files, data={"confidence": 0.5}, timeout=2)
                
                if resp.status_code == 200:
                    res_json = resp.json()
                    result_b64 = res_json.get("image_base64", "")
                    max_conf = float(res_json.get("max_confidence", 0.0))
                    total_defects = int(res_json.get("total_defects", 0) or 0)
                    
                    # 规则：存在至少 1 个病害，且最高置信度 >= 0.9
                    is_high = is_high_risk_detection(total_defects, max_conf, threshold=0.9)
                    if is_high and cycle_id > 0:
                        save_critical_frame_to_db(project_id, cycle_id, raw_bytes, result_b64, res_json)
                    
                    # 主动推送到前端
                    await websocket.send_json({
                        "status": "success",
                        "raw_image": f"data:image/jpeg;base64,{base64.b64encode(raw_bytes).decode()}",
                        "result_image": f"data:image/jpeg;base64,{result_b64}" if result_b64 else "",
                        "has_high_conf": is_high,
                        "max_confidence": max_conf
                    })
            except Exception as e:
                print(f"WS 推理异常: {e}")
                
            await asyncio.sleep(0.01)

    except WebSocketDisconnect:
        print("📡 [WSS] 连接已断开")


# ==========================================
# 核心功能 3：批量触发 8002 级联分割 (异步任务)
# ==========================================
def _safe_name(text: str) -> str:
    s = str(text or "").strip()
    # 仅保留中英文、数字、下划线、短横线
    s = re.sub(r"[^\w\u4e00-\u9fa5-]+", "_", s)
    return s[:40] if s else "unknown"


def _save_b64_image(b64_str: str, out_path: Path):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(base64.b64decode(b64_str))


def _as_float(v, default: float | None = None) -> float | None:
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _needs_review_for_defect(det: dict) -> tuple[bool, list[str], dict]:
    """
    病害级复检规则（命中任意一条即 needs_review=1）：
    1) risk_level == 高危
    2) confidence < 0.7
    3) 几何参数落在“高危阈值下界的 5% 临界区间”
    """
    reasons: list[str] = []
    hit: dict = {}

    risk = str(det.get("risk_level") or det.get("riskLevel") or det.get("risk") or det.get("severity") or "").strip()
    if risk == "高危":
        reasons.append("HIGH_RISK")

    conf = _as_float(det.get("confidence"), default=None)
    if conf is not None and conf < 0.7:
        reasons.append("LOW_CONF")
        hit["confidence"] = conf

    disease_type = str(det.get("disease_type") or det.get("disease_name") or det.get("class") or "").strip()
    geom = det.get("geometry_params") or det.get("geom_params") or {}
    if isinstance(geom, str) and geom.strip():
        try:
            geom = json.loads(geom)
        except Exception:
            geom = {}
    if not isinstance(geom, dict):
        geom = {}

    near_items: list[dict] = []

    # 面积类：泛碱(0.2㎡), 剥落(0.1㎡)
    if disease_type in ("泛碱", "剥落"):
        threshold = 0.2 if disease_type == "泛碱" else 0.1
        area = _as_float(geom.get("area_m2"), default=None)
        if area is not None and (threshold * 0.95) <= area < threshold:
            near_items.append(
                {"metric": "area_m2", "value": area, "range": [threshold * 0.95, threshold], "threshold": threshold}
            )

    # 裂缝：长度>=1m 或 宽度>=0.2mm，临界区：长度[0.95,1) 或 宽度[0.19,0.2)
    if disease_type == "裂缝":
        length_m = _as_float(geom.get("length_m"), default=None)
        width_mm = _as_float(geom.get("width_mm"), default=None)
        if length_m is not None and (1.0 * 0.95) <= length_m < 1.0:
            near_items.append({"metric": "length_m", "value": length_m, "range": [0.95, 1.0], "threshold": 1.0})
        if width_mm is not None and (0.2 * 0.95) <= width_mm < 0.2:
            near_items.append({"metric": "width_mm", "value": width_mm, "range": [0.19, 0.2], "threshold": 0.2})

    if near_items:
        reasons.append("NEAR_THRESHOLD")
        hit["near_threshold"] = near_items

    return (len(reasons) > 0), reasons, hit


def perform_secondary_segmentation():
    """后台任务：扫描数据库中高危且未处理的图片，发送给 8002 进行精细分割"""
    conn = get_conn()
    conn.row_factory = sqlite3.Row 
    cur = conn.cursor()
    
    cur.execute("""
        SELECT id, filename, raw_path 
        FROM detection_results 
        WHERE (fast_has_high_conf = 1 OR has_high_conf = 1) AND is_secondary_processed = 0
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
        
        relative_path = raw_path.replace("/api/uploads/", "")
        local_img_path = UPLOADS_ROOT / relative_path
        
        if not local_img_path.exists():
            print(f"❌ 找不到物理文件: {local_img_path}")
            continue
            
        try:
            with open(local_img_path, "rb") as f:
                raw_bytes = f.read()
                
            files = {"file": (filename, raw_bytes, "image/jpeg")}
            resp = requests.post(MODEL_CUSTOM_URL, files=files, timeout=120) 
            
            segment_paths_json = None
            detection_items_json = None
            total_defects_new = None
            defect_counts_new = None
            max_confidence_new = None
            has_high_conf_new = None
            has_high_conf_db = None
            confidence_new = None
            severity_level_new = None
            precise_total_defects_db = None
            precise_max_confidence_db = None
            precise_high_risk_count_db = None
            precise_has_high_risk_db = None
            needs_review_db = None
            needs_review_reasons_db = None
            review_stats_db = None
            if resp.status_code == 200:
                res_json = resp.json()
                detection_items = res_json.get("detections", []) or []

                # 1) 保存全景分割图（作为兜底图）
                segment_paths = []
                seg_b64 = res_json.get("image_base64", "") or ""
                if seg_b64:
                    seg_filename = f"seg_overall_{Path(filename).stem}_{uuid.uuid4().hex[:6]}.jpg"
                    seg_local_path = UPLOADS_ROOT / "results_segment" / seg_filename
                    _save_b64_image(seg_b64, seg_local_path)
                    segment_paths.append(f"/api/uploads/results_segment/{seg_filename}")

                # 2) 保存每病害单图，并写回 single_image_path，移除 single_image_base64
                new_items = []
                if isinstance(detection_items, list) and detection_items:
                    for i, det in enumerate(detection_items, start=1):
                        det = dict(det or {})
                        single_b64 = det.get("single_image_base64") or ""
                        disease_type = det.get("disease_type") or det.get("disease_name") or "unknown"
                        disease_type_safe = _safe_name(disease_type)

                        single_path_api = ""
                        if single_b64:
                            single_filename = f"seg_single_{i}_{disease_type_safe}_{uuid.uuid4().hex[:6]}.jpg"
                            single_local_path = UPLOADS_ROOT / "results_segment" / single_filename
                            _save_b64_image(single_b64, single_local_path)
                            single_path_api = f"/api/uploads/results_segment/{single_filename}"

                        det.pop("single_image_base64", None)
                        det["single_image_path"] = single_path_api
                        new_items.append(det)

                # 3) 复检规则（病害级 + 图片级聚合）
                reasons_counter = {"HIGH_RISK": 0, "LOW_CONF": 0, "NEAR_THRESHOLD": 0}
                aggregated_reasons: set[str] = set()
                needs_review_count = 0
                precise_high_risk_count = 0
                for det in new_items:
                    needs_review, reasons, hit = _needs_review_for_defect(det)
                    det["needs_review"] = 1 if needs_review else 0
                    det["needs_review_reasons"] = reasons
                    det["review_threshold_hit"] = hit
                    risk = str(
                        det.get("risk_level")
                        or det.get("riskLevel")
                        or det.get("risk")
                        or det.get("severity")
                        or ""
                    ).strip()
                    det["defect_high_risk"] = 1 if risk == "高危" else 0
                    if det["defect_high_risk"] == 1:
                        precise_high_risk_count += 1
                    if needs_review:
                        needs_review_count += 1
                        for r in reasons:
                            aggregated_reasons.add(r)
                            if r in reasons_counter:
                                reasons_counter[r] += 1

                needs_review_db = 1 if needs_review_count > 0 else 0
                needs_review_reasons_db = json.dumps(sorted(list(aggregated_reasons)), ensure_ascii=False)
                review_stats_db = json.dumps(
                    {
                        "total": len(new_items),
                        "needs_review": needs_review_count,
                        "high_risk": reasons_counter["HIGH_RISK"],
                        "low_conf": reasons_counter["LOW_CONF"],
                        "near_threshold": reasons_counter["NEAR_THRESHOLD"],
                    },
                    ensure_ascii=False,
                )

                # 4) 统计信息（按 new_items 计算）
                detection_items_json = json.dumps(new_items, ensure_ascii=False)
                segment_paths_json = json.dumps(segment_paths, ensure_ascii=False)
                total_defects_new = len(new_items)
                counts = {}
                max_conf = 0.0
                for it in new_items:
                    cls_name = (
                        it.get("disease_type")
                        or it.get("disease_name")
                        or it.get("class")
                        or "未知"
                    )
                    counts[cls_name] = int(counts.get(cls_name, 0)) + 1
                    try:
                        c = float(it.get("confidence") or 0.0)
                        if c > max_conf:
                            max_conf = c
                    except (TypeError, ValueError):
                        pass

                defect_counts_new = json.dumps(counts, ensure_ascii=False)
                max_confidence_new = max_conf
                precise_total_defects_db = total_defects_new
                precise_max_confidence_db = max_confidence_new
                precise_high_risk_count_db = precise_high_risk_count
                precise_has_high_risk_db = 1 if precise_high_risk_count > 0 else 0
                has_high_conf_new = is_high_risk_detection(
                    total_defects_new, max_confidence_new, threshold=0.9
                )
                has_high_conf_db = 1 if has_high_conf_new else 0
                severity_level_new = severity_from_detection(
                    total_defects_new,
                    max_confidence_new,
                    high_threshold=0.9,
                    mid_threshold=0.6,
                )
                confidence_new = max_confidence_new

                print(
                    f"✅ 任务 ID [{task_id}] 分割完成！病害数={total_defects_new}，需复检={needs_review_count}"
                )
            
            # 无论是否成功都标记为已处理，防止卡任务
            cur.execute("""
                UPDATE detection_results 
                SET segment_paths = ?,
                    detection_items = COALESCE(?, detection_items),
                    total_defects = COALESCE(?, total_defects),
                    defect_counts = COALESCE(?, defect_counts),
                    max_confidence = COALESCE(?, max_confidence),
                    has_high_conf = COALESCE(?, has_high_conf),
                    confidence = COALESCE(?, confidence),
                    severity = COALESCE(?, severity),
                    precise_total_defects = COALESCE(?, precise_total_defects),
                    precise_max_confidence = COALESCE(?, precise_max_confidence),
                    precise_high_risk_count = COALESCE(?, precise_high_risk_count),
                    precise_has_high_risk = COALESCE(?, precise_has_high_risk),
                    needs_review = COALESCE(?, needs_review),
                    needs_review_reasons = COALESCE(?, needs_review_reasons),
                    review_stats = COALESCE(?, review_stats),
                    is_secondary_processed = 1, op = 1
                WHERE id = ?
            """, (
                segment_paths_json,
                detection_items_json,
                total_defects_new,
                defect_counts_new,
                max_confidence_new,
                    has_high_conf_db,
                confidence_new,
                severity_level_new,
                precise_total_defects_db,
                precise_max_confidence_db,
                precise_high_risk_count_db,
                precise_has_high_risk_db,
                needs_review_db,
                needs_review_reasons_db,
                review_stats_db,
                task_id
            ))
            conn.commit()
                
        except Exception as e:
            print(f"执行 8002 分割任务异常: {e}")

    conn.close()

@app.post("/api/trigger_secondary_segmentation")
async def api_trigger_secondary_segmentation(background_tasks: BackgroundTasks):
    background_tasks.add_task(perform_secondary_segmentation)
    return {"status": "success", "msg": "级联分割任务已提交到后台执行"}

# --- 路由与静态挂载 ---
API_PREFIX = "/api"
app.include_router(cycles_router, prefix=API_PREFIX)
app.include_router(projects_router, prefix=API_PREFIX)
app.include_router(detect_router, prefix=API_PREFIX)
app.include_router(reviews_router, prefix=API_PREFIX)
app.include_router(work_orders_router, prefix=API_PREFIX)
app.include_router(mini_program_router, prefix=API_PREFIX)

UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/api/uploads", StaticFiles(directory=str(UPLOADS_ROOT.resolve())), name="uploads")

@app.on_event("startup")
def startup():
    init_db()


@app.get("/api/forward_to_ai")
async def forward_to_ai(request: Request):
    """
    AI 智能体访问前置接口
    前端点击按钮后先请求这里，后端处理完业务逻辑后下发真实的 AI URL
    """
    # 1. 业务逻辑处理：你可以在这里获取 request.cookies 进行鉴权验证
    client_ip = request.client.host
    print(f"📡 [AI 访问请求] 收到来自 {client_ip} 的 AI 助手访问请求")

    # 2. 记录日志到数据库（可选，利用你已有的 SQLite 连接）
    # conn = get_conn()
    # cur = conn.cursor()
    # cur.execute("INSERT INTO access_logs (ip, action, time) VALUES (?, ?, ?)", (client_ip, "OPEN_AI", datetime.now()))
    # conn.commit()
    # conn.close()

    # 3. 业务逻辑放行：告诉前端跳转到 Nginx 代理好的 /chat 路由
    # 巧妙之处：Nginx 接管 /chat 后，会自动把它极其高效地穿透转发给本地的 5003 端口
    return JSONResponse(
        content={
            "status": "success",
            "msg": "授权成功",
            "redirect_url": "/chat",
        }
    )


@app.get("/")
def root():
    return {"msg": "txbridge.cn 安全 API 运行中", "docs": "/docs"}

if __name__ == "__main__":
    import uvicorn
    # 阿里云 100M 带宽下，建议监听 127.0.0.1 由 Nginx 转发
    uvicorn.run(app, host="127.0.0.1", port=8080)
