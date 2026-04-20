"""维修工单派发 API"""

import json
import random
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from database import detection_items_like_patterns_for_work_order, get_conn
from models import WorkOrderStatusUpdate

router = APIRouter(prefix="/work-orders", tags=["work-orders"])

# ================= 核心修改 1：重写接收模型 =================
# 原来的模型可能只接收整数 ID，现在我们需要接收像 "5_0" 这样的复合字符串 ID (DB_ID + 内部索引)
class WorkOrderCreateCustom(BaseModel):
    project_id: int
    cycle_id: int
    unit: str | None = None
    deadline: str | None = None
    remarks: str | None = None
    defect_ids: list[str] 
# =========================================================

_STATUS_TEXT_MAP: dict[int, str] = {
    0: "待办",
    1: "待审核",
    2: "已完成",
}


def _status_text(status: int | None) -> str:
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


def _parse_json_maybe(value):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        txt = value.strip()
        if not txt:
            return None
        try:
            return json.loads(txt)
        except Exception:
            return None
    return None


def _extract_geometry_fields(record: dict) -> tuple[str, object]:
    geom_params = _parse_json_maybe(record.get("geom_params"))
    geometry_text = ""
    if geom_params is not None:
        try:
            geometry_text = json.dumps(geom_params, ensure_ascii=False)
        except Exception:
            geometry_text = str(record.get("geom_params") or "")

    det_items = _parse_json_maybe(record.get("detection_items"))
    if isinstance(det_items, list) and det_items:
        first = det_items[0] if isinstance(det_items[0], dict) else None
        if first:
            if first.get("geometry_params") is not None:
                geom_params = first.get("geometry_params")
            if first.get("geometry_text"):
                geometry_text = str(first.get("geometry_text"))
            elif not geometry_text and first.get("geometry_params") is not None:
                try:
                    geometry_text = json.dumps(first.get("geometry_params"), ensure_ascii=False)
                except Exception:
                    geometry_text = str(first.get("geometry_params"))
    return geometry_text, geom_params


def _extract_risk_level(record: dict) -> str:
    det_items = _parse_json_maybe(record.get("detection_items"))
    if isinstance(det_items, list) and det_items:
        first = det_items[0] if isinstance(det_items[0], dict) else None
        if first and first.get("risk_level"):
            return str(first.get("risk_level"))
    return str(record.get("severity") or "")


def _expand_defects_by_detection_items(record: dict) -> list[dict]:
    det_items = _parse_json_maybe(record.get("detection_items"))
    review_status = int(record.get("review_status") or 0)
    force_high = review_status == 1
    seg_paths = _parse_json_maybe(record.get("segment_paths"))
    seg_first = None
    if isinstance(seg_paths, list) and seg_paths:
        seg_first = _to_upload_url(seg_paths[0])

    if not isinstance(det_items, list) or not det_items:
        geometry_text, geometry_params = _extract_geometry_fields(record)
        record["geometry_text"] = geometry_text
        record["geometry_params"] = geometry_params
        record["risk_level"] = "高危" if force_high else _extract_risk_level(record)
        if force_high:
            record["severity"] = record["risk_level"]
        # 老数据默认虚拟 ID 为原 ID
        record["virtual_id"] = str(record["id"])
        record["defect_work_order_id"] = record.get("work_order_id")
        if seg_first:
            record["segment_paths"] = [seg_first]
            record["result_url"] = seg_first
        return [record]

    per_type_counter: dict[str, int] = {}
    expanded: list[dict] = []
    
    for idx, it in enumerate(det_items): # 从0开始，对应 JSON 数组下标
        if not isinstance(it, dict):
            continue

        cls_name = it.get("disease_type") or it.get("chinese_class") or it.get("class") or "未知"
        per_type_counter[cls_name] = per_type_counter.get(cls_name, 0) + 1
        disease_no = it.get("disease_no") or per_type_counter[cls_name]
        disease_name = it.get("disease_name") or f"{disease_no}{cls_name}"

        conf_v = it.get("confidence")
        try:
            conf_float = float(conf_v) if conf_v is not None else 0.0
        except (TypeError, ValueError):
            conf_float = 0.0

        geom_params = it.get("geometry_params")
        if isinstance(geom_params, str):
            geom_params_parsed = _parse_json_maybe(geom_params)
            if geom_params_parsed is not None:
                geom_params = geom_params_parsed

        geom_text = it.get("geometry_text")
        if not geom_text and geom_params is not None:
            try:
                geom_text = json.dumps(geom_params, ensure_ascii=False)
            except Exception:
                geom_text = str(geom_params)

        row = dict(record)
        
        # ================= 核心修改 2：生成独立的虚拟 ID 和派单状态 =================
        row["virtual_id"] = f"{record['id']}_{idx}" 
        row["defect_work_order_id"] = it.get("work_order_id") # 拿取内部专属派单记录
        # ====================================================================
        
        row["disease_no"] = disease_no
        row["disease_name"] = disease_name
        row["disease_type"] = cls_name
        
        # ================= 核心修改 1：保留病害真实的风险等级，不搞连带责任 =================
        real_risk = str(it.get("risk_level") or record.get("severity") or "未知")
        row["risk_level"] = real_risk
        row["severity"] = real_risk
        # ===========================================================================

        row["geometry_text"] = geom_text or ""
        row["geometry_params"] = geom_params
        row["confidence"] = conf_float
        row["max_confidence"] = conf_float
        row["defect_type"] = cls_name
        row["defect_counts"] = {cls_name: 1}
        row["remarks"] = row.get("remarks") or ""
        # 病害级人工复检状态（避免按图片级状态“连带”）
        row["defect_review_status"] = it.get("review_status", 0)
        # 病害级修复状态（避免沿用图片级 repair_status / repair_pic_*）
        row["repair_status"] = int(it.get("repair_status") or 0)
        row["repair_pic_path"] = it.get("repair_pic_path")
        row["repair_remark"] = it.get("repair_remark")
        row["repaired_at"] = it.get("repaired_at")
        row["repair_pic_url"] = _to_upload_url(it.get("repair_pic_path"))
        # 病害级图片优先：single_image_path > 分割图首张 > 图片级 result_url
        single_img_url = _to_upload_url(it.get("single_image_path"))
        row["single_image_path"] = single_img_url
        if single_img_url:
            row["result_url"] = single_img_url
            row["segment_paths"] = [single_img_url]
        elif seg_first:
            row["segment_paths"] = [seg_first]
            row["result_url"] = seg_first

        expanded.append(row)

    return expanded


