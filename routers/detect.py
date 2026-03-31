import base64
import shutil
import uuid
import json
from pathlib import Path
import httpx
from fastapi import APIRouter, HTTPException, UploadFile, File, Form

from config import MODEL_STANDARD_URL, MODEL_CUSTOM_URL
from database import get_conn
from services import ensure_cycle_dirs, get_cycle_path
from services.defect_severity import is_high_risk_detection, severity_from_detection

router = APIRouter(prefix="", tags=["detect"])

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
    
    # 【核心修复 1】：根据 op 决定投递目标
    target_url = MODEL_STANDARD_URL if op == 2 else MODEL_CUSTOM_URL

    has_high_conf = False
    max_confidence = 0.0
    total_defects = 0
    defect_counts = {}
    severity_level = "轻微"
    detection_items = []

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
        else:
            # 8002 分割接口返回的明细（包含风险等级/几何参数）
            detection_items = body.get("detections", []) or []
            if detection_items:
                total_defects = len(detection_items)
                # 兼容 worker 里 disease_type / chinese_class / class 三种字段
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
    
    # 【核心修复 3】：如果是直接分割 (op=1)，则标记为已二次处理
    is_secondary = 1 if op == 1 else 0
    segment_paths_json = json.dumps([db_result_path]) if op == 1 else None

    cur.execute(
        """INSERT INTO detection_results 
           (cycle_id, filename, raw_path, result_path, op, total_defects, defect_counts, max_confidence, has_high_conf, is_secondary_processed, segment_paths, detection_items, confidence, severity, remarks)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
def list_detection_results(cycle_id: int):
    conn = get_conn()
    cur = conn.cursor()
    # 确保包含了 segment_paths
    cur.execute(
        """SELECT id, filename, raw_path, result_path, segment_paths, op, total_defects, defect_counts, detection_items, confidence, severity, review_status,
                  work_order_id,
                  max_confidence, has_high_conf, is_secondary_processed, remarks
           FROM detection_results WHERE cycle_id = ? ORDER BY id DESC""",
        (cycle_id,),
    )
    rows = cur.fetchall()
    conn.close()
    items = []
    for r in rows:
        d = dict(r)
        # 兼容历史数据：如果 severity/confidence 当初没写入，则按统计值动态补齐
        if not d.get("severity"):
            try:
                d["confidence"] = float(d.get("confidence") or d.get("max_confidence") or 0.0)
            except (TypeError, ValueError):
                d["confidence"] = 0.0
            d["severity"] = severity_from_detection(
                d.get("total_defects", 0),
                float(d.get("max_confidence") or 0.0),
                high_threshold=0.9,
                mid_threshold=0.6,
            )
        # 一病害一行：优先使用 detection_items 展开
        det_items = d.get("detection_items")
        parsed_det_items = []
        if isinstance(det_items, str) and det_items.strip():
            try:
                parsed_det_items = json.loads(det_items)
            except Exception:
                parsed_det_items = []
        elif isinstance(det_items, list):
            parsed_det_items = det_items

        if isinstance(parsed_det_items, list) and parsed_det_items:
            per_type_counter = {}
            for idx, it in enumerate(parsed_det_items, start=1):
                cls_name = (
                    it.get("disease_type")
                    or it.get("chinese_class")
                    or it.get("class")
                    or "未知"
                )
                per_type_counter[cls_name] = per_type_counter.get(cls_name, 0) + 1
                disease_no = it.get("disease_no") or per_type_counter[cls_name]
                disease_name = it.get("disease_name") or f"{disease_no}{cls_name}"
                conf_v = it.get("confidence")
                try:
                    conf_float = float(conf_v) if conf_v is not None else 0.0
                except (TypeError, ValueError):
                    conf_float = 0.0

                geom_text = it.get("geometry_text")
                if not geom_text and it.get("geometry_params"):
                    geom_text = json.dumps(it.get("geometry_params"), ensure_ascii=False)

                row = dict(d)
                row["disease_no"] = disease_no
                row["disease_name"] = disease_name
                row["disease_type"] = cls_name
                row["risk_level"] = it.get("risk_level") or row.get("severity") or "未知"
                row["geometry_text"] = geom_text or ""
                row["confidence"] = conf_float
                row["max_confidence"] = conf_float
                row["defect_counts"] = {cls_name: 1}
                row["remarks"] = row.get("remarks") or ""
                items.append(row)
        else:
            # 兼容历史记录：仍按一图一行返回
            items.append(d)
    return items