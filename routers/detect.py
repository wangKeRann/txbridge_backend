import base64
import shutil
import uuid
import json
from pathlib import Path
import httpx
from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from pydantic import BaseModel

from config import MODEL_STANDARD_URL, MODEL_CUSTOM_URL, UPLOADS_ROOT
from database import get_conn
from services import ensure_cycle_dirs, get_cycle_path
from services.defect_severity import is_high_risk_detection, severity_from_detection

router = APIRouter(prefix="", tags=["detect"])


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
    
    # 如果是直接分割 (op=1)，则标记为已二次处理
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
            # 与派单侧对齐：idx 从 0 开始
            for idx, it in enumerate(parsed_det_items):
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
                row["virtual_id"] = f"{d['id']}_{idx}"
                row["defect_work_order_id"] = it.get("work_order_id")
                row["disease_no"] = disease_no
                row["disease_name"] = disease_name
                row["disease_type"] = cls_name
                row["risk_level"] = it.get("risk_level") or row.get("severity") or "未知"
                row["geometry_text"] = geom_text or ""
                row["confidence"] = conf_float
                row["max_confidence"] = conf_float
                row["defect_counts"] = {cls_name: 1}
                row["remarks"] = row.get("remarks") or ""
                
                # 如果该病害有专属单图，则覆盖 segment_paths，前端点击该行时就显示这张单病害图
                single_img = it.get("single_image_path")
                if single_img:
                    row["segment_paths"] = json.dumps([single_img], ensure_ascii=False)

                items.append(row)
        else:
            # 兼容历史记录：仍按一图一行返回
            d["virtual_id"] = str(d["id"])
            d["defect_work_order_id"] = d.get("work_order_id")
            items.append(d)
    return items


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

    # 4. 更新数据库该条记录
    cur.execute(
        """
        UPDATE detection_results 
        SET segment_paths = ?, 
            detection_items = ?,
            is_secondary_processed = 1
        WHERE id = ?
        """,
        (
            json.dumps(db_segment_paths, ensure_ascii=False),
            json.dumps(detection_items, ensure_ascii=False),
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