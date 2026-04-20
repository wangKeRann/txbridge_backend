import base64
import shutil
import uuid
import json
from pathlib import Path
import httpx
from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Query
from pydantic import BaseModel

from config import MODEL_STANDARD_URL, MODEL_CUSTOM_URL, UPLOADS_ROOT
from database import get_conn
from services import ensure_cycle_dirs, get_cycle_path
from services.defect_severity import is_high_risk_detection, severity_from_detection

router = APIRouter(prefix="", tags=["detect"])

def _as_float(v, default: float | None = None) -> float | None:
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _needs_review_for_defect(det: dict) -> tuple[int, list[str], dict]:
    """
    病害级复检规则（命中任意一条即 needs_review=1）：
    1) risk_level == 高危
    2) confidence < 0.7
    3) 几何参数落在“高危阈值下界的 5% 临界区间”
    """
    reasons: list[str] = []
    hit: dict = {}

    risk = str(
        det.get("risk_level")
        or det.get("riskLevel")
        or det.get("risk")
        or det.get("severity")
        or ""
    ).strip()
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
    if disease_type in ("泛碱", "剥落"):
        threshold = 0.2 if disease_type == "泛碱" else 0.1
        area = _as_float(geom.get("area_m2"), default=None)
        if area is not None and (threshold * 0.95) <= area < threshold:
            near_items.append(
                {"metric": "area_m2", "value": area, "range": [threshold * 0.95, threshold], "threshold": threshold}
            )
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

    return (1 if reasons else 0), reasons, hit


def _aggregate_needs_review(items: list[dict]) -> tuple[list[dict], int, str, str]:
    new_items: list[dict] = []
    reasons_counter = {"HIGH_RISK": 0, "LOW_CONF": 0, "NEAR_THRESHOLD": 0}
    aggregated_reasons: set[str] = set()
    needs_review_count = 0

    for det in items:
        det = dict(det or {})
        risk = str(
            det.get("risk_level")
            or det.get("riskLevel")
            or det.get("risk")
            or det.get("severity")
            or ""
        ).strip()
        det["defect_high_risk"] = 1 if risk == "高危" else 0
        needs_review, reasons, hit = _needs_review_for_defect(det)
        det["needs_review"] = needs_review
        det["needs_review_reasons"] = reasons
        det["review_threshold_hit"] = hit
        if needs_review:
            needs_review_count += 1
            for r in reasons:
                aggregated_reasons.add(r)
                if r in reasons_counter:
                    reasons_counter[r] += 1
        new_items.append(det)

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
    return new_items, needs_review_db, needs_review_reasons_db, review_stats_db


class SegmentRequest(BaseModel):
    record_id: int  # 之前 detect 存入数据库的记录 ID

