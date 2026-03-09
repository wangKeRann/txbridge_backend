"""病害检测 API"""
import shutil
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, UploadFile, File, Form

from config import MODEL_STANDARD_URL, MODEL_CUSTOM_URL
from database import get_conn
from services import ensure_cycle_dirs, get_cycle_path

router = APIRouter(prefix="/api", tags=["detect"])


@router.post("/detect")
async def detect_upload(
    file: UploadFile = File(...),
    project_id: int = Form(...),
    cycle_id: int = Form(...),
    confidence: float = Form(0.5),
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

    # 3. 将原图发送给本地的算力节点
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            with open(raw_path, "rb") as image_file:
                files = {"file": (unique_name, image_file, "image/jpeg")}
                data = {"confidence": confidence, "iou": iou}

                response = await client.post(target_url, files=files, data=data)
                response.raise_for_status()

                # 4. 把本地算力节点处理好的图片流，直接保存为结果图
                with open(result_path, "wb") as res_file:
                    res_file.write(response.content)

    except httpx.RequestError as exc:
        conn.close()
        raise HTTPException(status_code=503, detail=f"无法连接到本地算力节点: {exc}")
    except httpx.HTTPStatusError as exc:
        conn.close()
        raise HTTPException(status_code=500, detail=f"模型推理报错: {exc.response.text}")
    except Exception as exc:
        conn.close()
        raise HTTPException(status_code=500, detail=f"系统错误: {exc}")

    raw_rel = f"project_{project_id}/cycle_{cycle_id}/raw/{unique_name}"
    result_rel = f"project_{project_id}/cycle_{cycle_id}/results/{result_name}"
    cur.execute(
        """INSERT INTO detection_results 
           (cycle_id, filename, raw_path, result_path, defect_type, geom_params, severity, confidence)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            cycle_id,
            file.filename or unique_name,
            raw_rel,
            result_rel,
            "横向裂缝",
            "长:120, 宽:5, 面积:600",
            "高危",
            round(confidence, 2),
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
        "defect_type": "横向裂缝",
        "geom_params": "长:120, 宽:5, 面积:600",
        "severity": "高危",
        "confidence": round(confidence, 2),
    }


@router.get("/detection-results", response_model=list)
def list_detection_results(cycle_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, filename, raw_path, result_path, defect_type, geom_params, severity, confidence 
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
