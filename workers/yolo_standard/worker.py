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
from collections import deque

try:
    # 可选依赖：如果装了 scikit-image，就用它的 skeletonize
    from skimage.morphology import skeletonize as _skimage_skeletonize
except Exception:
    _skimage_skeletonize = None

app = FastAPI(title="YOLO Custom Inference Worker (8002)")

router = APIRouter(prefix="/api", tags=["inference"])

# 标准模型权重路径
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "best_standard.pt")

# 中文字体路径
FONT_PATH = os.path.join(BASE_DIR, "SourceHanSansCN-Normal.ttf")
if not os.path.isfile(FONT_PATH):
    _win_font = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Fonts", "msyh.ttc")
    FONT_PATH = _win_font if os.path.isfile(_win_font) else None

PORT = 8002

try:
    model = YOLO(model=MODEL_PATH)
    print(f"8002 分割模型加载成功！路径: {MODEL_PATH}")
except Exception as e:
    print(f"8002 模型加载失败: {e}")

TEMP_DIR = "temp_runs"
os.makedirs(TEMP_DIR, exist_ok=True)

# 英文类别 -> 中文显示
label_map = {
    "crack": "裂缝",
    "efflorescence": "泛碱",
    "spalling": "剥落",
}

# 颜色映射 (B, G, R)
color_map = {
    "crack": (60, 40, 220),
    "efflorescence": (190, 180, 50),
    "spalling": (60, 130, 240),
}

# 相机参数 (计算 ISD)
CAMERA_PARAMS = {
    "focal_length_mm": 85.0,
    "distance_mm": 2000.0,
    "sensor_width_mm": 100.0,
    "image_width_px": 1920,
}


def calculate_isd(camera_params):
    f = camera_params["focal_length_mm"]
    d = camera_params["distance_mm"]
    s = camera_params["sensor_width_mm"]
    w = camera_params["image_width_px"]
    return (s * d) / (w * f)


def skeletonize_cv(mask: np.ndarray) -> np.ndarray:
    img = (mask.astype(np.uint8) * 255)
    skel = np.zeros(img.shape, np.uint8)
    element = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    while True:
        eroded = cv2.erode(img, element)
        if cv2.countNonZero(eroded) == 0:
            break
        temp = cv2.dilate(eroded, element)
        temp = cv2.subtract(img, temp)
        skel = cv2.bitwise_or(skel, temp)
        img = eroded
    return skel.astype(bool)


def skeletonize_mask(mask: np.ndarray) -> np.ndarray:
    if _skimage_skeletonize is not None:
        return _skimage_skeletonize(mask)
    return skeletonize_cv(mask)


def calculate_skeleton_length(skeleton):
    coords = np.column_stack(np.where(skeleton))
    if len(coords) < 2:
        return 0.0
    visited, total_length = set(), 0.0
    start, q = tuple(coords[0]), deque([tuple(coords[0])])
    visited.add(start)
    while q:
        y, x = q.popleft()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                ny, nx = y + dy, x + dx
                if (ny, nx) in visited:
                    continue
                if 0 <= ny < skeleton.shape[0] and 0 <= nx < skeleton.shape[1] and skeleton[ny, nx]:
                    total_length += float(np.sqrt(dy ** 2 + dx ** 2))
                    visited.add((ny, nx))
                    q.append((ny, nx))
    return total_length


def calculate_crack_max_width(skeleton, mask):
    dist_transform = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    skeleton_dist = dist_transform[skeleton]
    return float(np.max(skeleton_dist) * 2) if len(skeleton_dist) > 0 else 0.0


def determine_disease_level(cls_name, length_m=None, width_mm=None, area_m2=None):
    if cls_name == "裂缝":
        if length_m is None or width_mm is None:
            return "未知"
        if length_m >= 1 or width_mm >= 0.2:
            return "高危"
        if (0.3 <= length_m < 1) or (0.1 <= width_mm < 0.2):
            return "中等"
        return "轻微"
    if cls_name == "泛碱":
        if area_m2 is None:
            return "未知"
        if area_m2 >= 0.2:
            return "高危"
        if 0.05 <= area_m2 < 0.2:
            return "中等"
        return "轻微"
    if cls_name == "剥落":
        if area_m2 is None:
            return "未知"
        if area_m2 >= 0.1:
            return "高危"
        if 0.02 <= area_m2 < 0.1:
            return "中等"
        return "轻微"
    return "未知"


def _draw_chinese_label(
    img_bgr: np.ndarray, text: str, box_xyxy, category_eng: str, *, font_path: str, font_size: int = 24, line_width: int = 2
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

    # 保证文字背景和文字都在图像范围内，避免右侧被裁掉（末尾字符丢失）
    img_w, img_h = pil_im.size
    text_x = max(0, min(x1, max(0, img_w - text_w - 1)))
    text_bg_x2 = min(img_w - 1, text_x + text_w)
    text_bg_y2 = min(img_h - 1, text_bg_y1 + text_h)

    draw.rectangle([text_x, text_bg_y1, text_bg_x2, text_bg_y2], fill=rgb_box_color)
    draw.text((text_x, text_bg_y1), text, fill=text_color, font=font)
    
    return cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)


