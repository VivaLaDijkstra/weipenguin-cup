"""FastAPI 应用入口：健康检查、可选路由自动注册、前端静态资源与 SPA 回退。

其他 agent 新增的 `app/routers/<name>.py`（pages/fish/season/period/draft/bracket/ops）
若存在并导出 `router`（FastAPI APIRouter），会在导入本模块时自动注册；路由路径本身
不带 `/api` 前缀时自动补上 `/api`。模块不存在时静默跳过，不影响本入口导入。
"""
from __future__ import annotations

import importlib
import http
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config  # noqa: F401  # 导入即校验 config/tournament.yaml 可读
from app.config import REPO_ROOT

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"

ROUTER_MODULES = (
    "pages",
    "fish",
    "season",
    "reviews",
    "period",
    "draft",
    "bracket",
    "ops",
    "standings",
    "reports",
    "honors",
    "share",
)

CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'"
)

DEFAULT_ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "state_conflict",
    413: "payload_too_large",
    429: "rate_limited",
    500: "internal_error",
}

DEFAULT_ERROR_DETAILS = {
    400: "请求不合法",
    401: "未登录或未报名",
    403: "无权限",
    404: "不存在",
    405: "方法不允许",
    409: "状态冲突，请刷新后重试",
    413: "内容过大",
    429: "请求过于频繁，请稍后再试",
    500: "服务器内部错误",
}

app = FastAPI(title=config.tournament_name(), version="0.1.0")


# ---- 响应头（/api/* 禁止缓存 + 基础安全头） ----
@app.middleware("http")
async def _response_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/api" or path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
    response.headers.setdefault("Content-Security-Policy", CSP_HEADER)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


# ---- 统一错误体：{"detail": 中文提示, "code": "..."} ----
def _default_code(status_code: int) -> str:
    return DEFAULT_ERROR_CODES.get(status_code, "error")


def _default_detail(status_code: int) -> str:
    return DEFAULT_ERROR_DETAILS.get(status_code, "请求失败")


@app.exception_handler(StarletteHTTPException)
async def _http_exception_handler(_request: Request, exc: StarletteHTTPException):
    status_code = exc.status_code
    detail: Any = exc.detail
    code: str | None = None
    extra: dict[str, Any] = {}
    if isinstance(detail, dict):
        payload = dict(detail)
        raw_detail = payload.pop("detail", None)
        raw_code = payload.pop("code", None)
        detail = raw_detail if isinstance(raw_detail, str) and raw_detail else _default_detail(status_code)
        code = str(raw_code) if raw_code else None
        extra = payload
    elif not isinstance(detail, str) or not detail.strip():
        detail = _default_detail(status_code)
    else:
        try:
            phrase = http.HTTPStatus(status_code).phrase
        except ValueError:
            phrase = None
        if detail == phrase or detail == "Not Found":
            detail = _default_detail(status_code)
    content: dict[str, Any] = {"detail": detail, "code": code or _default_code(status_code)}
    content.update(extra)
    return JSONResponse(status_code=status_code, content=content, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(_request: Request, exc: RequestValidationError):
    errors = exc.errors()
    if errors:
        first = errors[0]
        loc = ".".join(str(part) for part in first.get("loc", ()) if part not in ("body", "query", "path"))
        msg = str(first.get("msg", "参数不合法"))
        detail = f"请求参数不合法：{loc} {msg}" if loc else f"请求参数不合法：{msg}"
    else:
        detail = "请求参数不合法"
    return JSONResponse(status_code=400, content={"detail": detail, "code": "validation_error"})


# ---- 健康检查 ----
@app.get("/api/health")
def health() -> dict[str, bool]:
    return {"ok": True}


# ---- 可选路由自动注册（模块不存在时跳过） ----
def _register_optional_routers() -> None:
    for name in ROUTER_MODULES:
        module_name = f"app.routers.{name}"
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name in (module_name, "app.routers"):
                continue
            raise
        router = getattr(module, "router", None)
        if router is None:
            continue
        paths = [getattr(route, "path", "") for route in getattr(router, "routes", [])]
        prefix = "" if any(p == "/api" or p.startswith("/api/") for p in paths) else "/api"
        app.include_router(router, prefix=prefix)


_register_optional_routers()


# ---- /api/* 未匹配路由返回 JSON 404（绝不落到 SPA index.html） ----
@app.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def api_not_found(path: str) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "接口不存在", "code": "not_found"})


# ---- 前端静态资源 + SPA 回退到 index.html ----
def _dist_file(dist: Path, rel_path: str) -> Path | None:
    """返回 dist 内存在的文件；越界/不存在返回 None。"""
    if not dist.is_dir():
        return None
    try:
        root = dist.resolve()
        candidate = (dist / rel_path).resolve()
    except OSError:
        return None
    if candidate != root and root not in candidate.parents:
        return None
    if candidate.is_file():
        return candidate
    return None


@app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def spa_fallback(full_path: str):
    dist = Path(FRONTEND_DIST)
    if dist.is_dir():
        if full_path:
            target = _dist_file(dist, full_path)
            if target is not None:
                return FileResponse(target)
        index = _dist_file(dist, "index.html")
        if index is not None:
            return FileResponse(
                index,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )
    return JSONResponse(
        status_code=404,
        content={"detail": "前端尚未构建（frontend/dist 不存在）", "code": "not_found"},
    )


if __name__ == "__main__":  # pragma: no cover - 本地手动启动
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
