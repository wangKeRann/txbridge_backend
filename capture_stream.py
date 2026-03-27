"""
无人机 RTMP 抽帧服务 - 稳健平衡版
目标：3-4秒延迟，低 CPU 占用，高稳定性
运行：python3 capture_stream.py
"""
import os
import cv2
import time
from pathlib import Path
from config import UPLOADS_ROOT

# 建议先用 127.0.0.1，如果连不上再换成公网 IP
RTMP_URL = "rtmp://127.0.0.1:1935/live/bridge"

def start_capture():
    # 确保目录存在
    raw_dir = UPLOADS_ROOT / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    final_path = str(raw_dir / "latest.jpg")
    temp_path = str(raw_dir / "temp_latest.jpg")

    print(f"📡 [稳健模式] 启动监听: {RTMP_URL}")
    
    while True:
        # 使用最标准的方式打开流
        cap = cv2.VideoCapture(RTMP_URL)
        
        if not cap.isOpened():
            print("⏳ 未检测到推流信号，5秒后重试...")
            time.sleep(5)
            continue

        print("✅ 视频流已连接，正在稳定抽帧...")
        
        last_save_time = 0
        
        while True:
            ret, frame = cap.read()
            
            if not ret:
                print("⚠️ 信号中断或流结束，尝试重连...")
                break
            
            curr_time = time.time()
            
            # 🌟 每 0.2 秒保存一张图 (即 5 FPS)
            # 这样既能保证检测灵敏度，又不会产生巨大的延迟积压
            if curr_time - last_save_time >= 0.2:
                try:
                    # 降低质量到 75，减小硬盘负担
                    cv2.imwrite(temp_path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                    os.replace(temp_path, final_path)
                    last_save_time = curr_time
                except Exception as e:
                    print(f"❌ 写入磁盘失败: {e}")

        cap.release()
        time.sleep(2) # 连不上了歇 2 秒再试

if __name__ == "__main__":
    try:
        start_capture()
    except KeyboardInterrupt:
        print("\n👋 已手动停止服务。")