@router.post("/segment")
async def do_segment(
    file: UploadFile = File(...),
    confidence: float = Form(0.5),
    iou: float = Form(0.45),
):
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
            
        result0 = results[0]
        
        # 兜底：获取一张包含所有病害的全景图
        try:
            overall_img = result0.plot(labels=False) if FONT_PATH else result0.plot()
        except TypeError:
            overall_img = result0.plot()

        detections = []
        isd_mm_per_px = calculate_isd(CAMERA_PARAMS)
        cls_counter = {"裂缝": 1, "泛碱": 1, "剥落": 1}
        
        orig_h, orig_w = result0.orig_img.shape[:2]
        orig_masks = None
        
        # 预处理所有的 masks，使其与原图大小一致
        if getattr(result0, "masks", None) is not None:
            mask_data = result0.masks.data.cpu().numpy()
            if mask_data.shape[1] != orig_h or mask_data.shape[2] != orig_w:
                mask_data = [cv2.resize(m, (orig_w, orig_h), interpolation=cv2.INTER_NEAREST) for m in mask_data]
            orig_masks = np.array(mask_data).astype(bool)

        # ================= 核心处理循环 =================
        if getattr(result0, "boxes", None) is not None:
            for idx, b in enumerate(result0.boxes):
                # 1. 解析基础信息
                cls_id = int(b.cls[0].item())
                eng_label = result0.names.get(cls_id, str(cls_id))
                zh_label = label_map.get(str(eng_label).lower(), str(eng_label))
                conf_v = float(b.conf[0].item()) if getattr(b, "conf", None) is not None else None
                disease_num = cls_counter.get(zh_label, 1)
                disease_name = f"{disease_num}{zh_label}"

                geometry = {}
                geometry_text = ""
                level = "未知"
                
                # 2. 【核心】：复印一张干净的原图画布，专门留给这一个病害！
                single_clean_img = result0.orig_img.copy()
                color_bgr = color_map.get(str(eng_label).lower(), (0, 0, 255))

                # 3. 计算参数，并在干净画布上画出它的专属 Mask
                if orig_masks is not None and idx < len(orig_masks):
                    mask = orig_masks[idx]
                    
                    # 仅把当前病害的像素点变色 (Alpha 融合)
                    single_clean_img[mask] = single_clean_img[mask] * 0.5 + np.array(color_bgr) * 0.5

                    if zh_label == "裂缝":
                        skeleton = skeletonize_mask(mask)
                        length_m = (calculate_skeleton_length(skeleton) * isd_mm_per_px) / 1000.0
                        width_mm = calculate_crack_max_width(skeleton, mask) * isd_mm_per_px
                        level = determine_disease_level(zh_label, length_m=length_m, width_mm=width_mm)
                        geometry = {"length_m": round(length_m, 4), "width_mm": round(width_mm, 4)}
                        geometry_text = f"长:{length_m:.2f}m; 宽:{width_mm:.1f}mm"
                    elif zh_label in ("泛碱", "剥落"):
                        area_m2 = float(np.count_nonzero(mask) * (isd_mm_per_px / 1000.0) ** 2)
                        level = determine_disease_level(zh_label, area_m2=area_m2)
                        geometry = {"area_m2": round(area_m2, 6)}
                        geometry_text = f"面积:{area_m2:.4f}m²"

                # 4. 在这专属图上画它的专属边框和文字
                x1, y1, x2, y2 = [int(v) for v in b.xyxy[0].tolist()]
                display_text = f"{disease_name} | {level} | {geometry_text}"
                
                single_clean_img = _draw_chinese_label(
                    single_clean_img, display_text, [x1, y1, x2, y2], eng_label, font_path=FONT_PATH
                )
                
                # 给全景图（兜底用）也画上同样的标签，保持风格一致
                overall_img = _draw_chinese_label(
                    overall_img, display_text, [x1, y1, x2, y2], eng_label, font_path=FONT_PATH
                )

                # 5. 【核心】：把这张专属于该病害的图片，编码成 Base64 字符串
                _, single_buffer = cv2.imencode('.jpg', single_clean_img)
                single_b64 = base64.b64encode(single_buffer).decode('utf-8')

                # 6. 把所有信息（包含专属图的 Base64）塞进字典
                detections.append(
                    {
                        "disease_no": disease_num,
                        "disease_name": disease_name,
                        "disease_type": zh_label,
                        "risk_level": level,
                        "geometry_params": geometry,
                        "geometry_text": geometry_text,
                        "confidence": conf_v,
                        "single_image_base64": single_b64, # 这里！携带了它独一无二的截图
                    }
                )
                cls_counter[zh_label] = disease_num + 1
        # ================= 循环结束 =================

        # 把全景图也转成 Base64 返回，以防主后端还有别的地方需要看整体
        _, overall_buffer = cv2.imencode('.jpg', overall_img)
        overall_b64 = base64.b64encode(overall_buffer).decode('utf-8')

        return JSONResponse(
            content={
                "image_base64": overall_b64,     # 全景图 (兜底)
                "camera_params": CAMERA_PARAMS,
                "isd_mm_per_px": isd_mm_per_px,
                "detections": detections,        # 每个病害详情 + 专属单图 Base64
            }
        )
        
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

app.include_router(router)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)