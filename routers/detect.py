import base64
import shutil
import uuid
from pathlib import Path
import httpx
from fastapi import APIRouter, HTTPException, UploadFile, File, Form

from config import MODEL_STANDARD_URL, MODEL_CUSTOM_URL
from database import get_conn
from services import ensure_cycle_dirs, get_cycle_path
from services.defect_severity import defect_type_eng_to_cn, random_geom_and_severity

router = APIRouter(prefix="", tags=["detect"])

@router.post("/detect")
async def detect_upload(
    file: UploadFile = File(...),
    project_id: int = Form(...),
    cycle_id: int = Form(...),
    iou: float = Form(0.45),
    op: int = Form(1),
):
    """
    修正后的映射逻辑：
    op=1: 标准检测 -> 投递给本地 8001 (MODEL_STANDARD_URL) -> 调用 /api/detect
    op=2: 魔改分割 -> 投递给本地 8002 (MODEL_CUSTOM_URL)   -> 调用 /api/segment
    """
    if op not in (1, 2):
        raise HTTPException(status_code=400, detail="不支持的检测模式")

    conn = get_conn()
    cur = conn.cursor()
    
    # 验证周期是否存在
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (cycle_id, project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    # 准备保存路径
    ensure_cycle_dirs(project_id, cycle_id)
    raw_dir = get_cycle_path(project_id, cycle_id) / "raw"
    result_dir = get_cycle_path(project_id, cycle_id) / "results"

    ext = Path(file.filename or "img").suffix or ".jpg"
    unique_name = f"{uuid.uuid4().hex}{ext}"
    raw_path = raw_dir / unique_name

    # 1. 保存原图到云端
    with open(raw_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    result_name = f"result_{unique_name}"
    result_path = result_dir / result_name
    
    # --- 核心修正点：op=1 对应 Standard(8001)，op=2 对应 Custom(8002) ---
    if op == 1:
        target_url = MODEL_STANDARD_URL  # 投递给 8001
    else:
        target_url = MODEL_CUSTOM_URL    # 投递给 8002

    # 3. 请求本地算力节点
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
        detections = body.get("detections") or []
        
        if not image_b64:
            raise HTTPException(status_code=500, detail="算力节点未返回结果图")
            
        with open(result_path, "wb") as res_file:
            res_file.write(base64.b64decode(image_b64))
            
    except Exception as exc:
        if conn: conn.close()
        raise HTTPException(status_code=500, detail=f"通信或算力接口错误: {exc}")

    # 4. 结果处理
    defect_type_cn = "裂缝"
    if detections:
        first_class = detections[0].get("class") or "crack"
        defect_type_cn = defect_type_eng_to_cn(first_class)
    
    geom_params, severity = random_geom_and_severity(defect_type_cn)

    # 5. 存入数据库
    raw_rel = f"project_{project_id}/cycle_{cycle_id}/raw/{unique_name}"
    result_rel = f"project_{project_id}/cycle_{cycle_id}/results/{result_name}"

    cur.execute(
        """INSERT INTO detection_results 
           (cycle_id, filename, raw_path, result_path, op, defect_type, geom_params, severity, remarks)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (cycle_id, file.filename or unique_name, raw_rel, result_rel, op, defect_type_cn, geom_params, severity, None)
    )
    res_id = cur.lastrowid
    conn.commit()
    conn.close()

    return {
        "id": res_id,
        "filename": file.filename or unique_name,
        "raw_url": f"/api/uploads/{raw_rel}",
        "result_url": f"/api/uploads/{result_rel}",
        "op": op,
        "defect_type": defect_type_cn,
        "geom_params": geom_params,
        "severity": severity,
        "remarks": None
    }

@router.get("/detection-results", response_model=list)
def list_detection_results(cycle_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, filename, raw_path, result_path, op, defect_type, geom_params, severity, remarks
           FROM detection_results WHERE cycle_id = ? ORDER BY id DESC""",
        (cycle_id,),
    )
    rows = cur.fetchall()
    conn.close()
    
    items = []
    for r in rows:
        d = dict(r)
        d["raw_url"] = f"/api/uploads/{d['raw_path']}" if d.get("raw_path") else None
        d["result_url"] = f"/api/uploads/{d['result_path']}" if d.get("result_path") else None
        items.append(d)
    return items