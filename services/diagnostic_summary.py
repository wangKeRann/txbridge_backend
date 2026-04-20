"""桥梁影像与 AI 诊断报告：周期级汇总（8001 / 8002 / merged）"""
from __future__ import annotations

import json
import os
from datetime import datetime
from enum import Enum
from typing import Any

from services.defect_severity import severity_from_detection

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore


class DiagnosticMode(str, Enum):
    fast = "fast"
    precise = "precise"
    merged = "merged"


CN_TO_KEY = {
    "裂缝": "crack",
    "泛碱": "efflorescence",
    "剥落": "spalling",
}

ENG_KEYS = frozenset({"crack", "efflorescence", "spalling"})


def _parse_json_maybe(raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    return None


def _empty_type_counts() -> dict[str, int]:
    return {"crack": 0, "efflorescence": 0, "spalling": 0}


def _inc_type_counts(target: dict[str, int], key: str, n: int = 1) -> None:
    if key in target:
        target[key] += n


def _defect_key_from_item(it: dict) -> str | None:
    raw = (
        it.get("disease_type")
        or it.get("chinese_class")
        or it.get("class")
        or it.get("disease_name")
        or ""
    )
    s = str(raw).strip()
    if not s:
        return None
    if s in CN_TO_KEY:
        return CN_TO_KEY[s]
    low = s.lower()
    if low in ENG_KEYS:
        return low
    return None


def _risk_bucket_from_text(s: str) -> str | None:
    t = str(s).strip()
    if not t:
        return None
    if t in ("高危", "high", "HIGH"):
        return "high"
    if t in ("中等", "medium", "MEDIUM", "中"):
        return "medium"
    if t in ("轻微", "低", "low", "LOW"):
        return "low"
    tl = t.lower()
    if tl == "high":
        return "high"
    if tl == "medium":
        return "medium"
    if tl == "low":
        return "low"
    return None


def _risk_bucket_from_item(it: dict) -> str | None:
    return _risk_bucket_from_text(
        str(
            it.get("risk_level")
            or it.get("severity")
            or it.get("risk")
            or it.get("riskLevel")
            or ""
        )
    )


def _merge_counts_from_defect_counts_dict(d: dict) -> dict[str, int]:
    out = _empty_type_counts()
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        try:
            n = int(v or 0)
        except (TypeError, ValueError):
            continue
        if n <= 0:
            continue
        ks = str(k).strip()
        if ks in CN_TO_KEY:
            _inc_type_counts(out, CN_TO_KEY[ks], n)
        elif ks.lower() in ENG_KEYS:
            _inc_type_counts(out, ks.lower(), n)
    return out


def _detection_items_list(raw: Any) -> list[dict]:
    parsed = _parse_json_maybe(raw)
    if not isinstance(parsed, list):
        return []
    return [x for x in parsed if isinstance(x, dict)]


def _fast_image_risk_bucket(row: dict) -> str:
    td = int(row.get("fast_total_defects") or row.get("total_defects") or 0)
    conf = float(row.get("fast_max_confidence") or row.get("max_confidence") or 0.0)
    sev = severity_from_detection(td, conf)
    m = _risk_bucket_from_text(sev)
    return m or "low"


def aggregate_defect_types_and_risk(
    rows: list[dict],
    mode: DiagnosticMode,
) -> tuple[dict[str, int], dict[str, int]]:
    """
    返回 (defect_type_counts, risk_distribution)。
    fast：类型来自 fast_defect_counts（辅以 defect_counts）；风险按图像级 8001 规则把该图病害数全部计入同一档。
    precise：仅统计 detection_items 内实例。
    merged：有病害明细的图只统计 items；无明细的图用 fast_defect_counts + 图像级风险档。
    """
    types = _empty_type_counts()
    risk = {"high": 0, "medium": 0, "low": 0}

    if mode is DiagnosticMode.fast:
        for row in rows:
            fc = _parse_json_maybe(row.get("fast_defect_counts"))
            if isinstance(fc, dict) and fc:
                tpart = _merge_counts_from_defect_counts_dict(fc)
                for k in types:
                    types[k] += tpart[k]
            else:
                dc = _parse_json_maybe(row.get("defect_counts"))
                if isinstance(dc, dict) and dc:
                    tpart = _merge_counts_from_defect_counts_dict(dc)
                    for k in types:
                        types[k] += tpart[k]
            td = int(row.get("fast_total_defects") or row.get("total_defects") or 0)
            if td <= 0:
                continue
            b = _fast_image_risk_bucket(row)
            risk[b] = risk.get(b, 0) + td
        return types, risk

    if mode is DiagnosticMode.precise:
        for row in rows:
            items = _detection_items_list(row.get("detection_items"))
            for it in items:
                dk = _defect_key_from_item(it)
                if dk:
                    _inc_type_counts(types, dk, 1)
                rb = _risk_bucket_from_item(it)
                if rb:
                    risk[rb] = risk.get(rb, 0) + 1
                else:
                    risk["low"] += 1
        return types, risk

    # merged
    for row in rows:
        items = _detection_items_list(row.get("detection_items"))
        if items:
            for it in items:
                dk = _defect_key_from_item(it)
                if dk:
                    _inc_type_counts(types, dk, 1)
                rb = _risk_bucket_from_item(it)
                if rb:
                    risk[rb] = risk.get(rb, 0) + 1
                else:
                    risk["low"] += 1
        else:
            fc = _parse_json_maybe(row.get("fast_defect_counts"))
            if isinstance(fc, dict) and fc:
                tpart = _merge_counts_from_defect_counts_dict(fc)
                for k in types:
                    types[k] += tpart[k]
            else:
                dc = _parse_json_maybe(row.get("defect_counts"))
                if isinstance(dc, dict) and dc:
                    tpart = _merge_counts_from_defect_counts_dict(dc)
                    for k in types:
                        types[k] += tpart[k]
            td = int(row.get("fast_total_defects") or row.get("total_defects") or 0)
            if td <= 0:
                continue
            b = _fast_image_risk_bucket(row)
            risk[b] = risk.get(b, 0) + td

    return types, risk


def build_diagnostic_payload(
    *,
    project: dict,
    cycle: dict,
    rows: list[dict],
    mode: DiagnosticMode,
) -> dict[str, Any]:
    image_count = len(rows)
    fast_hit = sum(1 for r in rows if int(r.get("fast_has_high_conf") or 0) == 1)
    fast_rate = round(100.0 * fast_hit / image_count, 1) if image_count else 0.0

    precise_sum = sum(int(r.get("precise_high_risk_count") or 0) for r in rows)

    needs_filenames: set[str] = set()
    for r in rows:
        if int(r.get("needs_review") or 0) == 1:
            fn = r.get("filename")
            if fn:
                needs_filenames.add(str(fn))
    needs_review_image_count = len(needs_filenames)

    if mode is DiagnosticMode.fast:
        metrics = {
            "image_count": image_count,
            "fast_anomaly_rate_percent_8001": fast_rate,
            "precise_high_risk_instances_8002": 0,
            "needs_review_image_count": needs_review_image_count,
        }
    elif mode is DiagnosticMode.precise:
        metrics = {
            "image_count": image_count,
            "fast_anomaly_rate_percent_8001": 0.0,
            "precise_high_risk_instances_8002": precise_sum,
            "needs_review_image_count": needs_review_image_count,
        }
    else:
        metrics = {
            "image_count": image_count,
            "fast_anomaly_rate_percent_8001": fast_rate,
            "precise_high_risk_instances_8002": precise_sum,
            "needs_review_image_count": needs_review_image_count,
        }

    defect_type_counts, risk_distribution = aggregate_defect_types_and_risk(rows, mode)

    cycle_id = int(cycle["id"])
    year = datetime.now().year
    report_no = f"BR-{year}-{cycle_id:03d}"

    if ZoneInfo:
        tz = ZoneInfo("Asia/Shanghai")
        generated_at = datetime.now(tz).isoformat(timespec="seconds")
    else:  # pragma: no cover
        generated_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"

    total_defects = sum(defect_type_counts.values())
    narrative = _build_narrative(image_count, total_defects, defect_type_counts)

    payload: dict[str, Any] = {
        "project": {
            "id": project["id"],
            "name": project.get("name"),
            "address": project.get("address"),
            "unit": project.get("unit"),
        },
        "cycle": {
            "id": cycle["id"],
            "project_id": cycle["project_id"],
            "start_date": cycle.get("start_date"),
            "end_date": cycle.get("end_date"),
        },
        "meta": {
            "report_no": report_no,
            "generated_at": generated_at,
            "mode": mode.value,
        },
        "metrics": metrics,
        "defect_type_counts": defect_type_counts,
        "risk_distribution": risk_distribution,
        "narrative": narrative,
    }

    if os.getenv("INCLUDE_DIAGNOSTIC_DEFINITIONS", "1") not in ("0", "false", "False"):
        payload["definitions"] = _static_definitions()

    return payload


def _build_narrative(
    image_count: int,
    total_defects: int,
    defect_type_counts: dict[str, int],
) -> dict[str, str]:
    summary = f"本次巡检共采集有效影像 {image_count} 张。经模型分析，发现各类病害共计 {total_defects} 处。"
    crack = defect_type_counts.get("crack", 0)
    eff = defect_type_counts.get("efflorescence", 0)
    sp = defect_type_counts.get("spalling", 0)
    parts: list[str] = []
    order = [("裂缝", crack), ("剥落", sp), ("泛碱", eff)]
    order.sort(key=lambda x: -x[1])
    names = [f"{n}（{c} 处）" for n, c in order if c > 0]
    if names:
        if len(names) == 1:
            distribution = f"病害类型以{names[0]}为主。"
        elif len(names) == 2:
            distribution = f"主要以{names[0]}与{names[1]}为主。"
        else:
            distribution = f"主要以{names[0]}与{names[1]}为主，{names[2]}次之。"
    else:
        distribution = "暂无可分类统计的病害数据。"
    safety = "桥梁主体结构整体处于可监测状态，局部需持续关注。"
    return {"summary": summary, "distribution": distribution, "safety": safety}


def _static_definitions() -> dict[str, str]:
    return {
        "fast_anomaly_rate_percent_8001": "分子：fast_has_high_conf=1 的图像数；分母：image_count",
        "precise_high_risk_instances_8002": "周期内 precise_high_risk_count 求和",
        "needs_review_image_count": "needs_review=1 的图像行数（按 filename 去重后计数）",
        "risk_distribution": "来自 detection_items 中 risk_level/severity 聚合；merged 下无明细时按 8001 图像级分档；缺省归入 low",
    }
