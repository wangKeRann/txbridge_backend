"""病害等级评定（极简版：按长度/宽度/面积划分）
规则来源：二、病害等级评定 - 裂缝(长+宽)、剥落/泛碱(面积)
"""
import random
from typing import Tuple

# 模型英文类别 -> 中文病害类型
DEFECT_TYPE_CN = {
    "crack": "裂缝",
    "spalling": "剥落",
    "efflorescence": "泛碱",
}


def _random_crack_params() -> Tuple[float, float]:
    """裂缝：长度(m), 宽度(mm)，随机在合理区间"""
    length = round(random.uniform(0.1, 1.5), 2)
    width = round(random.uniform(0.05, 0.25), 2)
    return length, width


def _random_area_params() -> Tuple[float,]:
    """剥落/泛碱：面积(㎡)"""
    return (round(random.uniform(0.01, 0.25), 3),)


def severity_crack(length_m: float, width_mm: float) -> str:
    """裂缝：按长度+宽度
    高危: 长度≥1m 或 宽度≥0.2mm
    中等: 0.3m~1m 或 0.1mm~0.2mm
    轻微: 长度<0.3m 且 宽度<0.1mm
    """
    if length_m >= 1.0 or width_mm >= 0.2:
        return "高危"
    if (0.3 <= length_m < 1.0) or (0.1 <= width_mm < 0.2):
        return "中等"
    return "轻微"


def severity_spalling(area_m2: float) -> str:
    """剥落/掉块：按面积
    高危: ≥0.1㎡; 中等: 0.02~0.1㎡; 轻微: <0.02㎡
    """
    if area_m2 >= 0.1:
        return "高危"
    if area_m2 >= 0.02:
        return "中等"
    return "轻微"


def severity_efflorescence(area_m2: float) -> str:
    """泛碱/渗水：按面积
    高危: ≥0.2㎡; 中等: 0.05~0.2㎡; 轻微: <0.05㎡
    """
    if area_m2 >= 0.2:
        return "高危"
    if area_m2 >= 0.05:
        return "中等"
    return "轻微"


def defect_type_eng_to_cn(eng: str) -> str:
    """英文类别转中文，未知则原样返回"""
    return DEFECT_TYPE_CN.get(str(eng).strip().lower(), eng)


def random_geom_and_severity(defect_type_cn: str) -> Tuple[str, str]:
    """
    根据病害类型随机生成几何参数字符串，并计算严重程度。
    返回 (geom_params, severity)。
    """
    if defect_type_cn == "裂缝":
        length_m, width_mm = _random_crack_params()
        sev = severity_crack(length_m, width_mm)
        geom = f"长:{length_m}m, 宽:{width_mm}mm"
        return geom, sev
    if defect_type_cn == "剥落":
        area_m2, = _random_area_params()
        # 剥落面积上限 0.15 更合理
        area_m2 = min(area_m2, 0.15)
        sev = severity_spalling(area_m2)
        geom = f"面积:{area_m2}㎡"
        return geom, sev
    if defect_type_cn == "泛碱":
        area_m2, = _random_area_params()
        sev = severity_efflorescence(area_m2)
        geom = f"面积:{area_m2}㎡"
        return geom, sev
    # 未知类型给一个默认
    geom = "长:0.5m, 宽:0.1mm"
    return geom, "中等"


def is_high_risk_detection(total_defects: int, max_confidence: float, threshold: float = 0.9) -> bool:
    """
    检测结果是否为高危：
    规则：存在至少 1 个病害，且该图最高置信度 >= threshold（默认 0.9）。
    """
    try:
        defects = int(total_defects or 0)
    except (TypeError, ValueError):
        defects = 0

    try:
        conf = float(max_confidence or 0.0)
    except (TypeError, ValueError):
        conf = 0.0

    return defects >= 1 and conf >= threshold


def severity_from_detection(
    total_defects: int,
    max_confidence: float,
    *,
    high_threshold: float = 0.9,
    mid_threshold: float = 0.6,
) -> str:
    """
    将模型检测统计映射为前端展示用的危险等级：
    - 高危：存在至少 1 个病害，且 max_confidence >= 0.9
    - 中等：存在至少 1 个病害，且 max_confidence >= 0.6（但 < 0.9）
    - 轻微：其他情况
    """
    try:
        defects = int(total_defects or 0)
    except (TypeError, ValueError):
        defects = 0
    try:
        conf = float(max_confidence or 0.0)
    except (TypeError, ValueError):
        conf = 0.0

    if defects >= 1 and conf >= high_threshold:
        return "高危"
    if defects >= 1 and conf >= mid_threshold:
        return "中等"
    return "轻微"
