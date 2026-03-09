"""病害检测 API"""
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile, File, Form

from database import get_conn
from services import ensure_cycle_dirs, get_cycle_path
from services.ml.segment import run_segment_on_image

router = APIRouter(prefix="/api", tags=["detect"])


@router.post("/detect")
def detect_upload(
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
    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    result_name = f"result_{unique_name}"
    result_path = result_dir / result_name

    # 根据前端传入的 op 选择不同模型
    if op == 2:
        try:
            run_segment_on_image(raw_path, result_path, confidence=confidence, iou=iou)
        except Exception as exc:
            conn.close()
            raise HTTPException(status_code=500, detail=f"模型推理失败: {exc}")
    else:
        # 默认行为：直接拷贝原图作为“结果图”
        shutil.copy(raw_path, result_path)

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
