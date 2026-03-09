# YOLO Custom Worker (`yolov11`)

这个目录是 **本地算力端的自定义 YOLO worker（yolo_custom）**，用于接收云端主后端转发过来的图片，在本机显卡上执行分割推理，并把结果图返回给云端。

云端主后端会根据 `op == 2` 时，调用本服务的：

- `POST /segment`
- 端口：`8002`

## 1. 环境准备

推荐使用 Python 3.10+，在本机（带显卡的电脑）创建独立虚拟环境：

```bash
cd yolov11
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / WSL:
source .venv/bin/activate

pip install -U pip
pip install -r requirements.txt
```

`requirements.txt` 主要包含：

- `fastapi` / `uvicorn[standard]`：提供 HTTP 服务
- `python-multipart`：支持表单文件上传
- `ultralytics`：YOLO 模型库

## 2. 模型权重路径

在 `worker.py` 中，模型路径目前写死为你测试时使用的权重：

```python
MODEL_PATH = r"F:\yolov11\yolov11\best.pt"
```

如果你之后把权重文件放到当前目录，例如 `yolov11/best.pt`，可以改成：

```python
MODEL_PATH = "best.pt"
```

只要保证路径指向正确的 `.pt` 文件即可。

## 3. 启动自定义 YOLO Worker（8002）

在虚拟环境激活后：

```bash
cd yolov11
python worker.py
# 或者
uvicorn worker:app --host 0.0.0.0 --port 8002
```

启动成功后，本机会监听：

- `http://0.0.0.0:8002/segment`

云端主后端部署到阿里云后，只需要把 `routers/detect.py` 里的：

```python
LOCAL_CUSTOM_MODEL_URL = "http://127.0.0.1:8002/segment"
```

替换成通过 Tailscale 暴露出来的本机 IP，比如：

```python
LOCAL_CUSTOM_MODEL_URL = "http://100.x.y.z:8002/segment"
```

即可让云端主后端把 `op == 2` 的检测请求转发到当前这个自定义 YOLO worker。

## 4. 接口约定

`POST /segment` 接收以下字段（`multipart/form-data`）：

- `file`: 图片文件
- `confidence`: 置信度阈值（float，默认 0.5）
- `iou`: IOU 阈值（float，默认 0.45）

返回值是处理后的 **图片文件内容**，云端主后端会将其保存到 `uploads/` 的结果目录，再写入数据库。

