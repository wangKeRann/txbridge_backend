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


def _normalize_upload_rel(path_val: str | None) -> str | None:
    if not path_val:
        return None
    p = str(path_val).strip()
    if p.startswith("/api/uploads/"):
        return p[len("/api/uploads/") :]
    if p.startswith("api/uploads/"):
        return p[len("api/uploads/") :]
    if p.startswith("/uploads/"):
        return p[len("/uploads/") :]
    if p.startswith("uploads/"):
        return p[len("uploads/") :]
    return p.lstrip("/")


def _archive_one(item: dict, project_id: int, status: int, defect: dict | None = None, defect_idx: int | None = None):
    """
    将选中的病害记录物理归档到 reviewed 文件夹中，并生成元数据
    """
    cycle_id = int(item["cycle_id"])
    base_dir = _cycle_review_dir(project_id, cycle_id)
    # 归档子目录名：high_risk 或 misjudge
    folder_type = "high_risk" if status == 1 else "misjudge"
    suffix = f"_{defect_idx}" if defect_idx is not None else ""
    target_dir = base_dir / folder_type / f"result_{item['id']}{suffix}"
    target_dir.mkdir(parents=True, exist_ok=True)

    defect = defect or {}
    # 构造元数据
    meta = {
        "id": item["id"],
        "virtual_id": f"{item['id']}_{defect_idx}" if defect_idx is not None else str(item["id"]),
        "defect_index": defect_idx,
        "cycle_id": item["cycle_id"],
        "filename": item["filename"],
        "defect_type": defect.get("disease_type") or defect.get("disease_name") or defect.get("class") or item.get("defect_type"),
        "geom_params": defect.get("geometry_params") or defect.get("geom") or defect.get("bbox") or item.get("geom_params"),
        "severity": defect.get("risk_level") or defect.get("severity") or item.get("severity"),
        "confidence": defect.get("confidence", item.get("confidence")),
        "defect_review_status": defect.get("review_status"),
        "defect_needs_review": defect.get("needs_review"),
        "defect_needs_review_reasons": defect.get("needs_review_reasons"),
        "review_action": defect.get("review_action"),
        "manual_level": defect.get("manual_level"),
        "final_level": defect.get("final_level"),
        "param_status": defect.get("param_status"),
        "disposition": defect.get("disposition"),
        "remarks": item.get("remarks"),
        "review_status": status,
        "archived_at": datetime.now().isoformat(timespec="seconds"),
        "raw_path": item.get("raw_path"),
        "result_path": item.get("result_path"),
        "single_image_path": defect.get("single_image_path"),
    }

    # 写入 meta.json
    (target_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # 物理拷贝原图
    raw_rel = item.get("raw_path")
    if raw_rel:
        raw_src = UPLOADS_ROOT / _normalize_upload_rel(raw_rel)
        if raw_src.exists():
            (target_dir / "raw").mkdir(parents=True, exist_ok=True)
            shutil.copy2(raw_src, (target_dir / "raw" / raw_src.name))

    # 物理拷贝检测结果图
    res_rel = item.get("result_path")
    if res_rel:
        res_src = UPLOADS_ROOT / _normalize_upload_rel(res_rel)
        if res_src.exists():
            (target_dir / "result").mkdir(parents=True, exist_ok=True)
            shutil.copy2(res_src, (target_dir / "result" / res_src.name))

    # 物理拷贝病害级单图（如果存在）
    single_rel = defect.get("single_image_path")
    if single_rel:
        single_src = UPLOADS_ROOT / _normalize_upload_rel(single_rel)
        if single_src.exists():
            (target_dir / "single").mkdir(parents=True, exist_ok=True)
            shutil.copy2(single_src, (target_dir / "single" / single_src.name))


def _parse_review_id(raw_id: int | str) -> tuple[int, int | None]:
    """解析 review 更新ID：支持 123 或 '123_0'。"""
    if isinstance(raw_id, int):
        return raw_id, None
    s = str(raw_id).strip()
    if "_" in s:
        left, right = s.split("_", 1)
        return int(left), int(right)
    return int(s), None


def _aggregate_record_review_status(dets: list[dict]) -> int:
    """
    图片级 review_status 聚合：
    - 存在待复检病害(need_review=1 且未复检) -> 0
    - 否则若有任一病害 review_status=1 -> 1
    - 否则若病害均已复检且都为2 -> 2
    - 其余 -> 0
    """
    if not dets:
        return 0

    has_pending = False
    has_high_risk = False
    all_reviewed = True
    all_misjudge = True
    for det in dets:
        rs = det.get("review_status")
        rs_int = int(rs) if isinstance(rs, int) or (isinstance(rs, str) and str(rs).isdigit()) else None
        needs = int(det.get("needs_review") or 0)
        if needs == 1 and rs_int not in (1, 2):
            has_pending = True
        if rs_int == 1:
            has_high_risk = True
        if rs_int not in (1, 2):
            all_reviewed = False
        if rs_int != 2:
            all_misjudge = False

    if has_pending:
        return 0
    if has_high_risk:
        return 1
    if all_reviewed and all_misjudge:
        return 2
    return 0


def _calc_review_fields(model_level: str, review_action: str | None, manual_level: str | None):
    model_level = (model_level or "").strip()
    action = (review_action or "").strip()
    manual = (manual_level or "").strip() or None

    # 1) 最终评定等级
    if action == "pass":
        final_level = model_level or "未定"
        param_status = "有效"
    elif action == "override":
        final_level = manual or "未定"
        param_status = "参考"
    elif action == "abnormal":
        final_level = "未定"
        param_status = "无效"
    else:
        # 兜底（未人工处理）
        final_level = model_level or "未定"
        param_status = "参考"

    # 2) 处置建议
    if final_level == "无":
        disposition = "派单：现场核查"
    elif final_level == "轻微":
        disposition = "观察记录"
    elif final_level == "中等":
        disposition = "派单：常规养护"
    elif final_level == "高危":
        disposition = "派单：紧急维修"
    else:
        disposition = "待定"
    return final_level, param_status, disposition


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

    review_action = (payload.review_action or "").strip()
    manual_level = (payload.manual_level or "").strip()
    allowed_actions = {"pass", "override", "abnormal"}
    allowed_levels = {"无", "轻微", "中等", "高危", "未定"}

    if review_action and review_action not in allowed_actions:
        raise HTTPException(status_code=400, detail="review_action 非法，仅支持 pass/override/abnormal")
    if review_action == "override":
        if manual_level not in allowed_levels:
            raise HTTPException(status_code=400, detail="override 模式下 manual_level 必须为 无/轻微/中等/高危/未定")
    else:
        # 非 override 模式忽略 manual_level，避免脏组合
        manual_level = ""

    conn = get_conn()
    cur = conn.cursor()

    # 1. 解析 ids（支持 record_id 或 virtual_id: recordId_defectIdx）
    target_map: dict[int, set[int] | None] = {}
    for raw_id in payload.ids:
        try:
            rid, det_idx = _parse_review_id(raw_id)
        except Exception:
            raise HTTPException(status_code=400, detail=f"非法ID格式: {raw_id}")
        if rid not in target_map:
            target_map[rid] = set() if det_idx is not None else None
        if target_map[rid] is None:
            continue
        if det_idx is None:
            target_map[rid] = None
        else:
            target_map[rid].add(det_idx)

    record_ids = list(target_map.keys())
    placeholders = ",".join(["?"] * len(record_ids))
    cur.execute(
        f"""SELECT id, cycle_id, filename, raw_path, result_path, defect_type, defect_counts, geom_params, severity,
                   confidence, max_confidence, review_status, work_order_id, remarks
                   , detection_items, needs_review, needs_review_reasons
            FROM detection_results
            WHERE id IN ({placeholders})""",
        record_ids,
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

    # 2. 病害级更新 + 图片级聚合回写
    new_remarks = (payload.remarks or "").strip()
    updated_count = 0
    archived_targets: list[tuple[dict, dict, int]] = []
    review_action = review_action or None
    manual_level = manual_level or None

    for item in rows_dict:
        rid = int(item["id"])
        target = target_map.get(rid)
        dets_raw = item.get("detection_items")
        try:
            dets = json.loads(dets_raw) if dets_raw else []
            if not isinstance(dets, list):
                dets = []
        except Exception:
            dets = []

        # 兼容旧图片级调用：若无 detection_items，按整图更新
        if not dets:
            if target is None:
                updated_count += 1
                if new_remarks != "":
                    cur.execute(
                        "UPDATE detection_results SET review_status = ?, remarks = ? WHERE id = ?",
                        (payload.status, new_remarks, rid),
                    )
                else:
                    cur.execute(
                        "UPDATE detection_results SET review_status = ? WHERE id = ?",
                        (payload.status, rid),
                    )
                archived_targets.append((item, {}, 0))
            continue

        changed = 0
        if target is None:
            # 传入图片级 ID：更新该图内全部病害
            target_indices = set(range(len(dets)))
        else:
            target_indices = {i for i in target if 0 <= i < len(dets)}

        for idx in target_indices:
            det = dict(dets[idx] or {})
            model_level = str(
                det.get("risk_level") or det.get("model_level") or det.get("severity") or "未定"
            ).strip()
            det["review_status"] = payload.status
            det["needs_review"] = 0
            if review_action is not None:
                det["review_action"] = review_action
                if review_action != "override":
                    det["manual_level"] = None
            if review_action == "override" and manual_level is not None:
                det["manual_level"] = manual_level
            final_level, param_status, disposition = _calc_review_fields(
                model_level=model_level,
                review_action=det.get("review_action"),
                manual_level=det.get("manual_level"),
            )
            det["final_level"] = final_level
            det["param_status"] = param_status
            det["disposition"] = disposition
            if new_remarks != "":
                det["review_remarks"] = new_remarks
            dets[idx] = det
            changed += 1
            archived_targets.append((item, det, idx))

        if changed == 0:
            continue

        # 更新图片级聚合 needs_review
        remain_needs = 0
        reasons_set: set[str] = set()
        for det in dets:
            rs = det.get("review_status")
            rs_int = int(rs) if isinstance(rs, int) or (isinstance(rs, str) and str(rs).isdigit()) else None
            needs = int(det.get("needs_review") or 0)
            if needs == 1 and rs_int not in (1, 2):
                remain_needs += 1
                rr = det.get("needs_review_reasons")
                if isinstance(rr, list):
                    reasons_set.update([str(x) for x in rr])

        agg_status = _aggregate_record_review_status(dets)
        needs_review_db = 1 if remain_needs > 0 else 0
        needs_review_reasons_db = json.dumps(sorted(list(reasons_set)), ensure_ascii=False)

        if new_remarks != "":
            cur.execute(
                """
                UPDATE detection_results
                SET detection_items = ?,
                    review_status = ?,
                    needs_review = ?,
                    needs_review_reasons = ?,
                    remarks = ?
                WHERE id = ?
                """,
                (
                    json.dumps(dets, ensure_ascii=False),
                    agg_status,
                    needs_review_db,
                    needs_review_reasons_db,
                    new_remarks,
                    rid,
                ),
            )
        else:
            cur.execute(
                """
                UPDATE detection_results
                SET detection_items = ?,
                    review_status = ?,
                    needs_review = ?,
                    needs_review_reasons = ?
                WHERE id = ?
                """,
                (
                    json.dumps(dets, ensure_ascii=False),
                    agg_status,
                    needs_review_db,
                    needs_review_reasons_db,
                    rid,
                ),
            )
        updated_count += changed

    conn.commit()

    # 3. 物理归档文件
    archived = 0
    for item, defect, det_idx in archived_targets:
        try:
            pid = cycle_to_project[int(item["cycle_id"])]
            _archive_one(item, project_id=pid, status=payload.status, defect=defect, defect_idx=det_idx)
            archived += 1
        except Exception as e:
            # 记录错误但不中断循环
            print(f"归档失败 (ID: {item['id']}, idx={det_idx}): {e}")
            continue

    conn.close()
    return {
        "msg": f"成功更新 {updated_count} 个病害项", 
        "updated": updated_count, 
        "archived": archived
    }