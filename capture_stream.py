"""
无人机 RTMP 流抽帧服务 (独立进程)
只做一件事：从 RTMP 拉流，并将最新的一帧原子覆盖到 uploads/raw/latest.jpg
"""
import cv2
import os
import time
from pathlib import Path

# 使用 config 中配置的路径
from config import UPLOADS_ROOT

RTMP_URL = "rtmp://47.110.239.162:1935/live/bridge"

def start_capture():
    # 确保 raw 文件夹存在
    raw_dir = UPLOADS_ROOT / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    
    cap = cv2.VideoCapture(RTMP_URL)
    print(f"🚀 开始监听推流: {RTMP_URL}")
    print(f"📁 最新帧保存路径: {raw_dir / 'latest.jpg'}")
    
    while True:
        # 1. 连续 grab 清空 OpenCV 内部缓冲区，确保拿到的是“此时此刻”的最新画面
        for _ in range(10): 
            cap.grab() 
        ret, frame = cap.retrieve()

        if not ret:
            print("等待无人机视频流推入...")
            time.sleep(2)
            cap.open(RTMP_URL)
            continue
            
        # 2. 保存临时文件
        temp_path = raw_dir / "temp_latest.jpg"
        cv2.imwrite(str(temp_path), frame)
        
        # 3. 原子重命名（瞬间覆盖，前端和 API 读取时绝对不会拿到损坏的半截图片）
        final_path = raw_dir / "latest.jpg"
        os.replace(str(temp_path), str(final_path))
        
        # 休息 3 秒再截下一张
        time.sleep(3)

if __name__ == "__main__":
    start_capture()