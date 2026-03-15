"""小程序端 API：一线工人提交病害处理结果等"""

import datetime
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from config import UPLOADS_ROOT
from database import get_conn

router = APIRouter(prefix="/api/mini-program", tags=["mini-program"])


@router.post("/defect/{defect_id}/repair")
async def submit_defect_repair(
    defect_id: int,
    file: UploadFile | None = File(None),
    remark: str = Form(""),
):
    """
    工人提交单个病害的修复结果：可上传修复后照片 + 备注。
    若该工单下所有病害均已修复，则自动将工单状态置为已完成(2)。
    """
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT work_order_id FROM detection_results WHERE id = ?", (defect_id,))
    row = cur.fetchone()
    if not row or not row["work_order_id"]:
        conn.close()
        raise HTTPException(status_code=404, detail="病害不存在或未绑定工单")

    wo_id = row["work_order_id"]

    repair_pic_path = None
    if file and file.filename:
        ext = Path(file.filename).suffix or ".jpg"
        unique_name = f"repair_{uuid.uuid4().hex}{ext}"
        repairs_dir = UPLOADS_ROOT / "repairs"
        repairs_dir.mkdir(parents=True, exist_ok=True)
        save_path = repairs_dir / unique_name
        with open(save_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        repair_pic_path = f"repairs/{unique_name}"

    now_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    cur.execute(
        """UPDATE detection_results
           SET repair_status = 1, repair_pic_path = ?, repair_remark = ?, repaired_at = ?
           WHERE id = ?""",
        (repair_pic_path, remark.strip(), now_time, defect_id),
    )

    cur.execute(
        """SELECT count(*) AS pending_count
           FROM detection_results
           WHERE work_order_id = ? AND repair_status = 0""",
        (wo_id,),
    )
    pending_count = cur.fetchone()["pending_count"]

    if pending_count == 0:
        cur.execute("UPDATE work_orders SET status = 2 WHERE id = ?", (wo_id,))
        is_order_completed = True
    else:
        cur.execute("UPDATE work_orders SET status = 1 WHERE id = ?", (wo_id,))
        is_order_completed = False

    conn.commit()
    conn.close()

    return {
        "msg": "病害处理结果提交成功",
        "is_order_completed": is_order_completed,
        "pending_left": pending_count,
    }