@router.post("/detect")
async def detect_upload(
    file: UploadFile = File(...),
    project_id: int = Form(...),
    cycle_id: int = Form(...),
    iou: float = Form(0.45),
    op: int = Form(2), # 默认为 2 (矩形检测)
):
    """
    固定映射逻辑：
    op=2: 矩形检测 -> 投递给 8001 (MODEL_STANDARD_URL)
    op=1: 像素分割 -> 投递给 8002 (MODEL_CUSTOM_URL)
    """
    if op not in (1, 2):
        raise HTTPException(status_code=400, detail="不支持的检测模式")

    conn = get_conn()
    cur = conn.cursor()
    
    # 验证周期
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (cycle_id, project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    # 路径准备
    ensure_cycle_dirs(project_id, cycle_id)
    raw_dir = get_cycle_path(project_id, cycle_id) / "raw"
    result_dir = get_cycle_path(project_id, cycle_id) / "results"

    ext = Path(file.filename or "img").suffix or ".jpg"
    unique_name = f"{uuid.uuid4().hex}{ext}"
    raw_path = raw_dir / unique_name

    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    result_name = f"result_{unique_name}"
    result_path = result_dir / result_name
    
    # 根据 op 决定投递目标
    target_url = MODEL_STANDARD_URL if op == 2 else MODEL_CUSTOM_URL

    has_high_conf = False
    max_confidence = 0.0
    total_defects = 0
    defect_counts = {}
    severity_level = "轻微"
    detection_items = []
    fast_total_defects = 0
    fast_defect_counts = {}
    fast_max_confidence = 0.0
    fast_has_high_conf = 0
    precise_total_defects = 0
    precise_max_confidence = 0.0
    precise_high_risk_count = 0
    precise_has_high_risk = 0

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            with open(raw_path, "rb") as image_file:
                files = {"file": (unique_name, image_file, "image/jpeg")}
                data = {"confidence": 0.5, "iou": iou}
                response = await client.post(target_url, files=files, data=data)
                
                if response.status_code != 200:
                    raise HTTPException(status_code=response.status_code, detail=f"算力节点报错: {response.text}")
                
        body = response.json()
        image_b64 = body.get("image_base64")
        
        # 仅 8001(op=2) 会返回检测统计字段
        if op == 2:
            max_confidence = float(body.get("max_confidence", 0.0))
            total_defects = body.get("total_defects", 0)
            defect_counts = body.get("defect_counts", {})
            detection_items = body.get("detections", []) or []
            has_high_conf = is_high_risk_detection(total_defects, max_confidence, threshold=0.9)
            severity_level = severity_from_detection(total_defects, max_confidence, high_threshold=0.9, mid_threshold=0.6)
            fast_total_defects = int(total_defects or 0)
            fast_defect_counts = defect_counts
            fast_max_confidence = float(max_confidence or 0.0)
            fast_has_high_conf = 1 if has_high_conf else 0
        else:
            # 8002 分割接口返回的明细（包含风险等级/几何参数）
            detection_items = body.get("detections", []) or []
            if detection_items:
                total_defects = len(detection_items)
                counts = {}
                max_conf = 0.0
                for it in detection_items:
                    cls_name = (
                        it.get("disease_type")
                        or it.get("chinese_class")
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
                defect_counts = counts
                max_confidence = max_conf
                has_high_conf = is_high_risk_detection(total_defects, max_confidence, threshold=0.9)
                severity_level = severity_from_detection(total_defects, max_confidence, high_threshold=0.9, mid_threshold=0.6)
                precise_total_defects = int(total_defects or 0)
                precise_max_confidence = float(max_confidence or 0.0)
                for det in detection_items:
                    risk = str(
                        det.get("risk_level")
                        or det.get("riskLevel")
                        or det.get("risk")
                        or det.get("severity")
                        or ""
                    ).strip()
                    if risk == "高危":
                        precise_high_risk_count += 1
                    det["defect_high_risk"] = 1 if risk == "高危" else 0
                precise_has_high_risk = 1 if precise_high_risk_count > 0 else 0
        
        if not image_b64:
            raise HTTPException(status_code=500, detail="算力节点未返回结果图")
            
        with open(result_path, "wb") as res_file:
            res_file.write(base64.b64decode(image_b64))
            
    except Exception as exc:
        if conn: conn.close()
        raise HTTPException(status_code=500, detail=f"通信或算力接口错误: {exc}")

    # 数据库路径处理
    db_raw_path = f"/api/uploads/project_{project_id}/cycle_{cycle_id}/raw/{unique_name}"
    db_result_path = f"/api/uploads/project_{project_id}/cycle_{cycle_id}/results/{result_name}"
    
    # 如果是直接分割 (op=1)，则标记为已二次处理
    is_secondary = 1 if op == 1 else 0
    segment_paths_json = json.dumps([db_result_path]) if op == 1 else None

    cur.execute(
        """INSERT INTO detection_results 
           (cycle_id, filename, raw_path, result_path, op,
            total_defects, defect_counts, max_confidence, has_high_conf,
            fast_total_defects, fast_defect_counts, fast_max_confidence, fast_has_high_conf,
            precise_total_defects, precise_max_confidence, precise_high_risk_count, precise_has_high_risk,
            is_secondary_processed, segment_paths, detection_items, confidence, severity, remarks)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            cycle_id, 
            file.filename or unique_name, 
            db_raw_path, 
            db_result_path, 
            op, 
            total_defects, 
            str(defect_counts).replace("'", '"'), 
            max_confidence, 
            1 if has_high_conf else 0, 
            fast_total_defects,
            json.dumps(fast_defect_counts, ensure_ascii=False) if fast_defect_counts else None,
            fast_max_confidence,
            fast_has_high_conf,
            precise_total_defects,
            precise_max_confidence,
            precise_high_risk_count,
            precise_has_high_risk,
            is_secondary,
            segment_paths_json,
            json.dumps(detection_items, ensure_ascii=False),
            max_confidence,
            severity_level,
            "手动上传检测"
        )
    )
    res_id = cur.lastrowid
    conn.commit()
    conn.close()

    return {
        "id": res_id,
        "filename": file.filename or unique_name,
        "raw_path": db_raw_path,
        "result_path": db_result_path,
        "op": op,
        "has_high_conf": has_high_conf,
        "max_confidence": max_confidence,
        "severity": severity_level,
        "defect_counts": defect_counts,
        "detections": detection_items,
    }

@router.get("/detection-results", response_model=list)
def list_detection_results(
    cycle_id: int = Query(...),
    view_mode: str = Query("fast", pattern="^(fast|precise)$"),
    high_conf: str = Query("all", pattern="^(all|1|0)$"),
):
    conn = get_conn()
    cur = conn.cursor()
    where = ["cycle_id = ?"]
    params = [cycle_id]
    # 仅快速识别视图支持高置信度筛选
    if view_mode == "fast" and high_conf in ("1", "0"):
        where.append("COALESCE(fast_has_high_conf, has_high_conf) = ?")
        params.append(int(high_conf))

    sql = f"""
        SELECT
            id, cycle_id, filename, raw_path, result_path, segment_paths, op,
            total_defects, defect_counts, max_confidence, has_high_conf,
            fast_total_defects, fast_defect_counts, fast_max_confidence, fast_has_high_conf,
            precise_total_defects, precise_max_confidence, precise_high_risk_count, precise_has_high_risk,
            is_secondary_processed, detection_items, defect_type, geom_params,
            severity, confidence, review_status, work_order_id, remarks, created_at,
            needs_review, needs_review_reasons, review_stats
        FROM detection_results
        WHERE {" AND ".join(where)}
        ORDER BY id DESC
    """
    cur.execute(sql, params)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    if view_mode == "fast":
        return rows

    # precise: 一病害一行
    precise_rows = []
    for row in rows:
        dets_raw = row.get("detection_items")
        try:
            dets = json.loads(dets_raw) if dets_raw else []
            if not isinstance(dets, list):
                dets = []
        except Exception:
            dets = []

        # 优先第一张 segment 图
        seg_first = ""
        try:
            segs = json.loads(row.get("segment_paths") or "[]")
            if isinstance(segs, list) and segs:
                seg_first = segs[0]
        except Exception:
            pass

        for idx, d in enumerate(dets):
            precise_rows.append(
                {
                    "id": row["id"],
                    "virtual_id": f"{row['id']}_{idx}",
                    "source_result_id": row["id"],
                    "cycle_id": row["cycle_id"],
                    "raw_path": row.get("raw_path"),
                    "result_path": row.get("result_path"),
                    "segment_path": d.get("single_image_path") or seg_first,
                    "single_image_path": d.get("single_image_path"),
                    "work_order_id": row.get("work_order_id"),
                    "review_status": row.get("review_status"),
                    # 病害级字段不回退到图片级，避免“连片确认”污染
                    "defect_review_status": d.get("review_status", 0),
                    "risk_level": d.get("risk_level") or d.get("severity"),
                    "review_action": d.get("review_action"),
                    "manual_level": d.get("manual_level"),
                    "final_level": d.get("final_level"),
                    "param_status": d.get("param_status"),
                    "disposition": d.get("disposition"),
                    "needs_review": d.get("needs_review"),
                    "needs_review_reasons": d.get("needs_review_reasons"),
                    "created_at": row.get("created_at"),
                    "defect_index": idx + 1,
                    "defect_type": d.get("disease_type")
                    or d.get("disease_name")
                    or d.get("class")
                    or d.get("chinese_class")
                    or row.get("defect_type"),
                    "defect_high_risk": d.get("defect_high_risk", 1 if (d.get("risk_level") == "高危") else 0),
                    "confidence": d.get("confidence", row.get("confidence")),
                    "severity": d.get("severity")
                    or d.get("risk_level")
                    or row.get("severity"),
                    "geom_params": d.get("bbox")
                    or d.get("polygon")
                    or d.get("geom")
                    or d.get("geometry_params")
                    or row.get("geom_params"),
                }
            )
    return precise_rows


@router.post("/deep-segment")
async def deep_segment(req: SegmentRequest):
    """
    对已有检测记录进行二次深度分割，仅需传入 detection_results.id。
    """
    conn = get_conn()
    cur = conn.cursor()

    # 1. 查出原图信息
    cur.execute(
        """
        SELECT 
            dr.raw_path,
            dr.cycle_id,
            dr.filename,
            dr.fast_has_high_conf,
            dr.has_high_conf,
            ic.project_id
        FROM detection_results dr
        JOIN inspection_cycles ic ON dr.cycle_id = ic.id
        WHERE dr.id = ?
        """,
        (req.record_id,),
    )
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="记录不存在")

    raw_path_db = row["raw_path"]
    project_id = row["project_id"]
    cycle_id = row["cycle_id"]
    # 流程门禁：必须先通过 8001 图片级判定（存在病害且最高置信度>0.9）才能进入 8002
    fast_gate = int(row["fast_has_high_conf"] or 0)
    legacy_gate = int(row["has_high_conf"] or 0)
    if fast_gate != 1 and legacy_gate != 1:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail="该记录未通过快速识别门禁（需存在病害且最高置信度>0.9），不允许直接进入精准定位",
        )

    rel_path = str(raw_path_db or "").lstrip("/")
    if rel_path.startswith("api/uploads/"):
        rel_path = rel_path[len("api/uploads/") :]
    elif rel_path.startswith("/api/uploads/"):
        rel_path = rel_path[len("/api/uploads/") :]
    elif rel_path.startswith("uploads/"):
        rel_path = rel_path[len("uploads/") :]

    physical_raw_path = UPLOADS_ROOT / rel_path
    if not physical_raw_path.is_file():
        conn.close()
        raise HTTPException(status_code=404, detail="原始图片文件不存在")

    # 2. 请求 8002 分割服务
    async with httpx.AsyncClient(timeout=120.0) as client:
        with open(physical_raw_path, "rb") as image_file:
            files = {"file": (row["filename"], image_file, "image/jpeg")}
            data = {"confidence": 0.5, "iou": 0.45}
            try:
                res_seg = await client.post(MODEL_CUSTOM_URL, files=files, data=data)
            except Exception as exc:
                conn.close()
                raise HTTPException(status_code=500, detail=f"分割节点通信失败: {exc}")

            if res_seg.status_code != 200:
                conn.close()
                raise HTTPException(status_code=500, detail="分割节点报错")

            body_seg = res_seg.json()

    # 3. 解析云端返回的检测数据，并把单图 Base64 解码落盘到主后端本地
    detection_items = body_seg.get("detections", [])
    
    # 获取主后端的保存目录 (uploads/project_x/cycle_y/results)
    result_dir = get_cycle_path(project_id, cycle_id) / "results"
    result_dir.mkdir(parents=True, exist_ok=True)
    
    db_segment_paths = [] # 记录所有的分割图路径
    
    # 遍历每个病害，把它专属的 Base64 解码成真正的图片文件
    for item in detection_items:
        b64_str = item.get("single_image_base64")
        if b64_str:
            disease_name = item.get("disease_name", "unknown")
            single_name = f"seg_single_{disease_name}_{uuid.uuid4().hex[:6]}.jpg"
            single_path = result_dir / single_name
            
            try:
                # 写入主后端的本地硬盘
                with open(single_path, "wb") as f:
                    f.write(base64.b64decode(b64_str))
                
                # 生成可供前端访问的 URL 路径
                rel_url = f"/api/uploads/project_{project_id}/cycle_{cycle_id}/results/{single_name}"
                db_segment_paths.append(rel_url)
                
                # 把这个本地的 URL 存进 single_image_path 字段
                item["single_image_path"] = rel_url
                
                # 删除庞大的 Base64 字符串，防止把数据库撑爆
                del item["single_image_base64"]
            except Exception as e:
                print(f"保存单病害图片失败: {e}")

    # 3.1 计算复检标记（病害级 + 图片级聚合）
    if not isinstance(detection_items, list):
        detection_items = []
    detection_items, needs_review_db, needs_review_reasons_db, review_stats_db = _aggregate_needs_review(detection_items)
    precise_total_defects = len(detection_items)
    precise_max_confidence = 0.0
    precise_high_risk_count = 0
    for det in detection_items:
        c = _as_float(det.get("confidence"), default=0.0) or 0.0
        if c > precise_max_confidence:
            precise_max_confidence = c
        if int(det.get("defect_high_risk") or 0) == 1:
            precise_high_risk_count += 1
    precise_has_high_risk = 1 if precise_high_risk_count > 0 else 0

    # 4. 更新数据库该条记录
    cur.execute(
        """
        UPDATE detection_results 
        SET segment_paths = ?, 
            detection_items = ?,
            is_secondary_processed = 1,
            precise_total_defects = ?,
            precise_max_confidence = ?,
            precise_high_risk_count = ?,
            precise_has_high_risk = ?,
            needs_review = ?,
            needs_review_reasons = ?,
            review_stats = ?
        WHERE id = ?
        """,
        (
            json.dumps(db_segment_paths, ensure_ascii=False),
            json.dumps(detection_items, ensure_ascii=False),
            precise_total_defects,
            precise_max_confidence,
            precise_high_risk_count,
            precise_has_high_risk,
            needs_review_db,
            needs_review_reasons_db,
            review_stats_db,
            req.record_id,
        ),
    )
    conn.commit()
    conn.close()

    return {
        "msg": "深度量化完成",
        "segment_paths": db_segment_paths,
        "detections": detection_items,
    }