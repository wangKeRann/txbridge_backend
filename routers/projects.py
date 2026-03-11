"""项目管理 API"""
import json
import logging
import re
import shutil

from fastapi import APIRouter, HTTPException

from config import UPLOADS_ROOT
from database import get_conn
from models import ProjectCreate
from services import get_project_path

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["projects"])


@router.post("/projects", response_model=dict)
def create_project(p: ProjectCreate):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO projects (name, address, unit, remark, tags) VALUES (?, ?, ?, ?, ?)",
        (p.name, p.address, p.unit, p.remark, json.dumps(p.tags, ensure_ascii=False)),
    )
    project_id = cur.lastrowid
    conn.commit()
    conn.close()

    project_dir = get_project_path(project_id)
    project_dir.mkdir(parents=True, exist_ok=True)

    return {"id": project_id, "name": p.name, "tags": p.tags, "msg": "创建成功"}


@router.get("/projects", response_model=list)
def list_projects():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, name, address, unit, remark, created_at FROM projects ORDER BY id DESC")
    rows = cur.fetchall()
    conn.close()
    # list 接口保持轻量：如果未来前端也要显示 tags，可把 tags 列加回 SELECT 并在此处反序列化
    return [dict(r) for r in rows]


@router.get("/projects/{project_id}")
def get_project(project_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM projects WHERE id = ?", (project_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="项目不存在")
    data = dict(row)
    raw_tags = data.get("tags")
    if raw_tags is None or raw_tags == "":
        data["tags"] = []
    else:
        try:
            parsed = json.loads(raw_tags)
            data["tags"] = parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            data["tags"] = []
    return data


@router.delete("/projects/{project_id}")
def delete_project(project_id: int):
    """删除桥梁档案及其下的所有周期与检测结果，并移除对应文件夹"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM projects WHERE id = ?", (project_id,))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="项目不存在")

    cur.execute("SELECT id FROM inspection_cycles WHERE project_id = ?", (project_id,))
    cycle_rows = cur.fetchall()
    cycle_ids = [r[0] for r in cycle_rows]
    if cycle_ids:
        placeholders = ",".join("?" for _ in cycle_ids)
        cur.execute(f"DELETE FROM detection_results WHERE cycle_id IN ({placeholders})", cycle_ids)
        cur.execute("DELETE FROM inspection_cycles WHERE project_id = ?", (project_id,))

    cur.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    conn.commit()
    conn.close()

    # 删除该档案对应的物理目录 uploads/project_{id}/
    project_dir = get_project_path(project_id)
    if project_dir.exists():
        try:
            shutil.rmtree(project_dir)
            logger.info("已删除物理目录: %s", project_dir)
        except OSError as e:
            logger.warning("删除物理目录失败 %s: %s", project_dir, e)
    return {"msg": "已删除"}


@router.post("/maintenance/cleanup-orphan-uploads", response_model=dict)
def cleanup_orphan_uploads():
    """删除数据库中已不存在的项目所对应的物理目录，用于在数据库里直接删记录后释放磁盘空间"""
    if not UPLOADS_ROOT.exists():
        return {"removed": [], "msg": "uploads 目录不存在"}
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM projects")
    existing_ids = {r[0] for r in cur.fetchall()}
    conn.close()

    removed = []
    pattern = re.compile(r"^project_(\d+)$")
    for path in list(UPLOADS_ROOT.iterdir()):
        if not path.is_dir():
            continue
        m = pattern.match(path.name)
        if not m:
            continue
        project_id = int(m.group(1))
        if project_id not in existing_ids:
            try:
                shutil.rmtree(path)
                removed.append(path.name)
                logger.info("已清理孤儿目录: %s", path)
            except OSError as e:
                logger.warning("清理目录失败 %s: %s", path, e)
    return {"removed": removed, "msg": f"已清理 {len(removed)} 个孤儿目录"}
