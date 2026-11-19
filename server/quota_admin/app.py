"""独立额度管理 HTTP 服务，认证与管理接口不挂载到用户 MCP/REST。"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server.quota_admin.auth import Auth, Principal
from server.quota_admin.models import Adjustment, AdminError
from server.quota_admin.repository import Repository

STATIC = Path(__file__).with_name("static")
logger = logging.getLogger(__name__)


def create_app(
    repository: Repository, auth: Auth | None = None, *, check_schema: bool = True,
) -> FastAPI:
    """创建独立后台，默认启动时检查数据库结构，缺失时拒绝启动。"""
    auth = auth or Auth(lambda app_id: repository.get_config("quota_admin.access_app", app_id))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if check_schema:
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(repository.check_schema)
        yield

    app = FastAPI(title="运营额度管理", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    @app.middleware("http")
    async def headers(request: Request, call_next: Any):
        if request.method == "POST":
            # iframe 内请求仍应与页面自身同源，父页面白名单不代替写入保护。
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"error": {"code": "cross_origin", "message": "不允许跨站操作"}}, status_code=403)
            if request.headers.get("x-quota-admin") != "1":
                return JSONResponse({"error": {"code": "invalid_request", "message": "缺少管理请求标识"}}, status_code=403)
            size = request.headers.get("content-length", "")
            if size and (not size.isdigit() or int(size) > 8192):
                return JSONResponse({"error": {"code": "body_too_large", "message": "请求体过大"}}, status_code=413)
            # 对分块传输同样限制长度，不依赖客户端提供 Content-Length。
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 8192:
                    return JSONResponse({"error": {"code": "body_too_large", "message": "请求体过大"}}, status_code=413)
            request._body = bytes(body)
        response = await call_next(request)
        identity = getattr(request.state, "principal", None)
        frame_origins = identity.frame_origins if identity else ()
        frame_ancestors = " ".join(frame_origins) if frame_origins else "'none'"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not frame_origins:
            response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self'; font-src 'self'; connect-src 'self'; "
            f"frame-ancestors {frame_ancestors}; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(AdminError)
    async def admin_error(_request: Request, exc: AdminError) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        # 不回显原始输入或网关密钥。
        return JSONResponse({"error": {"code": "invalid_input", "message": "参数格式错误，请检查邮箱、次数和调整原因"}}, status_code=422)

    @app.exception_handler(Exception)
    async def storage_error(_request: Request, exc: Exception) -> JSONResponse:
        # 错误日志只记录异常类型，避免数据库异常携带查询参数或凭证。
        logger.error("额度后台请求失败：%s", type(exc).__name__)
        return JSONResponse({"error": {"code": "service_unavailable", "message": "额度服务暂不可用，请稍后重试同一操作"}}, status_code=503)

    def principal(request: Request) -> Principal:
        # 本机适配器在检查真实回环连接后注入状态，外部请求头无法模拟此状态。
        identity = getattr(request.state, "local_principal", None) or auth.resolve(
            request.headers.get("x-quota-app-id", ""), request.headers.get("x-quota-api-key", ""),
        )
        if identity is None:
            raise AdminError("unauthorized", "未通过接入认证，请从授权系统进入", 401)
        request.state.principal = identity
        return identity

    Actor = Annotated[Principal, Depends(principal)]

    @app.get("/", include_in_schema=False)
    def home(request: Request) -> FileResponse:
        """首屏校验 URL 凭证，来源策略由该应用的数据库配置生成。"""
        identity = getattr(request.state, "local_principal", None) or auth.resolve(
            request.query_params.get("app_id", ""), request.query_params.get("api_key", ""),
        )
        if identity is None:
            raise AdminError("unauthorized", "接入链接无效或已停用，请从授权系统重新打开", 401)
        request.state.principal = identity
        return FileResponse(STATIC / "index.html")

    @app.get("/health/live")
    def live() -> dict[str, str]:
        """供进程管理器检查存活，不返回数据库配置。"""
        return {"status": "live"}

    @app.get("/api/v1/me")
    def me(actor: Actor) -> dict[str, Any]:
        """返回应用审计身份与后台能力，不返回密钥。"""
        return {"username": actor.username, "role": actor.role,
                "daily_grants_enabled": repository.grants_enabled}

    @app.get("/api/v1/policies")
    def policies(actor: Actor) -> dict[str, Any]:
        """读取全量工具规则，服务名称来自实际运行库。"""
        return {"items": repository.policies()}

    @app.get("/api/v1/quotas")
    def quotas(
        actor: Actor, email: str = Query(default="", max_length=254),
        service: str = Query(default="", max_length=64),
        extra_only: bool = Query(default=False),
        limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """分页查看已知用户，或精确查询邮箱的所有服务额度。"""
        try:
            email = Adjustment.valid_email(email)
        except ValueError as exc:
            raise AdminError("invalid_email", str(exc), 422) from exc
        return repository.quotas(email=email, service=service, limit=limit, offset=offset,
                                 extra_only=extra_only)

    @app.get("/api/v1/actions")
    def actions(
        actor: Actor, email: str = Query(default="", max_length=254),
        service: str = Query(default="", max_length=64),
        limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        """按用户和服务分页查看调整流水。"""
        return repository.actions(email=email.strip().lower(), service=service, limit=limit, offset=offset)

    @app.post("/api/v1/adjustments")
    def adjustment(body: Adjustment, actor: Actor) -> dict[str, Any]:
        """仅授权运营可写入用户额度，全局基础规则仅管理员可改。"""
        return repository.adjust(body, actor)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
