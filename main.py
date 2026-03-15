"""
智慧桥梁健康监测平台 - FastAPI 入口
双轨制：SQLite 存结构化数据 + uploads/ 存物理文件
python -m uvicorn main:app --reload --host 0.0.0.0 --port 8080
"""
import logging
import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from config import UPLOADS_ROOT
from database import init_db
from routers import (
    projects_router,
    cycles_router,
    detect_router,
    reviews_router,
    work_orders_router,
    mini_program_router,
)

# CORS 允许的来源（正式域名 + 本地开发）
ALLOWED_ORIGINS = [
    "https://txbridge.cn",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]

app = FastAPI(title="智慧桥梁监测 API", version="1.0")
logger = logging.getLogger("uvicorn.error")


def _cors_headers(origin: str | None):
    """当 origin 在允许列表中时返回 CORS 头（用于 credentials 模式）"""
    if origin and origin in ALLOWED_ORIGINS:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
        }
    return {}


@app.middleware("http")
async def force_cors_on_all_responses(request: Request, call_next):
    """确保所有响应（含 500）都带 CORS 头，避免浏览器拦截后看不到真实错误"""
    origin = request.headers.get("origin")
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.exception("Request failed: %s", exc)
        response = JSONResponse(
            status_code=500,
            content={"detail": str(exc)},
            headers=_cors_headers(origin),
        )
    for k, v in _cors_headers(origin).items():
        response.headers[k] = v
    return response


# CORS（正式环境用具体域名 + credentials）
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- 路由：统一加 /api 前缀 ---
API_PREFIX = "/api"
app.include_router(cycles_router, prefix=API_PREFIX)
app.include_router(projects_router, prefix=API_PREFIX)
app.include_router(detect_router, prefix=API_PREFIX)
app.include_router(reviews_router, prefix=API_PREFIX)
app.include_router(work_orders_router, prefix=API_PREFIX)
app.include_router(mini_program_router, prefix=API_PREFIX)


# --- 静态文件挂载（核心修改点） ---
UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
# 必须改为 "/api/uploads" 才能接住 Nginx 传过来的路径，并使用 resolve() 获取绝对路径防止找不到文件夹
app.mount("/api/uploads", StaticFiles(directory=str(UPLOADS_ROOT.resolve())), name="uploads")


@app.on_event("startup")
def startup():
    init_db()


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errs = exc.errors()
    msg = errs[0].get("msg", "校验失败") if errs else "校验失败"
    origin = request.headers.get("origin")
    return JSONResponse(
        status_code=422,
        content={"detail": [{"msg": msg}]},
        headers=_cors_headers(origin),
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    origin = request.headers.get("origin")
    return JSONResponse(
        status_code=500,
        content={"detail": str(exc)},
        headers=_cors_headers(origin),
    )


@app.get("/")
def root():
    return {"msg": "智慧桥梁健康监测 API", "docs": "/docs"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)