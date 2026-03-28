"""维修工单派发 API"""

import random
from datetime import datetime

from fastapi import APIRouter, HTTPException

from database import get_conn
from models import WorkOrderCreate, WorkOrderStatusUpdate

router = APIRouter(prefix="/work-orders", tags=["work-orders"])


_STATUS_TEXT_MAP: dict[int, str] = {
    0: "待办",
    1: "待审核",
    2: "已完成",
}


def _status_text(status: int | None) -> str:
    """将状态码转为中文文案，统一后端维护。"""
    try:
        n = int(status) if status is not None else 0
    except (TypeError, ValueError):
        return "未知"
    return _STATUS_TEXT_MAP.get(n, "未知")


def _make_order_no(project_id: int) -> str:
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    rnd = random.randint(1000, 9999)
    return f"WO-{ts}-{project_id}-{rnd}"


def _to_upload_url(path_value: str | None) -> str | None:
    """将库中路径规范为可访问 URL，避免 /api/uploads 前缀重复拼接。"""
    if not path_value:
        return None
    p = str(path_value).strip()
    if not p:
        return None
    if p.startswith("http://") or p.startswith("https://"):
        return p
    if p.startswith("/api/uploads/"):
        return p
    return f"/api/uploads/{p.lstrip('/')}"


@router.get("/candidates")
def get_candidates(project_id: int, cycle_id: int):
    """可派发候选：高危(review_status=1) 且未派单(work_order_id IS NULL)"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (cycle_id, project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    cur.execute(
        """SELECT id, cycle_id, defect_type, defect_counts, severity,
                  confidence, max_confidence, raw_path, result_path, work_order_id
           FROM detection_results
           WHERE cycle_id = ? AND review_status = 1 AND work_order_id IS NULL
           ORDER BY id DESC""",
        (cycle_id,),
    )
    rows = cur.fetchall()
    conn.close()
    items = []
    for r in rows:
        d = dict(r)
        d["raw_url"] = _to_upload_url(d.get("raw_path"))
        d["result_url"] = _to_upload_url(d.get("result_path"))
        items.append(d)
    return items


@router.get("/prefill")
def get_prefill(project_id: int, cycle_id: int):
    """用于第四模块“自动生成工单”表单的自动填充信息"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, name, address, unit FROM projects WHERE id = ?", (project_id,))
    p = cur.fetchone()
    if not p:
        conn.close()
        raise HTTPException(status_code=404, detail="项目不存在")
    cur.execute("SELECT id, start_date, end_date FROM inspection_cycles WHERE id = ? AND project_id = ?", (cycle_id, project_id))
    c = cur.fetchone()
    if not c:
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    cur.execute(
        "SELECT COUNT(*) FROM detection_results WHERE cycle_id = ? AND review_status = 1 AND work_order_id IS NULL",
        (cycle_id,),
    )
    high_risk_count = int(cur.fetchone()[0])
    conn.close()
    return {
        "project_id": project_id,
        "cycle_id": cycle_id,
        "bridge_name": p["name"],
        "bridge_address": p["address"],
        "unit": p["unit"],
        "cycle_start_date": c["start_date"],
        "cycle_end_date": c["end_date"],
        "high_risk_count": high_risk_count,
    }


