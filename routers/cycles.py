"""巡检周期 API"""
import logging
import shutil

from fastapi import APIRouter, HTTPException

from database import get_conn
from models import CycleCreate
from services import get_cycle_path, ensure_cycle_dirs

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["cycles"])


@router.post("/cycles", response_model=dict)
def create_cycle(c: CycleCreate):
    """创建巡检周期，并创建对应子文件夹 uploads/project_X/cycle_Y/"""
    project_id = c.project_id
    end_date = (c.end_date or c.start_date).strip()
    start_date = c.start_date.strip()
    if start_date > end_date:
        raise HTTPException(status_code=400, detail="结束日期不能早于开始日期")

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM projects WHERE id = ?", (project_id,))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="项目不存在")

    cur.execute(
        "INSERT INTO inspection_cycles (project_id, start_date, end_date) VALUES (?, ?, ?)",
        (project_id, start_date, end_date),
    )
    cycle_id = cur.lastrowid
    conn.commit()
    conn.close()

    try:
        ensure_cycle_dirs(project_id, cycle_id)
    except OSError as e:
        logger.exception("创建周期文件夹失败: %s", e)
        raise HTTPException(status_code=500, detail=f"创建文件夹失败: {e}")

    return {"id": cycle_id, "project_id": project_id, "start_date": start_date, "end_date": end_date, "msg": "创建成功"}


@router.delete("/cycles/{cycle_id}")
def delete_cycle(cycle_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT project_id FROM inspection_cycles WHERE id = ?", (cycle_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在")
    project_id = row[0]
    cur.execute("DELETE FROM detection_results WHERE cycle_id = ?", (cycle_id,))
    cur.execute("DELETE FROM inspection_cycles WHERE id = ?", (cycle_id,))
    conn.commit()
    conn.close()

    cycle_dir = get_cycle_path(project_id, cycle_id)
    if cycle_dir.exists():
        shutil.rmtree(cycle_dir, ignore_errors=True)
    return {"msg": "已删除"}


@router.get("/cycles", response_model=list)
def list_cycles(project_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, project_id, start_date, end_date, created_at,
           (SELECT COUNT(*) FROM detection_results d WHERE d.cycle_id = inspection_cycles.id) AS result_count
           FROM inspection_cycles WHERE project_id = ? ORDER BY start_date DESC""",
        (project_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


@router.get("/projects-and-cycles", response_model=list)
def get_projects_and_cycles():
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT id, name, address, unit, remark FROM projects ORDER BY id")
        projects = [dict(r) for r in cur.fetchall()]
        for p in projects:
            cur.execute(
                """SELECT id, start_date, end_date,
                   (SELECT COUNT(*) FROM detection_results d WHERE d.cycle_id = inspection_cycles.id) AS result_count
                   FROM inspection_cycles WHERE project_id = ? ORDER BY start_date DESC""",
                (p["id"],),
            )
            p["cycles"] = [dict(r) for r in cur.fetchall()]
        conn.close()
        return projects
    except Exception as e:
        logger.exception("get_projects_and_cycles failed: %s", e)
        raise HTTPException(status_code=500, detail=str(e))
