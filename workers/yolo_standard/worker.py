import os
import shutil
import uuid
import base64
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from ultralytics import YOLO
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

app = FastAPI(title="YOLO Standard Inference Worker")
# 标准模型权重路径：使用相对当前文件的路径，例如 best_standard.pt
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "best_standard.pt")
# 中文字体：优先当前目录 simhei.ttf，否则尝试系统字体（如 Windows 微软雅黑）
FONT_PATH = os.path.join(BASE_DIR, "simhei.ttf")
if not os.path.isfile(FONT_PATH):
    _win_font = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", "msyh.ttc")
    FONT_PATH = _win_font if os.path.isfile(_win_font) else None

PORT = 8001
try:
    model = YOLO(model=MODEL_PATH)
    print("标准模型加载成功！")
except Exception as e:
    print(f"标准模型加载失败: {e}")

TEMP_DIR = "temp_runs"
os.makedirs(TEMP_DIR, exist_ok=True)

# 英文类别 -> 中文显示（标准模型类别可按需扩充）
label_map = {
    "crack": "裂缝",
    "efflorescence": "泛碱",
    "spalling": "剥落",
}

color_map = {
    "crack": (60, 40, 220),
    "efflorescence": (190, 180, 50),
    "spalling": (60, 130, 240),
}


def _draw_chinese_label(
    img_bgr: np.ndarray,
    text: str,
    box_xyxy,
    category_eng: str,
    *,
    font_path: str,
    font_size: int = 24,
    line_width: int = 2,
) -> np.ndarray:
    x1, y1, x2, y2 = [int(v) for v in box_xyxy]
    box_color = color_map.get(str(category_eng).lower(), (128, 128, 128))
    text_color = (255, 255, 255)
    cv2.rectangle(img_bgr, (x1, y1), (x2, y2), box_color, line_width)
    cv2_im = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    pil_im = Image.fromarray(cv2_im)
    draw = ImageDraw.Draw(pil_im)
    try:
        font = ImageFont.truetype(font_path, font_size, encoding="utf-8")
    except OSError:
        return img_bgr
    left, top, right, bottom = font.getbbox(text)
    text_w = right - left
    text_h = (bottom - top) + 6
    rgb_box_color = box_color[::-1]
    text_bg_y1 = max(0, y1 - text_h)
    draw.rectangle([x1, text_bg_y1, x1 + text_w, text_bg_y1 + text_h], fill=rgb_box_color)
    draw.text((x1, text_bg_y1), text, fill=text_color, font=font)
    return cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)


@app.post("/segment")
async def do_segment(
    file: UploadFile = File(...),
    confidence: float = Form(0.5),
    iou: float = Form(0.45),
):
    """接收云端主后端发来的原图，使用标准 YOLO 模型做分割，并返回结果图（中文标签）。"""
    temp_filename = f"{uuid.uuid4().hex}.jpg"
    temp_path = os.path.join(TEMP_DIR, temp_filename)
    # 1. 接收云端发来的原图
    with open(temp_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    run_name = f"run_{uuid.uuid4().hex}"
    try:
        # 2. 执行推理（不自动保存，由我们画中文后再存）
        results = model.predict(
            source=temp_path,
            conf=confidence,
            iou=iou,
            save=False,
            show=False,
            project=TEMP_DIR,
            name=run_name,
        )
        if not results:
            raise HTTPException(status_code=500, detail="模型未返回结果")
        result0 = results[0]
        # 有中文字体时先画框不画字，再叠中文；没有字体则直接画英文标签
        if FONT_PATH:
            try:
                img = result0.plot(labels=False)
            except TypeError:
                img = result0.plot()
        else:
            try:
                img = result0.plot(labels=True)
            except TypeError:
                img = result0.plot()
        # 若有检测框且存在中文字体，叠加中文标签；否则保留无标签图（或可改为 labels=True 显示英文）
        if FONT_PATH and getattr(result0, "boxes", None) is not None and len(result0.boxes) > 0:
            for b in result0.boxes:
                coords = b.xyxy[0].tolist()
                cls_id = int(b.cls[0].item())
                conf_v = float(b.conf[0].item()) if getattr(b, "conf", None) is not None else None
                eng_label = result0.names.get(cls_id, str(cls_id))
                chn_label = label_map.get(str(eng_label).lower(), eng_label)
                display_text = f"{chn_label} {conf_v:.2f}" if conf_v is not None else f"{chn_label}"
                img = _draw_chinese_label(
                    img, display_text, coords, eng_label, font_path=FONT_PATH
                )
        save_dir = os.path.join(TEMP_DIR, run_name)
        os.makedirs(save_dir, exist_ok=True)
        result_image_path = os.path.join(save_dir, temp_filename)
        ok = cv2.imwrite(result_image_path, img)
        if not ok or not os.path.exists(result_image_path):
            raise HTTPException(status_code=500, detail="结果图保存失败")
        # 收集检测结果供云端落库（病害类型 + 可选置信度）
        detections = []
        if getattr(result0, "boxes", None) is not None:
            for b in result0.boxes:
                cls_id = int(b.cls[0].item())
                eng_label = result0.names.get(cls_id, str(cls_id))
                conf_v = float(b.conf[0].item()) if getattr(b, "conf", None) is not None else None
                detections.append({"class": str(eng_label), "confidence": conf_v})
        with open(result_image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")
        return JSONResponse(
            content={"image_base64": image_b64, "detections": detections}
        )
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)