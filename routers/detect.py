"""病害检测 API"""
import base64
import shutil
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, UploadFile, File, Form

from config import MODEL_STANDARD_URL, MODEL_CUSTOM_URL
from database import get_conn
from models import DetectionResultRemarksUpdate
from services import ensure_cycle_dirs, get_cycle_path
from services.defect_severity import defect_type_eng_to_cn, random_geom_and_severity

router = APIRouter(prefix="/api", tags=["detect"])


@router.post("/detect")
async def detect_upload(
    file: UploadFile = File(...),
    project_id: int = Form(...),
    cycle_id: int = Form(...),
    iou: float = Form(0.45),
    op: int = Form(1),
):
    if op not in (1, 2):
        raise HTTPException(status_code=400, detail="不支持的检测模式")

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (cycle_id, project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    ensure_cycle_dirs(project_id, cycle_id)
    raw_dir = get_cycle_path(project_id, cycle_id) / "raw"
    result_dir = get_cycle_path(project_id, cycle_id) / "results"

    ext = Path(file.filename or "img").suffix or ".jpg"
    unique_name = f"{uuid.uuid4().hex}{ext}"
    raw_path = raw_dir / unique_name

    # 1. 先把原图保存在云端 uploads/ 目录
    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    result_name = f"result_{unique_name}"
    result_path = result_dir / result_name

    # 2. 选择要请求的本地模型 URL（从 config 中读取，支持环境变量覆盖）
    target_url = MODEL_CUSTOM_URL if op == 2 else MODEL_STANDARD_URL

    # 3. 将原图发送给本地算力节点，接收 JSON：image_base64 + detections
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            with open(raw_path, "rb") as image_file:
                files = {"file": (unique_name, image_file, "image/jpeg")}
                data = {"confidence": 0.5, "iou": iou}
                response = await client.post(target_url, files=files, data=data)
                response.raise_for_status()
        body = response.json()
        image_b64 = body.get("image_base64")
        detections = body.get("detections") or []
        if not image_b64:
            raise HTTPException(status_code=500, detail="算力节点未返回结果图")
        image_bytes = base64.b64decode(image_b64)
        with open(result_path, "wb") as res_file:
            res_file.write(image_bytes)
    except httpx.RequestError as exc:
        conn.close()
        raise HTTPException(status_code=503, detail=f"无法连接到本地算力节点: {exc}")
    except httpx.HTTPStatusError as exc:
        conn.close()
        raise HTTPException(status_code=500, detail=f"模型推理报错: {exc.response.text}")
    except Exception as exc:
        conn.close()
        raise HTTPException(status_code=500, detail=f"系统错误: {exc}")

    # 病害类型：采用模型标注结果（取第一个检测框类别），无检测时默认“裂缝”
    defect_type_cn = "裂缝"
    if detections:
        first_class = detections[0].get("class") or "crack"
        defect_type_cn = defect_type_eng_to_cn(first_class)
    # 几何参数随机生成，严重程度按文档规则划分
    geom_params, severity = random_geom_and_severity(defect_type_cn)

    raw_rel = f"project_{project_id}/cycle_{cycle_id}/raw/{unique_name}"
    result_rel = f"project_{project_id}/cycle_{cycle_id}/results/{result_name}"
    cur.execute(
        """INSERT INTO detection_results 
           (cycle_id, filename, raw_path, result_path, op, defect_type, geom_params, severity, remarks)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            cycle_id,
            file.filename or unique_name,
            raw_rel,
            result_rel,
            op,
            defect_type_cn,
            geom_params,
            severity,
            None,
        ),
    )
    res_id = cur.lastrowid
    conn.commit()
    conn.close()

    return {
        "id": res_id,
        "filename": file.filename or unique_name,
        "raw_url": f"/uploads/{raw_rel}",
        "result_url": f"/uploads/{result_rel}",
        "op": op,
        "defect_type": defect_type_cn,
        "geom_params": geom_params,
        "severity": severity,
        "remarks": None,
    }


@router.get("/detection-results", response_model=list)
def list_detection_results(cycle_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, filename, raw_path, result_path, op, defect_type, geom_params, severity,
                  review_status, work_order_id, remarks
           FROM detection_results WHERE cycle_id = ? ORDER BY id DESC""",
        (cycle_id,),
    )
    rows = cur.fetchall()
    conn.close()
    items = []
    for r in rows:
        d = dict(r)
        d["raw_url"] = f"/uploads/{d['raw_path']}" if d["raw_path"] else None
        d["result_url"] = f"/uploads/{d['result_path']}" if d["result_path"] else None
        items.append(d)
    return items


@router.patch("/detection-results/{result_id}")
@router.put("/detection-results/{result_id}")
@router.post("/detection-results/{result_id}")
def update_detection_result_remarks(result_id: int, payload: DetectionResultRemarksUpdate):
    """仅更新该条检测记录的备注（remarks），供前端表格 Input 修改后保存。"""
    remarks = payload.remarks or ""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE detection_results SET remarks = ? WHERE id = ?", (remarks, result_id))
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="检测记录不存在")
    conn.commit()
    conn.close()
    return {"id": result_id, "remarks": remarks, "msg": "已更新"}
