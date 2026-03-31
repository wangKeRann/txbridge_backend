import os
import cv2
import time
import uuid
from pathlib import Path

# 屏蔽烦人的 OpenCV 内部警告日志
os.environ["OPENCV_LOG_LEVEL"] = "FATAL"

# --- 配置 ---
RTMP_URL = "rtmp://47.110.239.162:1935/live/bridge"
SAVE_DIR = Path("/www/wwwroot/bridge_api/cloud_api/uploads/raw")
FRAME_INTERVAL = 0.5  # 抽帧间隔 (0.5秒 = 2 FPS)

def start_capture():
    # 确保目录存在且权限正确
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    final_path = str(SAVE_DIR / "latest.jpg")
    
    print(f"🚀 [稳定版] 抽帧服务启动中...")
    print(f"📡 监听地址: {RTMP_URL}")

    while True:
        # 使用 FFMPEG 后端打开，并设置连接超时
        cap = cv2.VideoCapture(RTMP_URL, cv2.CAP_FFMPEG)
        # 核心：设置缓冲区为1，降低积压导致的延迟
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        if not cap.isOpened():
            print("⏳ 信号未就绪，等待推流中 (5s)...")
            time.sleep(5)
            continue

        print("✅ 视频流已连接，正在稳定抽帧...")
        last_save_time = 0
        
        while True:
            # 1. grab() 只抓取不解码，极大地节省 CPU
            if not cap.grab():
                print("⚠️ 流信号中断，准备重连...")
                break
                
            curr_time = time.time()
            
            # 2. 到达间隔点才执行 retrieve() 真正解码图像
            if curr_time - last_save_time >= FRAME_INTERVAL:
                ret, frame = cap.retrieve()
                if not ret: break
                
                # 3. 采用唯一的临时文件名，彻底解决 os.replace 报错
                temp_name = f"tmp_{uuid.uuid4().hex[:6]}.jpg"
                temp_path = str(SAVE_DIR / temp_name)
                
                try:
                    # 写入图片，质量设为 75 (平衡体积与清晰度)
                    success = cv2.imwrite(temp_path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                    if success:
                        os.replace(temp_path, final_path)
                        last_save_time = curr_time
                except Exception:
                    # 即使写入偶尔失败也跳过，不中断程序
                    if os.path.exists(temp_path):
                        try: os.remove(temp_path)
                        except: pass
            
            # 给 CPU 留 1ms 喘息
            time.sleep(0.001)

        cap.release()
        print("🔄 正在尝试重新建立连接...")
        time.sleep(2)

if __name__ == "__main__":
    try:
        start_capture()
    except KeyboardInterrupt:
        print("\n👋 服务已手动停止。")