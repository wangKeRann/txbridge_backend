# -*- coding: utf-8 -*-
import os
import shutil
from ultralytics import YOLO

if __name__ == '__main__':
    # 可修改区域
    MODEL_PATH = r'/data/anonym1/Users/tky_data/ultralytics-yolo11-20260203/ultralytics-yolo11-main/runs/train/exp22/weights/best.pt'
    SOURCE_PATH = r'/data/anonym1/Users/tky_data/yolov11/datasets/data9/test/images'
    OUTPUT_PROJECT = '/data/anonym1/Users/tky_data/ultralytics-yolo11-20260203/ultralytics-yolo11-main/runs/predict'
    OUTPUT_NAME = 'yolo11'

    model = YOLO(model=MODEL_PATH)

    # 执行预测
    model.predict(
        source=SOURCE_PATH,
        save=True,
        show=False,          # 如果不需要显示图像窗口，设为 False（服务器环境建议 False）
        save_txt=True,
        project=OUTPUT_PROJECT,
        name=OUTPUT_NAME
    )

    # 预测完成后，移动图像到 images 子文件夹
    output_dir = os.path.join(OUTPUT_PROJECT, OUTPUT_NAME)  # 预测输出根目录
    images_dir = os.path.join(output_dir, 'images')
    os.makedirs(images_dir, exist_ok=True)

    # 遍历输出目录，将图像文件移动到 images/ 下（排除 labels 文件夹）
    for filename in os.listdir(output_dir):
        file_path = os.path.join(output_dir, filename)
        # 如果是文件且为图像扩展名，则移动
        if os.path.isfile(file_path) and filename.lower().endswith(('.jpg', '.jpeg', '.png', '.bmp', '.tiff')):
            shutil.move(file_path, os.path.join(images_dir, filename))
            print(f'Moved {filename} to images/')