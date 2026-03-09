import os
import shutil
import uuid
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import FileResponse
from ultralytics import YOLO
app = FastAPI(title="YOLO Standard Inference Worker")
# 标准模型权重路径：使用相对当前文件的路径，例如 best_standard.pt
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "best_standard.pt")
PORT = 8001
try:
    model = YOLO(model=MODEL_PATH)
    print("标准模型加载成功！")
except Exception as e:
    print(f"标准模型加载失败: {e}")
TEMP_DIR = "temp_runs"
os.makedirs(TEMP_DIR, exist_ok=True)
@app.post("/segment")
async def do_segment(
    file: UploadFile = File(...),
    confidence: float = Form(0.5),
    iou: float = Form(0.45),
):
    """接收云端主后端发来的原图，使用标准 YOLO 模型做分割，并返回结果图。"""
    temp_filename = f"{uuid.uuid4().hex}.jpg"
    temp_path = os.path.join(TEMP_DIR, temp_filename)
    # 1. 接收云端发来的原图
    with open(temp_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    run_name = f"run_{uuid.uuid4().hex}"
    try:
        # 2. 执行推理
        results = model.predict(
            source=temp_path,
            conf=confidence,
            iou=iou,
            save=True,
            show=False,
            project=TEMP_DIR,
            name=run_name,
        )
        # 3. 找到结果图（从 results[0].save_dir 中获取实际保存目录）
        if not results:
            raise HTTPException(status_code=500, detail="模型未返回结果")
        save_dir = getattr(results[0], "save_dir", None)
        if save_dir is None:
            raise HTTPException(status_code=500, detail="模型未提供保存目录")
        result_image_path = os.path.join(str(save_dir), temp_filename)
        if not os.path.exists(result_image_path):
            raise HTTPException(status_code=500, detail="模型未生成结果图")
        # 4. 返回图片给云端
        return FileResponse(result_image_path, media_type="image/jpeg")
    finally:
        # 可选：清理原图，避免磁盘爆满
        if os.path.exists(temp_path):
            os.remove(temp_path)
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)