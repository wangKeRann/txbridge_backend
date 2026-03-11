import warnings

warnings.filterwarnings('ignore')
import cv2
import numpy as np
import os
import urllib.request
from PIL import Image, ImageDraw, ImageFont
from ultralytics import YOLO


def ensure_font_exists(font_path='simhei.ttf'):
    """
    检查字体是否存在，不存在则自动从网络下载，保证代码可移植性
    """
    if not os.path.exists(font_path):
        print(f"检测到缺失中文字体，正在自动下载 {font_path} ...")
        # 使用稳定的 GitHub Raw 镜像链接加速下载
        url = "https://mirror.ghproxy.com/https://raw.githubusercontent.com/StellarCN/scp_zh/master/fonts/SimHei.ttf"
        try:
            urllib.request.urlretrieve(url, font_path)
            print("✅ 字体自动下载完成！")
        except Exception as e:
            print(f"镜像下载失败 ({e})，正在尝试备用官方链接...")
            try:
                url_backup = "https://raw.githubusercontent.com/StellarCN/scp_zh/master/fonts/SimHei.ttf"
                urllib.request.urlretrieve(url_backup, font_path)
                print("✅ 字体自动下载完成！")
            except Exception as e2:
                print(f"❌ 自动下载失败: {e2}。请确保网络畅通，或手动放入字体文件。")


# 1. 建立中英文映射字典 (全部用小写匹配)
label_map = {
    'crack': '裂缝',
    'efflorescence': '泛碱',
    'spalling': '剥落'
}

# 2. 为不同类别分配学术级高级配色 (BGR格式，OpenCV 专用)
color_map = {
    'crack': (60, 40, 220),  # 裂缝：优雅的深绯红色 (突出危险性)
    'efflorescence': (190, 180, 50),  # 泛碱：柔和的湖蓝/孔雀蓝色 (对比混凝土背景)
    'spalling': (60, 130, 240)  # 剥落：温暖的琥珀橙色 (高对比度)
}


def draw_chinese_label(img, text, box, category_eng, font_path='simhei.ttf', font_size=24, line_width=2):
    """
    使用 PIL 在图像上绘制带有分类独立颜色的实心背景和中文标签
    """
    x1, y1, x2, y2 = [int(v) for v in box]

    # 动态获取对应类别的颜色，未定义的类别默认使用低饱和度灰色
    box_color = color_map.get(category_eng.lower(), (128, 128, 128))
    text_color = (255, 255, 255)  # 白色文字

    # 绘制外边框
    cv2.rectangle(img, (x1, y1), (x2, y2), box_color, line_width)

    # 转换至PIL
    cv2_im = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    pil_im = Image.fromarray(cv2_im)
    draw = ImageDraw.Draw(pil_im)

    try:
        font = ImageFont.truetype(font_path, font_size, encoding="utf-8")
    except IOError:
        return img  # 如果极特殊情况字体依然加载失败，只画框

    left, top, right, bottom = font.getbbox(text)
    text_w = right - left
    text_h = bottom - top + 6

    # PIL 绘制背景色块 (BGR 转 RGB)
    rgb_box_color = box_color[::-1]
    text_bg_y1 = max(0, y1 - text_h)
    draw.rectangle(
        [x1, text_bg_y1, x1 + text_w, text_bg_y1 + text_h],
        fill=rgb_box_color
    )

    # 写入中文
    draw.text((x1, text_bg_y1), text, fill=text_color, font=font)

    return cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)


if __name__ == '__main__':
    # 自动保障字体环境
    font_path = 'simhei.ttf'
    ensure_font_exists(font_path)

    # 加载模型
    model_path = '/data/anonym1/Users/tky_data/ultralytics-yolo11-20260203/ultralytics-yolo11-main/runs/train/exp22/weights/best.pt'
    model = YOLO(model_path)

    input_dir = '/data/anonym1/Users/tky_data/yolov11/datasets/data9/test/images'
    save_dir = 'runs/detect/exp_chinese'
    os.makedirs(save_dir, exist_ok=True)

    # 执行预测 (加入 stream=True 防止批量预测时爆内存)
    results = model.predict(
        source=input_dir,
        imgsz=640,
        save=False,
        stream=True
    )

    # 遍历处理并接管画图
    for result in results:
        img = result.orig_img.copy()
        img_name = os.path.basename(result.path)

        if result.boxes is not None and len(result.boxes) > 0:
            for box in result.boxes:
                coords = box.xyxy[0].tolist()
                cls_id = int(box.cls[0].item())
                conf = box.conf[0].item()

                # 获取英文名并转小写匹配中文
                eng_label = result.names[cls_id]
                chn_label = label_map.get(eng_label.lower(), eng_label)

                display_text = f"{chn_label} {conf:.2f}"

                # 传入 eng_label 用于动态颜色匹配
                img = draw_chinese_label(img, display_text, coords, eng_label, font_path=font_path)

        # 保存图片
        save_path = os.path.join(save_dir, img_name)
        cv2.imwrite(save_path, img)

    print(f"\n✅ 所有图片处理完毕！带独立配色的中文检测图已保存至: {save_dir}")