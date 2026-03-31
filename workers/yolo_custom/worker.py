import os
import shutil
import uuid
import base64
from fastapi import FastAPI, APIRouter, UploadFile, File, Form, HTTPException
from fastapi.responses import JSONResponse
from ultralytics import YOLO
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

app = FastAPI(title="YOLO Standard Inference Worker (8001)")

router = APIRouter(prefix="/api", tags=["inference"])

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "best.pt")
FONT_PATH = os.path.join(BASE_DIR, "simhei.ttf")

PORT = 8003

model = None
try:
    model = YOLO(model=MODEL_PATH)
    print(f"8001 检测模型加载成功！路径: {MODEL_PATH}")
except Exception as e:
    print(f"8001 模型加载失败: {e}")

TEMP_DIR = "temp_runs"
os.makedirs(TEMP_DIR, exist_ok=True)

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

# 二次处理的高置信度阈值（可根据实际情况调整）
HIGH_CONF_THRESHOLD = 0.9 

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


@router.post("/detect")
async def do_detect(
    file: UploadFile = File(...),
    confidence: float = Form(0.5),
    iou: float = Form(0.45),
):
    if model is None:
        raise HTTPException(
            status_code=500,
            detail=f"模型未初始化，请检查权重文件是否存在且可读取: {MODEL_PATH}",
        )

    temp_filename = f"{uuid.uuid4().hex}.jpg"
    temp_path = os.path.join(TEMP_DIR, temp_filename)

    with open(temp_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    run_name = f"run_{uuid.uuid4().hex}"

    try:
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

        if not os.path.exists(FONT_PATH):
            raise HTTPException(status_code=500, detail=f"缺少中文字体文件: {FONT_PATH}")

        result0 = results[0]

        try:
            img = result0.plot(labels=False)
        except TypeError:
            img = result0.plot()

        # === 核心修改：使用 Tensor 列表提取法，避免迭代器丢失属性 ===
        total_defects = 0
        defect_counts = {}
        max_confidence = 0.0
        detections = []

        if getattr(result0, "boxes", None) is not None and len(result0.boxes) > 0:
            boxes = result0.boxes
            total_defects = len(boxes)
            
            # 直接提取整个 Tensor 转换为 List，绝对不会出现属性丢失导致 0.0 的问题
            xyxys = boxes.xyxy.tolist()
            clses = boxes.cls.tolist()
            confs = boxes.conf.tolist() if getattr(boxes, "conf", None) is not None else [0.0] * total_defects
            
            for i in range(total_defects):
                coords = xyxys[i]
                cls_id = int(clses[i])
                conf_v = float(confs[i])
                
                eng_label = result0.names.get(cls_id, str(cls_id))
                chn_label = label_map.get(str(eng_label).lower(), eng_label)
                display_text = f"{chn_label} {conf_v:.2f}"
                
                # 1. 更新最大置信度
                if conf_v > max_confidence:
                    max_confidence = conf_v
                    
                # 2. 累加分类统计
                defect_counts[chn_label] = defect_counts.get(chn_label, 0) + 1
                
                # 3. 记录旧版的 detections 数组
                detections.append({"class": str(eng_label), "chinese_class": chn_label, "confidence": conf_v})

                # 4. 在图上画框和中文标签
                img = _draw_chinese_label(
                    img, display_text, coords, eng_label, font_path=FONT_PATH
                )

        # 5. 统一高危规则：存在至少1个病害，且最高置信度达到阈值
        has_high_conf = total_defects >= 1 and max_confidence >= HIGH_CONF_THRESHOLD

        # 保存结果图并转 Base64
        save_dir = os.path.join(TEMP_DIR, run_name)
        os.makedirs(save_dir, exist_ok=True)
        result_image_path = os.path.join(save_dir, temp_filename)
        cv2.imwrite(result_image_path, img)

        with open(result_image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")
        
        # 返回结构化统计字段
        return JSONResponse(
            content={
                "image_base64": image_b64, 
                "detections": detections,         
                "total_defects": total_defects,   
                "defect_counts": defect_counts,   
                "max_confidence": max_confidence, 
                "has_high_conf": has_high_conf    
            }
        )

    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

app.include_router(router)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)