@router.get("/candidates")
def get_candidates(project_id: int, cycle_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (cycle_id, project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    # 去掉了 work_order_id IS NULL，因为我们现在要在 Python 里精细过滤
    cur.execute(
        """SELECT id, cycle_id, defect_type, defect_counts, severity,
                  confidence, max_confidence, raw_path, result_path, work_order_id,
                  review_status, geom_params, detection_items, segment_paths,
                  needs_review, needs_review_reasons
           FROM detection_results
           WHERE cycle_id = ? AND is_secondary_processed = 1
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
        
        expanded = _expand_defects_by_detection_items(d)
        for ext in expanded:
            # 只返回没有被派单过的单个病害
            if not ext.get("defect_work_order_id") and not d.get("work_order_id"):
                items.append(ext)
    return items


@router.get("/prefill")
def get_prefill(project_id: int, cycle_id: int):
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
    # 病害级统计：统计“可派发病害数量”（未派单）
    cur.execute(
        """
        SELECT id, review_status, work_order_id, detection_items
        FROM detection_results
        WHERE cycle_id = ? AND is_secondary_processed = 1
        """,
        (cycle_id,),
    )
    rows = cur.fetchall()
    high_risk_count = 0
    for r in rows:
        d = dict(r)
        # 图片级已派单则整条跳过
        if d.get("work_order_id"):
            continue
        items = _parse_json_maybe(d.get("detection_items")) or []
        if isinstance(items, list) and items:
            for it in items:
                if not isinstance(it, dict):
                    continue
                # 病害级已派单跳过
                if it.get("work_order_id"):
                    continue
                high_risk_count += 1
        else:
            # 兼容老数据（无 detection_items）
            rs = d.get("review_status")
            rs_int = int(rs) if isinstance(rs, int) or (isinstance(rs, str) and str(rs).isdigit()) else 0
            # 老数据保持可派发兜底（按图片级已复检语义）
            if rs_int in (1, 2):
                high_risk_count += 1
    conn.close()
    
    return {
        "project_id": project_id,
        "cycle_id": cycle_id,
        "bridge_name": p["name"],
        "bridge_address": p["address"],
        "unit": p["unit"],
        "cycle_start_date": c["start_date"],
        "cycle_end_date": c["end_date"],
        # 新语义：可派发病害数量（保留 high_risk_count 兼容旧前端）
        "dispatchable_count": high_risk_count,
        "high_risk_count": high_risk_count,
    }


@router.post("/create")
def create_work_order(payload: WorkOrderCreateCustom):
    if not payload.defect_ids:
        raise HTTPException(status_code=400, detail="必须包含至少一个高危病害")

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id FROM inspection_cycles WHERE id = ? AND project_id = ?", (payload.cycle_id, payload.project_id))
    if not cur.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="周期不存在或与项目不匹配")

    # ================= 核心修改 3：解析虚拟 ID，更新 JSON 内部 =================
    db_updates = {}
    for vid in payload.defect_ids:
        if "_" not in str(vid):
            conn.close()
            raise HTTPException(status_code=400, detail="defect_ids 必须是 virtual_id 格式 (recordId_index)")
        db_id_str, idx_str = str(vid).split("_", 1)
        db_updates.setdefault(int(db_id_str), []).append(int(idx_str))

    db_ids = list(db_updates.keys())
    if not db_ids:
        conn.close()
        raise HTTPException(status_code=400, detail="无效的病害ID")

    order_no = _make_order_no(payload.project_id)
    try:
        cur.execute(
            """INSERT INTO work_orders (order_no, project_id, cycle_id, unit, deadline, remarks)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (order_no, payload.project_id, payload.cycle_id, payload.unit, payload.deadline, payload.remarks),
        )
        order_id = cur.lastrowid

        for db_id, idx_list in db_updates.items():
            cur.execute("SELECT detection_items FROM detection_results WHERE id = ?", (db_id,))
            row = cur.fetchone()
            if not row or not row[0]:
                raise HTTPException(status_code=400, detail=f"记录 {db_id} 缺少病害级数据，无法按 virtual_id 派单")
            items_list = _parse_json_maybe(row[0]) or []
            for idx in idx_list:
                if not (0 <= idx < len(items_list)):
                    raise HTTPException(status_code=400, detail=f"virtual_id 索引越界: {db_id}_{idx}")
                det = items_list[idx] if isinstance(items_list[idx], dict) else {}
                if det.get("work_order_id"):
                    raise HTTPException(status_code=400, detail=f"病害已派单: {db_id}_{idx}")
                det["work_order_id"] = order_id  # 盖上专属印章
                items_list[idx] = det
            cur.execute("UPDATE detection_results SET detection_items = ? WHERE id = ?", (json.dumps(items_list, ensure_ascii=False), db_id))

        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise HTTPException(status_code=500, detail=f"创建工单失败: {str(e)}")
        
    conn.close()
    return {"msg": "工单派发成功", "order_id": order_id, "order_no": order_no}


@router.get("/list")
def list_work_orders(project_id: int | None = None):
    conn = get_conn()
    cur = conn.cursor()
    
    query = """SELECT w.id, w.order_no, p.name AS bridge_name, w.unit,
                      w.created_at AS dispatch_time, w.deadline, w.status
               FROM work_orders w
               LEFT JOIN projects p ON w.project_id = p.id"""
    
    if project_id is None:
        cur.execute(query + " ORDER BY w.id DESC")
    else:
        cur.execute(query + " WHERE w.project_id = ? ORDER BY w.id DESC", (project_id,))
        
    rows = cur.fetchall()
    
    # 动态计算每个工单真实的病害数量
    cur.execute("SELECT work_order_id, detection_items FROM detection_results WHERE work_order_id IS NOT NULL OR detection_items LIKE '%\"work_order_id\":%'")
    dr_rows = cur.fetchall()
    
    wo_counts = {}
    for w_id, items_json in dr_rows:
        if w_id:
            wo_counts[w_id] = wo_counts.get(w_id, 0) + 1
        if items_json:
            items = _parse_json_maybe(items_json) or []
            for it in items:
                wo = it.get("work_order_id")
                if wo:
                    wo_counts[wo] = wo_counts.get(wo, 0) + 1
                    
    conn.close()

    result: list[dict] = []
    for r in rows:
        d = dict(r)
        d["status_text"] = _status_text(d.get("status"))
        d["defect_count"] = wo_counts.get(d["id"], 0)
        result.append(d)
    return result


@router.get("/{order_id}")
def get_work_order_detail(order_id: int):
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

    # ================= 核心修改 4：精确找出属于这个工单的病害 =================
    like_pats = detection_items_like_patterns_for_work_order(order_id)

    cur.execute(
        """SELECT id, defect_type, defect_counts, severity, confidence, max_confidence,
                  geom_params, raw_path, result_path, detection_items, segment_paths,
                  review_status, work_order_id, remarks,
                  repair_status, repair_pic_path, repair_remark, repaired_at
           FROM detection_results
           WHERE work_order_id = ?
              OR detection_items LIKE ? OR detection_items LIKE ?
              OR detection_items LIKE ? OR detection_items LIKE ?
           ORDER BY id DESC""",
        (order_id, *like_pats),
    )
    rows = cur.fetchall()
    conn.close()

    defects: list[dict] = []
    for r in rows:
        d = dict(r)
        d["raw_url"] = _to_upload_url(d.get("raw_path"))
        d["result_url"] = _to_upload_url(d.get("result_path"))
        d["repair_pic_url"] = _to_upload_url(d.get("repair_pic_path"))
        
        expanded = _expand_defects_by_detection_items(d)
        for ext in expanded:
            # 只塞入专属印章对应的工单
            if ext.get("defect_work_order_id") == order_id:
                defects.append(ext)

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