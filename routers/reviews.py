"""人工复检校验 API

review_status:
0 待复检（默认）
1 确认为高危病害
2 模型误判
"""

import json
import shutil
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException

from config import UPLOADS_ROOT
from database import get_conn
from models import ReviewUpdate

router = APIRouter(prefix="/api/reviews", tags=["reviews"])


def _cycle_review_dir(project_id: int, cycle_id: int) -> Path:
    # uploads/project_{id}/cycle_{id}/reviewed/{high_risk|misjudge}/
    return UPLOADS_ROOT / f"project_{project_id}" / f"cycle_{cycle_id}" / "reviewed"


def _resolve_project_id_by_cycle(cur, cycle_id: int) -> int:
    cur.execute("SELECT project_id FROM inspection_cycles WHERE id = ?", (cycle_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="巡检周期不存在")
    return int(row[0])


def _archive_one(item: dict, project_id: int, status: int):
    # item: detection_results row dict
    cycle_id = int(item["cycle_id"])
    base_dir = _cycle_review_dir(project_id, cycle_id)
    target_dir = base_dir / ("high_risk" if status == 1 else "misjudge") / f"result_{item['id']}"
    target_dir.mkdir(parents=True, exist_ok=True)

    meta = {
        "id": item["id"],
        "cycle_id": item["cycle_id"],
        "filename": item["filename"],
        "defect_type": item.get("defect_type"),
        "geom_params": item.get("geom_params"),
        "severity": item.get("severity"),
        "confidence": item.get("confidence"),
        "remarks": item.get("remarks"),
        "review_status": status,
        "archived_at": datetime.now().isoformat(timespec="seconds"),
        "raw_path": item.get("raw_path"),
        "result_path": item.get("result_path"),
    }

    (target_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    raw_rel = item.get("raw_path")
    if raw_rel:
        raw_src = UPLOADS_ROOT / raw_rel
        if raw_src.exists():
            (target_dir / "raw").mkdir(parents=True, exist_ok=True)
            shutil.copy2(raw_src, (target_dir / "raw" / raw_src.name))

    res_rel = item.get("result_path")
    if res_rel:
        res_src = UPLOADS_ROOT / res_rel
        if res_src.exists():
            (target_dir / "result").mkdir(parents=True, exist_ok=True)
            shutil.copy2(res_src, (target_dir / "result" / res_src.name))


@router.get("/list")
def get_review_list(cycle_id: int, status: int = 0):
    """获取复检列表（左侧通常展示 status=0 的待处理图片）"""
    if status not in (0, 1, 2):
        raise HTTPException(status_code=400, detail="无效的状态值")
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, cycle_id, filename, raw_path, result_path, defect_type, geom_params, severity,
                  confidence, review_status, work_order_id, remarks, created_at
           FROM detection_results
           WHERE cycle_id = ? AND review_status = ?
           ORDER BY id DESC""",
        (cycle_id, status),
    )
    rows = cur.fetchall()
    conn.close()
    items = []
    for r in rows:
        d = dict(r)
        d["raw_url"] = f"/uploads/{d['raw_path']}" if d.get("raw_path") else None
        d["result_url"] = f"/uploads/{d['result_path']}" if d.get("result_path") else None
        items.append(d)
    return items


@router.put("/status")
def update_review_status(payload: ReviewUpdate):
    """批量提交复检结果，并归档原图/检测图+元数据到 reviewed 目录"""
    if payload.status not in (1, 2):
        raise HTTPException(status_code=400, detail="无效的状态值")
    if not payload.ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")

    conn = get_conn()
    cur = conn.cursor()

    # 拉取这些记录（用于归档 + 校验）
    placeholders = ",".join(["?"] * len(payload.ids))
    cur.execute(
        f"""SELECT id, cycle_id, filename, raw_path, result_path, defect_type, geom_params, severity,
                   confidence, review_status, work_order_id, remarks
            FROM detection_results
            WHERE id IN ({placeholders})""",
        payload.ids,
    )
    rows = cur.fetchall()
    if not rows:
        conn.close()
        raise HTTPException(status_code=404, detail="未找到任何检测记录")

    # 同一批次允许跨 cycle，但归档要按各自 cycle 的 project_id 来
    rows_dict = [dict(r) for r in rows]
    cycle_to_project: dict[int, int] = {}
    for item in rows_dict:
        cycle_id = int(item["cycle_id"])
        if cycle_id not in cycle_to_project:
            cycle_to_project[cycle_id] = _resolve_project_id_by_cycle(cur, cycle_id)

    # 执行更新（可选写入备注）
    new_remarks = (payload.remarks or "").strip()
    if new_remarks != "":
        cur.execute(
            f"""UPDATE detection_results
                SET review_status = ?, remarks = ?
                WHERE id IN ({placeholders})""",
            [payload.status, new_remarks] + payload.ids,
        )
    else:
        cur.execute(
            f"""UPDATE detection_results
                SET review_status = ?
                WHERE id IN ({placeholders})""",
            [payload.status] + payload.ids,
        )
    updated_count = cur.rowcount
    conn.commit()

    # 归档文件（失败不回滚数据库，避免卡死操作；同时保证目录存在）
    archived = 0
    for item in rows_dict:
        try:
            project_id = cycle_to_project[int(item["cycle_id"])]
            _archive_one(item, project_id=project_id, status=payload.status)
            archived += 1
        except Exception:
            # 归档失败时，保持接口仍然成功返回，前端可通过 meta.json 缺失判断后续补偿
            continue

    conn.close()
    return {"msg": f"成功更新 {updated_count} 条记录", "updated": updated_count, "archived": archived}

