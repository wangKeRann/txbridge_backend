"""
智慧桥梁健康监测平台 - FastAPI 入口
双轨制：SQLite 存结构化数据 + uploads/ 存物理文件
python -m uvicorn main:app --reload --host 0.0.0.0 --port 8080
"""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from config import UPLOADS_ROOT
from database import init_db
from routers import projects_router, cycles_router, detect_router

app = FastAPI(title="智慧桥梁监测 API", version="1.0")
logger = logging.getLogger("uvicorn.error")


@app.middleware("http")
async def force_cors_on_all_responses(request: Request, call_next):
    """确保所有响应（含 500）都带 CORS 头，避免浏览器拦截后看不到真实错误"""
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.exception("Request failed: %s", exc)
        response = JSONResponse(
            status_code=500,
            content={"detail": str(exc)},
            headers={"Access-Control-Allow-Origin": "*"},
        )
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 开发阶段放开所有来源
    # 重要：如果 allow_origins 为 "*"，就不能开启 credentials（否则浏览器会认为不合法，拿不到 ACAO 头）
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 静态文件
UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_ROOT)), name="uploads")

# 路由：cycles 必须在 projects 之前注册，否则 /api/projects-and-cycles 会被 /api/projects/{id} 误匹配
app.include_router(cycles_router)
app.include_router(projects_router)
app.include_router(detect_router)


@app.on_event("startup")
def startup():
    init_db()
    # 可选：提前加载模型，减少首请求延迟（若未安装 ultralytics 或未放置权重，不阻断启动）
    try:
        from services.ml.segment import preload_models

        preload_models()
    except Exception as exc:
        logger.warning("Model preload skipped: %s", exc)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errs = exc.errors()
    msg = errs[0].get("msg", "校验失败") if errs else "校验失败"
    return JSONResponse(
        status_code=422,
        content={"detail": [{"msg": msg}]},
        headers={"Access-Control-Allow-Origin": "*"},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": str(exc)},
        headers={"Access-Control-Allow-Origin": "*"},
    )


@app.get("/")
def root():
    return {"msg": "智慧桥梁健康监测 API", "docs": "/docs"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
