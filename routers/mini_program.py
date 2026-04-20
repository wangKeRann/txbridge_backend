"""小程序端 API：一线工人提交病害处理结果等"""

import datetime
import json
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from config import UPLOADS_ROOT
from database import detection_items_like_patterns_for_work_order, get_conn

router = APIRouter(prefix="/mini-program", tags=["mini-program"])


@router.post("/defect/{defect_id}/repair")
async def submit_defect_repair(
    defect_id: str,
    file: UploadFile | None = File(None),
    remark: str = Form(""),
):
    """
    工人提交单个病害的修复结果：可上传修复后照片 + 备注。
    若该工单下所有病害均已修复，则自动将工单状态置为已完成(2)。
    """
    last_exc: Exception | None = None

    for attempt in range(5):
        conn = None
        try:
            conn = get_conn()
            cur = conn.cursor()

            # defect_id 支持两种格式：
            # 1) 图片级： "123" -> detection_results.id
            # 2) 病害级： "123_0" -> detection_results.id + detection_items[0]
            s = str(defect_id).strip()
            try:
                if "_" in s:
                    left, right = s.split("_", 1)
                    record_id = int(left)
                    defect_idx = int(right)
                else:
                    record_id = int(s)
                    defect_idx = None
            except Exception:
                raise HTTPException(status_code=400, detail="defect_id 格式非法，需为 123 或 123_0")

            # 查工单归属（图片级 work_order_id 或 病害级 detection_items[].work_order_id）
            cur.execute(
                "SELECT id, work_order_id, detection_items FROM detection_results WHERE id = ?",
                (record_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="病害不存在")

            wo_id = row["work_order_id"]
            det_items_raw = row["detection_items"]
            det_items = None
            if det_items_raw:
                try:
                    det_items = json.loads(det_items_raw)
                except Exception:
                    det_items = None

            if defect_idx is not None:
                if not isinstance(det_items, list) or not (0 <= defect_idx < len(det_items)):
                    raise HTTPException(status_code=400, detail="病害索引无效或缺少病害明细数据")
                det = det_items[defect_idx] if isinstance(det_items[defect_idx], dict) else {}
                wo_id = det.get("work_order_id") or wo_id
            else:
                # 当前系统派单已切到病害级：如果传的是纯数字(record_id)且记录级未绑定工单，
                # 需要前端/小程序改为传 virtual_id（recordId_index）。
                if not wo_id and isinstance(det_items, list) and any(
                    isinstance(it, dict) and it.get("work_order_id") for it in det_items
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="该记录为病害级派单，请使用 virtual_id（如 123_0）提交修复结果",
                    )

            if not wo_id:
                raise HTTPException(status_code=404, detail="病害不存在或未绑定工单")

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

            if defect_idx is None:
                # 图片级更新（兼容旧小程序：传 detection_results.id）
                cur.execute(
                    """UPDATE detection_results
                       SET repair_status = 1, repair_pic_path = ?, repair_remark = ?, repaired_at = ?
                       WHERE id = ?""",
                    (repair_pic_path, remark.strip(), now_time, record_id),
                )
            else:
                # 病害级更新：写回 detection_items[idx] 的 repair 字段
                det = det_items[defect_idx] if isinstance(det_items[defect_idx], dict) else {}
                det["repair_status"] = 1
                det["repair_pic_path"] = repair_pic_path
                det["repair_remark"] = remark.strip()
                det["repaired_at"] = now_time
                det_items[defect_idx] = det
                cur.execute(
                    "UPDATE detection_results SET detection_items = ? WHERE id = ?",
                    (json.dumps(det_items, ensure_ascii=False), record_id),
                )

            # 统计工单未修复数量：优先病害级印章（detection_items[].work_order_id），兼容老图片级 repair_status
            like_pats = detection_items_like_patterns_for_work_order(wo_id)
            cur.execute(
                """
                SELECT id, work_order_id, repair_status, detection_items
                FROM detection_results
                WHERE work_order_id = ?
                   OR detection_items LIKE ? OR detection_items LIKE ?
                   OR detection_items LIKE ? OR detection_items LIKE ?
                """,
                (wo_id, *like_pats),
            )
            dr_rows = cur.fetchall()
            pending_count = 0
            for dr in dr_rows:
                if dr["work_order_id"] == wo_id and int(dr["repair_status"] or 0) == 0:
                    pending_count += 1
                items_raw = dr["detection_items"]
                if not items_raw:
                    continue
                try:
                    items = json.loads(items_raw)
                except Exception:
                    items = None
                if not isinstance(items, list):
                    continue
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    if it.get("work_order_id") != wo_id:
                        continue
                    if int(it.get("repair_status") or 0) == 0:
                        pending_count += 1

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

        except sqlite3.OperationalError as e:
            last_exc = e
            try:
                if conn:
                    conn.close()
            except Exception:
                pass
            if "locked" in str(e).lower() and attempt < 4:
                time.sleep(0.2 * (attempt + 1))
                continue
            raise

        finally:
            try:
                if conn:
                    conn.close()
            except Exception:
                pass

    raise HTTPException(status_code=500, detail=f"数据库繁忙，请稍后重试: {last_exc}")
