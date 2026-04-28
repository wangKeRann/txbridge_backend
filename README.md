# txbridge

智慧桥梁监测后端服务，基于 FastAPI，提供项目管理、巡检周期、检测结果、复核、工单及小程序相关接口。

## 功能概览

- 项目与巡检周期管理
- 检测与复核流程接口
- 工单流转接口
- 小程序端接口支持
- 点云 COPC 文件临时签名 URL 下发

## 技术栈

- Python 3.10+
- FastAPI
- Uvicorn
- SQLite（结构化数据）

## 目录结构

- `main.py`：应用入口与中间件、核心路由挂载
- `routers/`：业务路由（projects/cycles/detect/reviews/work_orders/mini_program）
- `services/`：业务服务逻辑
- `models/`：模型相关代码
- `workers/`：检测工作流/模型执行相关代码
- `uploads/`：本地上传与中间产物目录（默认不入库）

## 安装依赖

```bash
pip install -r requirements.txt
```

## 本地启动

```bash
python -m uvicorn main:app --reload --host 0.0.0.0 --port 8080
```

启动后可访问：

- API 根地址：`http://127.0.0.1:8080`
- OpenAPI 文档：`http://127.0.0.1:8080/docs`

## 环境变量（可选）

点云 OSS 临时签名接口会读取以下环境变量：

- `OSS_REGION`（默认 `cn-hangzhou`）
- `OSS_BUCKET`（默认 `bridge-1`）
- `OSS_COPC_KEY`（默认 `pointcloud/copc/model.copc.laz`）
- `OSS_SIGN_EXPIRES_SECONDS`（默认 `7200`）
- `OSS_ALLOWED_PREFIX`（默认 `pointcloud/copc/`）

> 生产环境请通过环境变量注入密钥，不要将密钥写入代码。

## 数据与文件说明

- 使用 SQLite 数据库存储结构化数据（默认 `database.db`）
- 上传与推理中间文件默认写入 `uploads/`
- `database.db`、`uploads/`、日志等已在 `.gitignore` 中忽略

## 仓库地址

[https://github.com/wangKeRann/txbridge](https://github.com/wangKeRann/txbridge)
