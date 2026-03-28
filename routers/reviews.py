"""
人工复检校验 API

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

router = APIRouter(prefix="/reviews", tags=["reviews"])


def _cycle_review_dir(project_id: int, cycle_id: int) -> Path:
    """生成归档目录：uploads/project_{id}/cycle_{id}/reviewed/"""
    return UPLOADS_ROOT / f"project_{project_id}" / f"cycle_{cycle_id}" / "reviewed"


def _resolve_project_id_by_cycle(cur, cycle_id: int) -> int:
    """根据周期ID反查项目ID"""
    cur.execute("SELECT project_id FROM inspection_cycles WHERE id = ?", (cycle_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="巡检周期不存在")
    return int(row[0])


def _archive_one(item: dict, project_id: int, status: int):
    """
    将选中的病害记录物理归档到 reviewed 文件夹中，并生成元数据
    """
    cycle_id = int(item["cycle_id"])
    base_dir = _cycle_review_dir(project_id, cycle_id)
    # 归档子目录名：high_risk 或 misjudge
    folder_type = "high_risk" if status == 1 else "misjudge"
    target_dir = base_dir / folder_type / f"result_{item['id']}"
    target_dir.mkdir(parents=True, exist_ok=True)

    # 构造元数据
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

    # 写入 meta.json
    (target_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # 物理拷贝原图
    raw_rel = item.get("raw_path")
    if raw_rel:
        raw_src = UPLOADS_ROOT / raw_rel
        if raw_src.exists():
            (target_dir / "raw").mkdir(parents=True, exist_ok=True)
            shutil.copy2(raw_src, (target_dir / "raw" / raw_src.name))

    # 物理拷贝检测结果图
    res_rel = item.get("result_path")
    if res_rel:
        res_src = UPLOADS_ROOT / res_rel
        if res_src.exists():
            (target_dir / "result").mkdir(parents=True, exist_ok=True)
            shutil.copy2(res_src, (target_dir / "result" / res_src.name))


@router.get("/list")
def get_review_list(cycle_id: int, status: int = 0):
    """
    获取复检列表
    status=0: 待复检（默认）
    status=1: 已确认高危
    status=2: 误判
    """
    if status not in (0, 1, 2):
        raise HTTPException(status_code=400, detail="无效的状态值")
    
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, cycle_id, filename, raw_path, result_path, defect_type, defect_counts, geom_params, severity,
                  confidence, max_confidence, review_status, work_order_id, remarks, created_at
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
        # 兼容旧数据/新数据：raw_path/result_path 可能已经是 /api/uploads/...，也可能是相对路径。
        raw_path = d.get("raw_path")
        res_path = d.get("result_path")
        if raw_path:
            d["raw_url"] = raw_path if str(raw_path).startswith("/api/uploads/") else f"/api/uploads/{raw_path}"
        else:
            d["raw_url"] = None

        if res_path:
            d["result_url"] = res_path if str(res_path).startswith("/api/uploads/") else f"/api/uploads/{res_path}"
        else:
            d["result_url"] = None
        items.append(d)
    return items


@router.put("/status")
def update_review_status(payload: ReviewUpdate):
    """
    批量提交复检结果
    1. 更新数据库状态
    2. 执行文件物理归档
    """
    if payload.status not in (1, 2):
        raise HTTPException(status_code=400, detail="无效的状态值")
    if not payload.ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")

    conn = get_conn()
    cur = conn.cursor()

    # 1. 查询这些记录用于后续归档
    placeholders = ",".join(["?"] * len(payload.ids))
    cur.execute(
        f"""SELECT id, cycle_id, filename, raw_path, result_path, defect_type, defect_counts, geom_params, severity,
                   confidence, max_confidence, review_status, work_order_id, remarks
            FROM detection_results
            WHERE id IN ({placeholders})""",
        payload.ids,
    )
    rows = cur.fetchall()
    if not rows:
        conn.close()
        raise HTTPException(status_code=404, detail="未找到任何检测记录")

    rows_dict = [dict(r) for r in rows]
    
    # 缓存 cycle_id 对应的 project_id
    cycle_to_project: dict[int, int] = {}
    for item in rows_dict:
        cid = int(item["cycle_id"])
        if cid not in cycle_to_project:
            cycle_to_project[cid] = _resolve_project_id_by_cycle(cur, cid)

    # 2. 执行数据库状态更新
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

    # 3. 物理归档文件
    archived = 0
    for item in rows_dict:
        try:
            pid = cycle_to_project[int(item["cycle_id"])]
            _archive_one(item, project_id=pid, status=payload.status)
            archived += 1
        except Exception as e:
            # 记录错误但不中断循环
            print(f"归档失败 (ID: {item['id']}): {e}")
            continue

    conn.close()
    return {
        "msg": f"成功更新 {updated_count} 条记录", 
        "updated": updated_count, 
        "archived": archived
    }