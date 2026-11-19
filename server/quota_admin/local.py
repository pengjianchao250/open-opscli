"""仅用于本机调试的身份适配层，无需配置数据库接入应用。"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from server.quota_admin.auth import Principal


def enable_local_gateway(app: FastAPI) -> None:
    """仅对真实回环连接注入本地身份；调用方必须关闭代理头且绑定 127.0.0.1。"""

    @app.middleware("http")
    async def gateway(request: Request, call_next):
        # 同时检查连接地址与 Host，避免把本地调试入口变为可外部使用的代理。
        if (request.client is None or request.client.host not in {"127.0.0.1", "::1"}
                or request.url.hostname not in {"127.0.0.1", "localhost", "::1"}):
            return JSONResponse({"error": {"code": "local_only", "message": "仅允许本机访问"}}, status_code=403)
        request.state.local_principal = Principal("local-debug")
        return await call_next(request)
