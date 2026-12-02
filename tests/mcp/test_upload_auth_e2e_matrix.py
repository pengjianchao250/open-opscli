"""MCP 上传鉴权与自愈机制本地端到端（E2E）矩阵测试。

通过真实本地 ThreadingHTTPServer 模拟 OPS 后端 4 个关键端点：
- POST /api/v1/cli/device/code
- POST /api/v1/mcp/auth/login
- POST /api/v1/auth/cli-token
- POST /api/v1/file/upload

全链路走真实 CredentialStore（AES-256-GCM 磁盘存储）、真实 McpCredentialCache、
真实 DeviceFlow / auth_mcp_login / AuthClient / TokenManager 与 FileUploadClient。
仅对外部第三方数据源（Keepa / SerpApi / Canopy / Scrape.do / Sif / ASIN Data / Rufus）
做最小化返回桩，不 mock 任何 OPS 认证或文件上传逻辑。
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from opscli.auth import AuthClient
from opscli.auth.storage.credential_store import CredentialStore
from opscli.keepa.domain.models import KeepaExportResult
from opscli.mcp.context import mcp_request_ctx
from opscli.mcp.credential_cache import _mcp_credential_caches
from opscli.mcp.tools import amazon_rufus as amazon_rufus_tools
from opscli.mcp.tools import asin_data as asin_data_tools
from opscli.mcp.tools import beta as beta_tools
from opscli.mcp.tools import google_trends as google_trends_tools
from opscli.mcp.tools import keepa as keepa_tools
from opscli.mcp.tools import scrape_do as scrape_do_tools
from opscli.mcp.tools import sif as sif_tools
from opscli.shared.file_uploads import FileUploadBusinessError, FileUploadClient, FileUploadHttpError


def _make_jwt(sub: str = "user-1", exp_offset_seconds: int = 7200) -> str:
    """构造可被 _decode_jwt_payload 正确解码的测试 JWT（非真实签名）。"""
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
    payload_bytes = json.dumps({"sub": sub, "exp": int(time.time()) + exp_offset_seconds}).encode("utf-8")
    payload = base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii")
    return f"{header}.{payload}.sig"


@dataclass
class MockOpsState:
    """本地 Mock OPS Server 共享状态与请求统计。"""

    valid_sessions: dict[str, str] = field(default_factory=dict)
    valid_jwts: dict[str, str] = field(default_factory=dict)
    login_failures_remaining: int = 0
    login_status_code: int = 500
    login_issues_jwt: bool = False
    upload_force_results: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    upload_auth_reject_mode: str = "business_407"
    requests: list[dict[str, Any]] = field(default_factory=list)
    uploaded_files: list[dict[str, Any]] = field(default_factory=list)
    seq: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def next_seq(self) -> int:
        with self.lock:
            self.seq += 1
            return self.seq

    def count_path(self, path: str) -> int:
        with self.lock:
            return sum(1 for req in self.requests if req["path"] == path)

    def records_for(self, path: str) -> list[dict[str, Any]]:
        with self.lock:
            return [req for req in self.requests if req["path"] == path]


def _build_handler(state: MockOpsState):
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            return self.rfile.read(length) if length > 0 else b""

        def _parse_cookies(self) -> dict[str, str]:
            raw = self.headers.get("Cookie") or ""
            cookies: dict[str, str] = {}
            for chunk in raw.split(";"):
                if "=" in chunk:
                    k, v = chunk.split("=", 1)
                    cookies[k.strip()] = v.strip()
            return cookies

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            raw_body = self._read_body()
            api_key = self.headers.get("X-MCP-API-Key")
            auth_header = self.headers.get("Authorization")
            cookies = self._parse_cookies()

            with state.lock:
                state.requests.append(
                    {
                        "path": path,
                        "api_key": api_key,
                        "authorization": auth_header,
                        "cookies": cookies,
                        "body_size": len(raw_body),
                    }
                )

            if path == "/api/v1/cli/device/code":
                seq = state.next_seq()
                self._send_json(
                    200,
                    {
                        "device_code": f"dev-{seq}",
                        "user_code": f"USR-{seq:04d}",
                        "verification_url": "https://ops.local/device",
                        "expires_in": 300,
                    },
                )
                return

            if path == "/api/v1/mcp/auth/login":
                with state.lock:
                    if state.login_failures_remaining > 0:
                        state.login_failures_remaining -= 1
                        fail_code = state.login_status_code
                        fail_body = {"error": "auth_unavailable", "message": "OPS 登录服务异常"}
                        should_fail = True
                    else:
                        should_fail = False
                if should_fail:
                    self._send_json(fail_code, fail_body)
                    return

                if not api_key:
                    self._send_json(401, {"error": "missing_api_key", "message": "缺少 X-MCP-API-Key"})
                    return

                seq = state.next_seq()
                email = f"{api_key}@example.com"
                session_id = f"sess-{api_key}-{seq}"
                resp_payload: dict[str, Any] = {
                    "status": "authorized",
                    "session_id": session_id,
                    "email": email,
                    "expires_at": "2099-01-01T00:00:00+00:00",
                }
                with state.lock:
                    state.valid_sessions[session_id] = email
                    if state.login_issues_jwt:
                        issued_jwt = _make_jwt(sub=email)
                        state.valid_jwts[issued_jwt] = email
                        resp_payload["jwt"] = issued_jwt
                        resp_payload["expires_in"] = 7200
                self._send_json(200, resp_payload)
                return

            if path == "/api/v1/auth/cli-token":
                body = json.loads(raw_body.decode("utf-8") or "{}")
                session_id = body.get("session_id")
                with state.lock:
                    email = state.valid_sessions.get(str(session_id))
                if not email:
                    self._send_json(
                        401,
                        {
                            "error": "session_invalid",
                            "message": "session 已过期或无效，请重新运行: ops-aukeys-auth login",
                        },
                    )
                    return
                issued_jwt = _make_jwt(sub=email)
                with state.lock:
                    state.valid_jwts[issued_jwt] = email
                self._send_json(200, {"jwt": issued_jwt, "expires_in": 7200})
                return

            if path == "/api/v1/file/upload":
                # 优先弹出注入的故障（例如瞬时 502 或业务 422）
                forced: tuple[int, dict[str, Any]] | None = None
                with state.lock:
                    if state.upload_force_results:
                        forced = state.upload_force_results.pop(0)
                if forced is not None:
                    self._send_json(forced[0], forced[1])
                    return

                bearer_jwt = ""
                if auth_header and auth_header.lower().startswith("bearer "):
                    bearer_jwt = auth_header[7:].strip()

                cookie_session = cookies.get("polarisUserToken")
                with state.lock:
                    jwt_owner = state.valid_jwts.get(bearer_jwt)
                    session_ok = cookie_session is None or cookie_session in state.valid_sessions
                    reject_mode = state.upload_auth_reject_mode

                if not jwt_owner or not session_ok:
                    if reject_mode == "http_401":
                        self._send_json(401, {"code": 401, "msg": "令牌无效或已登出", "data": []})
                    else:
                        self._send_json(200, {"code": 407, "msg": "您已登出", "data": []})
                    return

                # 验证 multipart body 确实包含非空文件内容
                assert len(raw_body) > 32
                seq = state.next_seq()
                file_url = f"https://oss.local/e2e/file-{seq}"
                with state.lock:
                    state.uploaded_files.append(
                        {
                            "seq": seq,
                            "owner": jwt_owner,
                            "url": file_url,
                            "body_bytes": len(raw_body),
                            "raw_text": raw_body.decode("utf-8", errors="ignore"),
                        }
                    )
                self._send_json(
                    200,
                    {
                        "code": 201,
                        "msg": "文件上传成功",
                        "data": {"file_url": file_url},
                    },
                )
                return

            self._send_json(404, {"error": "not_found", "path": path})

    return _Handler


@pytest.fixture()
def mock_ops_env(monkeypatch, tmp_path: Path):
    """启动本地 HTTP Mock OPS Server，并完全隔离 CONFIG_DIR 与内存缓存。"""
    state = MockOpsState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    ops_api_url = f"http://127.0.0.1:{port}/api"
    ops_root_url = f"http://127.0.0.1:{port}"
    isolated_config_dir = tmp_path / "opscli_config"
    isolated_config_dir.mkdir(parents=True, exist_ok=True)

    # 清除缓存，避免跨用例复用 CredentialCache 实例
    _mcp_credential_caches.clear()

    # 全面隔离 CONFIG_DIR 与 OPS_URL / BUILTIN_SYSTEMS
    import opscli.auth as auth_pkg
    import opscli.config as config_pkg
    from opscli.mcp.tools import helpers as mcp_helpers
    import opscli.shared.file_uploads as file_uploads_mod

    monkeypatch.setattr(config_pkg, "CONFIG_DIR", isolated_config_dir)
    monkeypatch.setattr(auth_pkg, "OPS_URL", ops_api_url)
    monkeypatch.setattr(file_uploads_mod, "OPS_URL", ops_api_url)
    monkeypatch.setattr(
        auth_pkg,
        "BUILTIN_SYSTEMS",
        [
            {
                "alias": "ops",
                "system_key": "ops",
                "name": "运营系统",
                "url": ops_root_url,
                "token_endpoint": "/api/v1/auth/cli-token",
                "source": "builtin",
            }
        ],
    )
    monkeypatch.delenv("OPSCLI_FILE_UPLOAD_ENDPOINT", raising=False)
    monkeypatch.setenv("OPSCLI_FILE_UPLOAD_RETRIES", "1")
    monkeypatch.setattr(file_uploads_mod.time, "sleep", lambda _: None)

    # 验证辅助：根据当前 MCP API Key 计算真实隔离 CredentialStore 目录
    def isolated_store_for(api_key: str, agent_name: str | None = None) -> CredentialStore:
        from opscli.mcp.key_based_storage import get_credential_dir_for_key

        cred_dir = get_credential_dir_for_key(
            api_key,
            isolated_config_dir / "credentials_by_key",
            agent_name=agent_name,
        )
        return CredentialStore(base_dir=cred_dir)

    yield SimpleNamespace(
        state=state,
        ops_api_url=ops_api_url,
        ops_root_url=ops_root_url,
        config_dir=isolated_config_dir,
        isolated_store_for=isolated_store_for,
        mcp_helpers=mcp_helpers,
    )

    _mcp_credential_caches.clear()
    server.shutdown()
    server.server_close()


def _install_keepa_stub(monkeypatch, tmp_path: Path) -> None:
    """为 Keepa 挂载最小外部 API 桩（不触碰 FileUploadClient）。"""
    import opscli.keepa.services.api_manager as keepa_mgr_mod

    class StubKeepaClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def token_status(self):
            return {"tokensLeft": 200, "refillIn": 1000, "refillRate": 10}

        async def get_json(self, endpoint, params):
            return {
                "tokensLeft": 199,
                "products": [
                    {
                        "asin": params.get("asin") or "B0CBQCQJVG",
                        "title": "E2E Keepa Test Product",
                        "brand": "Aukey",
                        "csv": [[1000, 10499]],
                    }
                ],
            }

    monkeypatch.setenv("OPSCLI_KEEPA_API_KEY", "dummy-keepa-key")
    monkeypatch.setenv("OPSCLI_KEEPA_OUTPUT_DIR", str(tmp_path / "keepa_runs"))
    monkeypatch.setattr(keepa_mgr_mod, "KeepaApiClient", StubKeepaClient)


def _run(coro):
    return asyncio.run(coro)


# ==============================================================================
# 维度 A：核心认证与故障恢复矩阵
# ==============================================================================


def test_e2e_a1_cold_start_no_session_auto_login_and_upload(mock_ops_env, monkeypatch, tmp_path):
    """A1：隔离目录为空时，keepa_run 自动完成 MCP 登录、换取 JWT 并上传 JSON 文件。"""
    _install_keepa_stub(monkeypatch, tmp_path)

    token = mcp_request_ctx.set({"api_key": "e2e-user-a1", "auth_mode": "remote", "email": "e2e-user-a1@example.com"})
    try:
        res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG", "history": True, "days": 30},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert not any(w["stage"] == "file_upload" for w in res["data"]["warnings"])

    state = mock_ops_env.state
    assert state.count_path("/api/v1/cli/device/code") == 1
    assert state.count_path("/api/v1/mcp/auth/login") == 1
    assert state.count_path("/api/v1/auth/cli-token") == 1
    assert state.count_path("/api/v1/file/upload") == 1
    assert "B0CBQCQJVG" in state.uploaded_files[0]["raw_text"]


def test_e2e_a2_reproduce_prod_stale_session_401_auto_heals(mock_ops_env, monkeypatch, tmp_path):
    """A2：精确复现 12-02 线上 09:09 故障（隔离目录有失效 session_id 且无 JWT）。

    真实触发 /api/v1/auth/cli-token 返回 HTTP 401，随后自动清旧重登并上传成功。
    """
    _install_keepa_stub(monkeypatch, tmp_path)
    store = mock_ops_env.isolated_store_for("e2e-user-a2")
    store.save_session("stale-session-0909", "e2e-user-a2@example.com", "2099-01-01T00:00:00+00:00")

    token = mcp_request_ctx.set({"api_key": "e2e-user-a2", "auth_mode": "remote", "email": "e2e-user-a2@example.com"})
    try:
        res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG", "history": True, "offers": 20, "days": 30},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert not any(w["stage"] == "file_upload" for w in res["data"]["warnings"])

    state = mock_ops_env.state
    # 第 1 次 cli-token 用 stale-session-0909 返回 401，重登后第 2 次 cli-token 返回 200
    assert state.count_path("/api/v1/auth/cli-token") == 2
    assert state.count_path("/api/v1/mcp/auth/login") == 1
    assert state.count_path("/api/v1/file/upload") == 1
    assert store.load()["session_id"] != "stale-session-0909"


def test_e2e_a3_revoked_jwt_business_407_self_heals_across_thread(mock_ops_env, monkeypatch, tmp_path):
    """A3：本地缓存 JWT 未过期但服务端已吊销，上传返 code=407，自动跨线程强刷重登重传。"""
    _install_keepa_stub(monkeypatch, tmp_path)
    store = mock_ops_env.isolated_store_for("e2e-user-a3")
    store.save_session("revoked-sess", "e2e-user-a3@example.com", "2099-01-01T00:00:00+00:00")
    store.save_token("ops", _make_jwt("e2e-user-a3@example.com", 7200), 7200)
    mock_ops_env.state.upload_auth_reject_mode = "business_407"

    token = mcp_request_ctx.set({"api_key": "e2e-user-a3", "auth_mode": "remote", "email": "e2e-user-a3@example.com"})
    try:
        res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert not any(w["stage"] == "file_upload" for w in res["data"]["warnings"])

    state = mock_ops_env.state
    # 首次上传被 407 拒绝 -> 触发 force_relogin 重登 -> 换新 JWT -> 第二次上传成功
    assert state.count_path("/api/v1/file/upload") == 2
    assert state.count_path("/api/v1/mcp/auth/login") == 1
    assert state.count_path("/api/v1/auth/cli-token") == 1


def test_e2e_a4_revoked_jwt_http_401_self_heals(mock_ops_env, monkeypatch, tmp_path):
    """A4：上传接口返回 HTTP 401 时同样自动强刷重登并重传成功。"""
    _install_keepa_stub(monkeypatch, tmp_path)
    store = mock_ops_env.isolated_store_for("e2e-user-a4")
    store.save_session("revoked-sess-401", "e2e-user-a4@example.com", "2099-01-01T00:00:00+00:00")
    store.save_token("ops", _make_jwt("e2e-user-a4@example.com", 7200), 7200)
    mock_ops_env.state.upload_auth_reject_mode = "http_401"

    token = mcp_request_ctx.set({"api_key": "e2e-user-a4", "auth_mode": "remote", "email": "e2e-user-a4@example.com"})
    try:
        res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 2
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1


def test_e2e_a5_direct_file_upload_client_heals_token_fetch_401(mock_ops_env, tmp_path):
    """A5：直接调用 FileUploadClient.upload() 携带陈旧 session_id 遇换票 401 时自愈成功。"""
    sample = tmp_path / "direct.json"
    sample.write_text('{"direct": true}', encoding="utf-8")
    store = mock_ops_env.isolated_store_for("e2e-user-a5")
    store.save_session("stale-direct-sid", "e2e-user-a5@example.com", "2099-01-01T00:00:00+00:00")

    token = mcp_request_ctx.set({"api_key": "e2e-user-a5", "auth_mode": "remote", "email": "e2e-user-a5@example.com"})
    try:
        upload = FileUploadClient(
            auth_client=AuthClient(base_dir=store.base_dir),
            session_id="stale-direct-sid",
        ).upload(sample, purpose="keepa_export")
    finally:
        mcp_request_ctx.reset(token)

    assert upload.url.startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/auth/cli-token") == 2
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1


def test_e2e_a6_business_422_does_not_reauth_and_keeps_result_with_log(mock_ops_env, monkeypatch, tmp_path, caplog):
    """A6：非认证错误（code=422）不触发重登、不阻断采集，并输出脱敏服务端日志。"""
    _install_keepa_stub(monkeypatch, tmp_path)
    mock_ops_env.state.upload_force_results.append((200, {"code": 422, "msg": "不支持的文件类型: json"}))

    token = mcp_request_ctx.set({"api_key": "e2e-user-a6", "auth_mode": "remote", "email": "e2e-user-a6@example.com"})
    try:
        with caplog.at_level(logging.WARNING):
            res = _run(
                keepa_tools.keepa_run(
                    scenario="product",
                    site="US",
                    params={"asin": "B0CBQCQJVG"},
                    export_format="json",
                    job_id="e2e-422-job",
                )
            )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"] is None
    assert res["data"]["export"]["json_data"][0]["asin"] == "B0CBQCQJVG"
    assert any(w["stage"] == "file_upload" for w in res["data"]["warnings"])
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1

    result_json = json.loads((tmp_path / "keepa_runs" / "e2e-422-job" / "result.json").read_text(encoding="utf-8"))
    upload_warning = next(w for w in result_json["warnings"] if w["stage"] == "file_upload")
    assert upload_warning["error"]["business_code"] == 422
    assert "[KEEPA-UPLOAD] file_upload_failed" in caplog.text


def test_e2e_a7_auth_backend_down_and_persistent_401_no_infinite_loop(mock_ops_env, monkeypatch, tmp_path):
    """A7：认证后端宕机（500）及强刷后持续 401 时，不死循环且保留主采集结果。"""
    _install_keepa_stub(monkeypatch, tmp_path)

    # 场景 1：/v1/mcp/auth/login 连续 500
    mock_ops_env.state.login_failures_remaining = 5
    token = mcp_request_ctx.set({"api_key": "e2e-user-a7a", "auth_mode": "remote", "email": "e2e-user-a7a@example.com"})
    try:
        res1 = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res1["success"] is True
    assert res1["data"]["row_count"] == 1
    assert res1["data"]["export"]["url"] is None
    assert res1["data"]["export"]["json_data"][0]["asin"] == "B0CBQCQJVG"
    assert any(w["stage"] == "file_upload" for w in res1["data"]["warnings"])

    # 场景 2：强刷重登后，上传接口仍持续 401 -> 最多只重登 1 次并上传 2 次
    mock_ops_env.state.requests.clear()
    mock_ops_env.state.login_failures_remaining = 0
    mock_ops_env.state.upload_force_results.extend(
        [
            (401, {"code": 401, "msg": "persistent 401 - 1"}),
            (401, {"code": 401, "msg": "persistent 401 - 2"}),
            (200, {"code": 201, "data": {"file_url": "https://oss.local/should-not-reach"}}),
        ]
    )
    store = mock_ops_env.isolated_store_for("e2e-user-a7b")
    store.save_session("sid-a7b", "e2e-user-a7b@example.com", "2099-01-01T00:00:00+00:00")
    store.save_token("ops", _make_jwt("e2e-user-a7b@example.com", 7200), 7200)
    mock_ops_env.state.valid_sessions["sid-a7b"] = "e2e-user-a7b@example.com"

    token = mcp_request_ctx.set({"api_key": "e2e-user-a7b", "auth_mode": "remote", "email": "e2e-user-a7b@example.com"})
    try:
        res2 = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res2["success"] is True
    assert res2["data"]["export"]["url"] is None
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 2


def test_e2e_a8_gateway_502_then_407_compound_recovery(mock_ops_env, monkeypatch, tmp_path):
    """A8：上传先遇网关 502（内置重试）后遇 407（触发重登自愈），最终上传成功。"""
    _install_keepa_stub(monkeypatch, tmp_path)
    store = mock_ops_env.isolated_store_for("e2e-user-a8")
    store.save_session("stale-a8", "e2e-user-a8@example.com", "2099-01-01T00:00:00+00:00")
    store.save_token("ops", _make_jwt("e2e-user-a8@example.com", 7200), 7200)
    # 第 1 次 502（由 _post_with_retry 重试）-> 第 2 次到达真实鉴权逻辑返回 407 -> 重登 -> 第 3 次成功
    mock_ops_env.state.upload_force_results.append((502, {"message": "bad gateway"}))

    token = mcp_request_ctx.set({"api_key": "e2e-user-a8", "auth_mode": "remote", "email": "e2e-user-a8@example.com"})
    try:
        res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 3
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1


def test_e2e_a9_modes_rest_stdio_and_login_with_jwt(mock_ops_env, monkeypatch, tmp_path):
    """A9：覆盖 REST API 模式（0 次 OPS）、stdio 本地凭证模式与登录直接下发 JWT 场景。"""
    _install_keepa_stub(monkeypatch, tmp_path)

    # 1) REST API 模式：upload_export=False，不发任何 OPS 请求
    mode_tok = keepa_tools._KEEPA_API_MODE.set(True)
    try:
        rest_res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
            )
        )
    finally:
        keepa_tools._KEEPA_API_MODE.reset(mode_tok)

    assert rest_res["success"] is True
    assert len(mock_ops_env.state.requests) == 0

    # 2) stdio 模式（无 X-MCP-API-Key）：走本地默认 CredentialStore，不调用 mcp/auth/login
    default_store = CredentialStore(base_dir=mock_ops_env.config_dir)
    default_store.save_session("stdio-sess", "stdio@example.com", "2099-01-01T00:00:00+00:00")
    mock_ops_env.state.valid_sessions["stdio-sess"] = "stdio@example.com"

    stdio_res = _run(
        keepa_tools.keepa_run(
            scenario="product",
            site="US",
            params={"asin": "B0CBQCQJVG"},
            export_format="json",
        )
    )
    assert stdio_res["success"] is True
    assert stdio_res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 0
    assert mock_ops_env.state.count_path("/api/v1/auth/cli-token") == 1

    # 3) 新版后端在 /v1/mcp/auth/login 直接下发 JWT：无需再调 /api/v1/auth/cli-token，且响应不泄漏 JWT 明文
    mock_ops_env.state.requests.clear()
    mock_ops_env.state.login_issues_jwt = True
    token = mcp_request_ctx.set({"api_key": "e2e-user-a9-jwt", "auth_mode": "remote", "email": "e2e-user-a9-jwt@example.com"})
    try:
        new_be_res = _run(
            keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert new_be_res["success"] is True
    assert new_be_res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/auth/cli-token") == 0
    assert "eyJ" not in json.dumps(new_be_res)


# ==============================================================================
# 维度 B：全部 7 个上传型 MCP 工具全链路 E2E（在陈旧 Session 401 场景下跑通自愈上传）
# ==============================================================================


def _seed_stale_session(mock_ops_env, api_key: str, *, agent_name: str | None = None) -> None:
    store = mock_ops_env.isolated_store_for(api_key, agent_name=agent_name)
    store.save_session(f"stale-{api_key}", f"{api_key}@example.com", "2099-01-01T00:00:00+00:00")


def test_e2e_b1_keepa_json_and_xlsx_stale_session_heals(mock_ops_env, monkeypatch, tmp_path):
    """B1：keepa_run 的 json 与 xls 双格式在陈旧 Session 401 后均自愈上传成功。"""
    _install_keepa_stub(monkeypatch, tmp_path)
    _seed_stale_session(mock_ops_env, "e2e-b1")

    token = mcp_request_ctx.set({"api_key": "e2e-b1", "auth_mode": "remote", "email": "e2e-b1@example.com"})
    try:
        res_json = _run(keepa_tools.keepa_run(scenario="product", site="US", params={"asin": "B0CBQCQJVG"}, export_format="json"))
        res_xls = _run(keepa_tools.keepa_run(scenario="product", site="US", params={"asin": "B0CBQCQJVG"}, export_format="xls"))
    finally:
        mcp_request_ctx.reset(token)

    assert res_json["success"] is True and res_json["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert res_xls["success"] is True and res_xls["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 2
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1


def test_e2e_b2_google_trends_stale_session_heals(mock_ops_env, monkeypatch, tmp_path):
    """B2：google_trends_run 在陈旧 Session 401 后自动重登换票并上传成功。"""
    import opscli.google_trends.services.api_manager as gt_mgr_mod

    class StubSerpClient:
        def run(self, scenario, params):
            return {
                "interest_over_time": {
                    "timeline_data": [{"date": "2026-12-01", "values": [{"query": "lamp", "extracted_value": 88}]}]
                }
            }

        def close(self):
            return None

    monkeypatch.setattr(gt_mgr_mod, "SerpApiGoogleTrendsClient", StubSerpClient)
    _seed_stale_session(mock_ops_env, "e2e-b2")

    token = mcp_request_ctx.set({"api_key": "e2e-b2", "auth_mode": "remote", "email": "e2e-b2@example.com"})
    try:
        res = _run(
            google_trends_tools.google_trends_run(
                scenario="trends",
                params={"q": "lamp"},
                geo="US",
                export_format="json",
                output_dir=str(tmp_path / "gt_runs"),
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert not any(w["stage"] == "file_upload" for w in res["data"]["warnings"])
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1


def test_e2e_b3_beta_canopy_stale_session_heals(mock_ops_env, monkeypatch, tmp_path):
    """B3：beta_canopy_run 在陈旧 Session 401 后自动重登换票并上传 XLSX 成功。"""
    import opscli.beta.canopy.services.api_manager as canopy_mgr_mod

    async def fake_request_canopy_api(**kwargs):
        return {
            "data": {
                "amazonProduct": {
                    "asin": "B0CBQCQJVG",
                    "title": "Canopy E2E Product",
                    "brand": "Aukey",
                }
            }
        }

    monkeypatch.setattr(
        beta_tools,
        "_resolve_api_key",
        lambda **kwargs: (
            "dummy-canopy-key",
            SimpleNamespace(account_id=1, account_name="canopy-1", secret_version=1),
            SimpleNamespace(report_success=lambda *a, **k: None, report_failure=lambda *a, **k: None),
        ),
    )
    monkeypatch.setattr(canopy_mgr_mod, "request_canopy_api", fake_request_canopy_api)
    _seed_stale_session(mock_ops_env, "e2e-b3")

    token = mcp_request_ctx.set({"api_key": "e2e-b3", "auth_mode": "remote", "email": "e2e-b3@example.com"})
    try:
        res = _run(
            beta_tools.beta_canopy_run(
                scenario="product",
                params={"asin": "B0CBQCQJVG"},
                domain="US",
                output_dir=str(tmp_path / "beta_runs"),
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert not any(w["stage"] == "file_upload" for w in res["data"]["warnings"])
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1


def test_e2e_b4_scrape_do_stale_session_heals(mock_ops_env, monkeypatch, tmp_path):
    """B4：scrape_do_run 在陈旧 Session 401 后自动重登换票并上传 XLSX 成功。"""
    import opscli.scrape_do.services.api_manager as scrape_mgr_mod
    from opscli.scrape_do.domain.models import ScrapeDoCredential

    class StubCredentialProvider:
        def get_default(self, *, refresh: bool = False, exclude_account_ids=None):
            return ScrapeDoCredential(
                name="scrape-e2e",
                token="dummy-scrape-token",
                source="test",
                account_id=1,
            )

        def report_success(self, credential, billing):
            return None

    class StubScrapeDoClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get_json(self, endpoint, params):
            return SimpleNamespace(
                payload={"asin": "B0CBQCQJVG", "title": "ScrapeDo E2E Product"},
                safe_url="https://api.scrape.do/amazon/pdp",
                billing={"credits_used": 1},
            )

    monkeypatch.setattr(scrape_mgr_mod, "ScrapeDoCredentialProvider", StubCredentialProvider)
    monkeypatch.setattr(scrape_mgr_mod, "ScrapeDoApiClient", StubScrapeDoClient)
    _seed_stale_session(mock_ops_env, "e2e-b4")

    token = mcp_request_ctx.set({"api_key": "e2e-b4", "auth_mode": "remote", "email": "e2e-b4@example.com"})
    try:
        res = _run(
            scrape_do_tools.scrape_do_run(
                scenario="amazon-pdp",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                output_dir=str(tmp_path / "scrape_do_runs"),
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert not any(w["stage"] == "file_upload" for w in res["data"]["warnings"])
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1


def test_e2e_b5_sif_run_stale_session_heals(mock_ops_env, monkeypatch, tmp_path):
    """B5：sif_run 在陈旧 Session 401 后自动重登换票并上传 XLSX 成功。"""
    import opscli.sif.services.manager as sif_mgr_mod
    from opscli.sif.domain.models import SifExportResult, SifRunResult

    class StubSifAccountProvider:
        def __init__(self, *args, **kwargs):
            pass

        def get_default(self):
            return SimpleNamespace(
                account_id=1,
                account_name="sif-e2e",
                username="sif-user",
                password="sif-password",
                to_public_dict=lambda: {"account_id": 1, "account_name": "sif-e2e"},
            )

    class StubSifSalesProvider:
        def run(self, request, *, default_output_dir):
            out_dir = tmp_path / "sif_runs" / "sif-job-1"
            out_dir.mkdir(parents=True, exist_ok=True)
            xlsx_path = out_dir / "sales.xlsx"
            xlsx_path.write_bytes(b"PK\x03\x04dummy-xlsx-content")
            return SifRunResult(
                job_id="sif-job-1",
                feature="查销量",
                provider="sif",
                site="US",
                asin="B0CBQCQJVG",
                root_dir=str(out_dir),
                params_path=str(out_dir / "params.json"),
                raw_path=str(out_dir / "raw.json"),
                result_path=str(out_dir / "result.json"),
                exports={
                    "primary": SifExportResult(
                        path=str(xlsx_path),
                        filename="sales.xlsx",
                        url="",
                        format="xlsx",
                        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
                summary={"row_count": 1},
                warnings=[],
            )

    monkeypatch.setattr(sif_mgr_mod, "SifAccountProvider", StubSifAccountProvider)
    monkeypatch.setattr(sif_mgr_mod, "SifSalesProvider", StubSifSalesProvider)
    _seed_stale_session(mock_ops_env, "e2e-b5")

    token = mcp_request_ctx.set({"api_key": "e2e-b5", "auth_mode": "remote", "email": "e2e-b5@example.com"})
    try:
        res = _run(
            sif_tools.sif_run(
                feature="查销量",
                asin="B0CBQCQJVG",
                site="US",
                output_dir=str(tmp_path / "sif_runs"),
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res["success"] is True
    assert res["data"]["exports"]["primary"]["url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1


def test_e2e_b6_asin_data_live_and_category_top_stale_session_heal(mock_ops_env, monkeypatch, tmp_path):
    """B6：asin_data_live_data 与 asin_data_category_top 在陈旧 Session 401 后均自愈上传成功。"""
    import opscli.asin_data.services.category_top as cat_top_mod
    import opscli.asin_data.services.collector as collector_mod
    import opscli.asin_data.services.live_data as live_data_mod

    live_dir = tmp_path / "asin_live"
    live_dir.mkdir(parents=True, exist_ok=True)
    live_xlsx = live_dir / "basic.xlsx"
    live_xlsx.write_bytes(b"PK\x03\x04live-xlsx")

    class StubCollector:
        def __init__(self, *args, **kwargs):
            pass

        def collect(self, **kwargs):
            return {
                "output_dir": str(live_dir),
                "manifest": {"run_id": "live-run-1"},
                "files": {"basic": str(live_xlsx)},
            }

    monkeypatch.setattr(collector_mod, "AsinDataCollector", StubCollector)
    nested_split_files = {
        "B0CBQCQJVG": {
            "basic": {
                "asin": "B0CBQCQJVG",
                "file_key": "basic",
                "file_path": str(live_xlsx),
            }
        }
    }
    monkeypatch.setattr(live_data_mod, "collect_live_split_file_paths", lambda result, file_keys=None: nested_split_files)
    monkeypatch.setattr(live_data_mod, "load_live_split_files", lambda result, file_keys=None: nested_split_files)
    monkeypatch.setattr(live_data_mod, "load_frontend_data", lambda out_dir: {})

    _seed_stale_session(mock_ops_env, "e2e-b6a")
    token = mcp_request_ctx.set({"api_key": "e2e-b6a", "auth_mode": "remote", "email": "e2e-b6a@example.com"})
    try:
        res_live = _run(
            asin_data_tools.asin_data_live_data(
                asin="B0CBQCQJVG",
                site="US",
                output_dir=str(live_dir),
                upload_xlsx=True,
                return_mode="url_only",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res_live["success"] is True
    assert res_live["data"]["split_file_urls"]["B0CBQCQJVG"]["basic"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1

    # asin_data_category_top
    class StubTopClient:
        def __init__(self, *args, **kwargs):
            pass

        def fetch(self, **kwargs):
            return {"rows": [{"asin": "B0CBQCQJVG", "site": "US"}]}

    monkeypatch.setattr(cat_top_mod, "AsinCategoryTopClient", StubTopClient)
    monkeypatch.setattr(cat_top_mod, "write_category_top_workbook", lambda path, resp: path.parent.mkdir(parents=True, exist_ok=True) or path.write_bytes(b"PK\x03\x04top-xlsx"))

    _seed_stale_session(mock_ops_env, "e2e-b6b")
    token = mcp_request_ctx.set({"api_key": "e2e-b6b", "auth_mode": "remote", "email": "e2e-b6b@example.com"})
    try:
        res_top = _run(
            asin_data_tools.asin_data_category_top(
                category="Electronics",
                site="US",
                enrich=False,
                upload=True,
                output_dir=str(tmp_path / "asin_top"),
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert res_top["success"] is True
    assert res_top["data"]["summary"]["file_url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 2
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 2


def test_e2e_b7_amazon_rufus_get_heals_in_worker_and_consent_skips_auth(mock_ops_env, monkeypatch):
    """B7：amazon_rufus_get 在工作线程同步自愈并上传报告；非上传工具不发 OPS 请求。"""
    import opscli.amazon_rufus.services.mcp_manager as rufus_mgr_mod

    class StubRufusManager:
        def __init__(self, *args, **kwargs):
            pass

        def get_backend(self, **kwargs):
            return {
                "asin": "B0CBQCQJVG",
                "country": "US",
                "page_url": "https://www.amazon.com/dp/B0CBQCQJVG",
                "question_count": 1,
                "questions": ["适合户外使用吗？"],
                "answers": [
                    {
                        "question": "适合户外使用吗？",
                        "text": "支持户外场景，具备便携供电能力。",
                        "isSuccess": True,
                        "summaryText": "支持户外使用",
                    }
                ],
            }

    monkeypatch.setattr(rufus_mgr_mod, "RufusManager", StubRufusManager)
    monkeypatch.setattr(rufus_mgr_mod, "_is_remote_mcp_request", lambda: True)
    _seed_stale_session(mock_ops_env, "e2e-b7")

    token = mcp_request_ctx.set({"api_key": "e2e-b7", "auth_mode": "remote", "email": "e2e-b7@example.com"})
    try:
        consent_res = _run(amazon_rufus_tools.amazon_rufus_remote_consent_status("US"))
        assert consent_res["success"] is True
        assert len(mock_ops_env.state.requests) == 0

        rufus_res = _run(
            amazon_rufus_tools.amazon_rufus_get(
                asin="B0CBQCQJVG",
                country="US",
                question="适合户外使用吗？",
            )
        )
    finally:
        mcp_request_ctx.reset(token)

    assert rufus_res["success"] is True
    assert rufus_res["data"]["report_url"].startswith("https://oss.local/e2e/file-")
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 1


# ==============================================================================
# 维度 C：并发与多用户隔离 E2E
# ==============================================================================


def test_e2e_c1_concurrent_keepa_runs_single_flight_login(mock_ops_env, monkeypatch, tmp_path):
    """C1：同一用户 3 个并发 keepa_run 遭遇陈旧 Session 401 时，仅登录 1 次且全部上传成功。"""
    _install_keepa_stub(monkeypatch, tmp_path)
    _seed_stale_session(mock_ops_env, "e2e-c1")

    async def run_three():
        return await asyncio.gather(
            keepa_tools.keepa_run(scenario="product", site="US", params={"asin": "B0CBQCQJVG"}, export_format="json", job_id="c1-1"),
            keepa_tools.keepa_run(scenario="product", site="US", params={"asin": "B0CBQCQJVG"}, export_format="json", job_id="c1-2"),
            keepa_tools.keepa_run(scenario="product", site="US", params={"asin": "B0CBQCQJVG"}, export_format="json", job_id="c1-3"),
        )

    token = mcp_request_ctx.set({"api_key": "e2e-c1", "auth_mode": "remote", "email": "e2e-c1@example.com"})
    try:
        results = _run(run_three())
    finally:
        mcp_request_ctx.reset(token)

    assert all(r["success"] is True for r in results)
    assert all(r["data"]["export"]["url"].startswith("https://oss.local/e2e/file-") for r in results)
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 1
    assert mock_ops_env.state.count_path("/api/v1/file/upload") == 3


def test_e2e_c2_multi_user_isolation(mock_ops_env, monkeypatch, tmp_path):
    """C2：不同 X-MCP-API-Key 用户独立登录和上传，各自归属独立账号且不串用。"""
    _install_keepa_stub(monkeypatch, tmp_path)

    async def run_user(api_key: str, job_id: str):
        tok = mcp_request_ctx.set({"api_key": api_key, "auth_mode": "remote", "email": f"{api_key}@example.com"})
        try:
            return await keepa_tools.keepa_run(
                scenario="product",
                site="US",
                params={"asin": "B0CBQCQJVG"},
                export_format="json",
                job_id=job_id,
            )
        finally:
            mcp_request_ctx.reset(tok)

    res_a = _run(run_user("e2e-user-alpha", "c2-alpha"))
    res_b = _run(run_user("e2e-user-beta", "c2-beta"))

    assert res_a["success"] is True and res_b["success"] is True
    assert res_a["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")
    assert res_b["data"]["export"]["url"].startswith("https://oss.local/e2e/file-")

    owners = [f["owner"] for f in mock_ops_env.state.uploaded_files]
    assert owners == ["e2e-user-alpha@example.com", "e2e-user-beta@example.com"]
    assert mock_ops_env.state.count_path("/api/v1/mcp/auth/login") == 2