@router.post("/create")
def create_work_order(payload: WorkOrderCreate):
    if not payload.defect_ids:
        raise HTTPException(status_code=400, detail="必须包含至少一个高危病害")

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (payload.cycle_id, payload.project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    # 校验 defect_ids 都属于该周期，且是高危，且未派单
    placeholders = ",".join(["?"] * len(payload.defect_ids))
    cur.execute(
        f"""SELECT id FROM detection_results
            WHERE id IN ({placeholders})
              AND cycle_id = ?
              AND review_status = 1
              AND work_order_id IS NULL""",
        payload.defect_ids + [payload.cycle_id],
    )
    ok_ids = {int(r[0]) for r in cur.fetchall()}
    if len(ok_ids) != len(set(payload.defect_ids)):
        conn.close()
        raise HTTPException(status_code=400, detail="包含无效/非高危/已派单的病害记录")

    order_no = _make_order_no(payload.project_id)
    try:
        cur.execute(
            """INSERT INTO work_orders (order_no, project_id, cycle_id, unit, deadline, remarks)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                order_no,
                payload.project_id,
                payload.cycle_id,
                payload.unit,
                payload.deadline,
                payload.remarks,
            ),
        )
        order_id = cur.lastrowid

        cur.execute(
            f"""UPDATE detection_results
                SET work_order_id = ?
                WHERE id IN ({placeholders})""",
            [order_id] + payload.defect_ids,
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise HTTPException(status_code=500, detail=f"创建工单失败: {str(e)}")
    conn.close()
    return {"msg": "工单派发成功", "order_id": order_id, "order_no": order_no}


@router.get("/list")
def list_work_orders(project_id: int | None = None):
    """历史工单列表（可按 project_id 过滤）"""
    conn = get_conn()
    cur = conn.cursor()
    if project_id is None:
        cur.execute(
            """SELECT
                   w.id, w.order_no, p.name AS bridge_name, w.unit,
                   w.created_at AS dispatch_time, w.deadline, w.status,
                   (SELECT COUNT(id) FROM detection_results d WHERE d.work_order_id = w.id) AS defect_count
               FROM work_orders w
               LEFT JOIN projects p ON w.project_id = p.id
               ORDER BY w.id DESC"""
        )
    else:
        cur.execute(
            """SELECT
                   w.id, w.order_no, p.name AS bridge_name, w.unit,
                   w.created_at AS dispatch_time, w.deadline, w.status,
                   (SELECT COUNT(id) FROM detection_results d WHERE d.work_order_id = w.id) AS defect_count
               FROM work_orders w
               LEFT JOIN projects p ON w.project_id = p.id
               WHERE w.project_id = ?
               ORDER BY w.id DESC""",
            (project_id,),
        )
    rows = cur.fetchall()
    conn.close()

    result: list[dict] = []
    for r in rows:
        d = dict(r)
        d["status_text"] = _status_text(d.get("status"))
        result.append(d)
    return result


@router.get("/{order_id}")
def get_work_order_detail(order_id: int):
    """工单详情 + 病害明细（按按钮展开查看）"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT w.id, w.order_no, w.project_id, w.cycle_id, w.unit, w.deadline, w.status, w.remarks,
                  w.created_at AS dispatch_time,
                  p.name AS bridge_name, p.address AS bridge_address
           FROM work_orders w
           LEFT JOIN projects p ON w.project_id = p.id
           WHERE w.id = ?""",
        (order_id,),
    )
    w = cur.fetchone()
    if not w:
        conn.close()
        raise HTTPException(status_code=404, detail="工单不存在")

    cur.execute(
        """SELECT id, defect_type, defect_counts, severity, confidence, max_confidence,
                  geom_params, raw_path, result_path,
                  review_status, work_order_id, remarks,
                  repair_status, repair_pic_path, repair_remark, repaired_at
           FROM detection_results
           WHERE work_order_id = ?
           ORDER BY id DESC""",
        (order_id,),
    )
    rows = cur.fetchall()
    conn.close()

    defects = []
    for r in rows:
        d = dict(r)
        d["raw_url"] = _to_upload_url(d.get("raw_path"))
        d["result_url"] = _to_upload_url(d.get("result_path"))
        d["repair_pic_url"] = _to_upload_url(d.get("repair_pic_path"))
        defects.append(d)

    data = dict(w)
    data["defects"] = defects
    data["defect_count"] = len(defects)
    data["status_text"] = _status_text(data.get("status"))
    return data


@router.put("/{order_id}/status")
def update_work_order_status(order_id: int, payload: WorkOrderStatusUpdate):
    if payload.status not in (0, 1, 2):
        raise HTTPException(status_code=400, detail="无效的状态值")
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE work_orders SET status = ? WHERE id = ?", (payload.status, order_id))
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="工单不存在")
    conn.commit()
    conn.close()
    return {"msg": "已更新", "order_id": order_id, "status": payload.status}