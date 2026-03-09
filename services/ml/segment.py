"""
YOLO 分割模型推理服务（供 FastAPI 路由调用）

约定：
- 权重文件放在项目根目录（与 config.py 同级），优先 split.pt，其次 best.pt
- 本模块只做“单图 -> 推理 -> 返回输出图路径”的工作
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from config import BASE_DIR, SEGMENT_MODEL_CANDIDATES

_segment_model = None
_segment_model_path: Optional[Path] = None


def _pick_segment_model_path() -> Path:
    for p in SEGMENT_MODEL_CANDIDATES:
        if p.exists():
            return p
    # 都不存在时返回优先候选，真正推理时会再报错
    return SEGMENT_MODEL_CANDIDATES[0]


def get_segment_model():
    """懒加载 YOLO 分割模型，避免每次请求都重复加载权重。"""
    global _segment_model, _segment_model_path
    if _segment_model is None:
        model_path = _pick_segment_model_path()
        if not model_path.exists():
            raise FileNotFoundError(f"模型文件不存在，请放置权重到项目根目录: {model_path.name}")

        # 延迟导入，避免未安装 ultralytics 时直接导致应用无法启动
        from ultralytics import YOLO  # type: ignore

        _segment_model = YOLO(model=str(model_path))
        _segment_model_path = model_path
    return _segment_model


def run_segment_on_image(
    src: Path,
    dst: Path,
    confidence: float = 0.5,
    iou: float = 0.45,
) -> Path:
    """
    对单张图片进行分割推理，并将结果图直接写入 dst（避免 runs/ 目录额外占用空间）。

    :param src: 输入图片路径（通常已保存到 uploads/.../raw 下）
    :param dst: 结果输出图片路径（通常为 uploads/.../results/result_xxx.png）
    :param confidence: 置信度阈值
    :param iou: IOU 阈值
    """
    model = get_segment_model()
    dst.parent.mkdir(parents=True, exist_ok=True)

    results = model.predict(
        source=str(src),
        save=False,
        show=False,
        save_txt=False,
        conf=confidence,
        iou=iou,
    )
    if not results:
        raise RuntimeError("模型未返回推理结果")

    # ultralytics Results.save 支持指定 filename，直接落到 uploads/results 下
    results[0].save(filename=str(dst))
    if not dst.exists():
        raise FileNotFoundError(f"模型已执行，但未生成结果图: {dst}")
    return dst


def preload_models() -> None:
    """可在 FastAPI startup 时调用，提前加载模型，减少首请求延迟。"""
    get_segment_model()

