"""AppHub 应用与 Git 源码交付所需的 HTTP 客户端。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from opscli.app.domain.constants import APPHUB_API_PREFIX
from opscli.app.domain.exceptions import AppHubHttpError
from opscli.app.domain.models import validate_app_id
from opscli.auth import AuthClient
from opscli.auth.config import get_apphub_url
from opscli.config import __version__


_DIAG_MAX_SECONDS = 30.0
_DIAG_READ_TIMEOUT_SECONDS = 10.0


class AppHubClient:
    """封装应用创建、查询和 Git 凭据所需的 AppHub API。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        auth_client: AuthClient | None = None,
        http_client: httpx.Client | None = None,
        timeout: float = 60.0,
    ) -> None:
        root = base_url or get_apphub_url()
        self.control_plane_url = root.rstrip("/")
        self.api_base_url = f"{self.control_plane_url}{APPHUB_API_PREFIX}"
        self.auth_client = auth_client
        self._owns_client = http_client is None
        self.http = http_client or httpx.Client(timeout=timeout, follow_redirects=False)

    def close(self) -> None:
        if self._owns_client:
            self.http.close()

    def creation_scope(self) -> str:
        """以控制面地址和已登录主体隔离本地创建重试，不保存个人信息。"""
        if self.auth_client is None:
            self.auth_client = AuthClient()
        profile = self.auth_client.get_me()
        data = profile.get("data", profile)
        owner = data.get("id") if isinstance(data, dict) else None
        if isinstance(owner, bool) or not isinstance(owner, (str, int)) or not str(owner).strip():
            raise AppHubHttpError("APPHUB-PROTOCOL", "当前用户响应缺少稳定用户 ID。")
        scope = json.dumps([self.api_base_url, str(owner)], separators=(",", ":"))
        return hashlib.sha256(scope.encode("utf-8")).hexdigest()

    def create_app(self, request_payload: dict[str, Any]) -> dict[str, Any]:
        """创建应用；调用方负责防止结果不明时自动重发。"""
        return self._request_json("POST", "/apps", json=request_payload)

    def get_app(self, app_id: str) -> dict[str, Any]:
        """按大小写敏感的公开 ID 获取唯一应用。"""
        return self._request_json("GET", f"/apps/{_segment(validate_app_id(app_id))}")

    def check_capacity_before_push(self, app_id: str) -> dict[str, Any]:
        """只读已采集快照；超额和数据不可用由 AppHub 返回稳定错误码。"""
        return self._request_json(
            "GET", f"/apps/{_segment(validate_app_id(app_id))}/capacity/push-check"
        )

    def get_deployment_by_commit(self, app_id: str, commit_sha: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
            raise AppHubHttpError("APP-COMMIT-INVALID", "提交 SHA 必须是 40 位小写十六进制。")
        return self._request_json(
            "GET", f"/apps/{_segment(validate_app_id(app_id))}/deployments/by-commit/{commit_sha}"
        )

    def get_complete_build_log(self, app_id: str, deployment_id: str) -> dict[str, Any]:
        return self._request_json(
            "GET",
            f"/apps/{_segment(validate_app_id(app_id))}/deployments/{_segment(deployment_id)}/logs/complete",
        )

    def get_release_diagnosis(self, app_id: str, release_id: int) -> list[dict[str, Any]]:
        """Replay every user-visible event of one release through its existing SSE endpoint."""
        if isinstance(release_id, bool) or not isinstance(release_id, int) or release_id <= 0:
            raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断缺少有效的 release ID。")
        request = self.http.build_request(
            "GET",
            self._url(f"/apps/{_segment(validate_app_id(app_id))}/releases/{release_id}/events?since_seq=0"),
            headers=self._headers(accept="text/event-stream"),
            timeout=_DIAG_READ_TIMEOUT_SECONDS,
        )
        request.headers.pop("Cookie", None)
        response = None
        try:
            response = self.http.send(request, stream=True)
            if response.status_code >= 400:
                response.read()
                self._raise_for_status(response)
            if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
                raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断响应不是事件流。")
            if response.headers.get("X-Apphub-Release-Id") != str(release_id):
                raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断返回的 release ID 不匹配。")

            events: list[dict[str, Any]] = []
            data_lines: list[str] = []
            event_type = ""
            last_seq = 0
            started = time.monotonic()
            for line in response.iter_lines():
                if time.monotonic() - started > _DIAG_MAX_SECONDS:
                    raise AppHubHttpError("UPSTREAM_ERROR", "读取发布诊断超时。")
                if len(line) > 1_048_576:
                    raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断事件行过大。")
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event_type = line[6:].strip()
                    continue
                if line.startswith("data:"):
                    value = line[5:]
                    data_lines.append(value[1:] if value.startswith(" ") else value)
                    continue
                if line:
                    continue
                if event_type == "done":
                    return events
                if data_lines:
                    try:
                        frame = json.loads("\n".join(data_lines))
                    except ValueError as exc:
                        raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断事件数据格式无效。") from exc
                    if not isinstance(frame, dict):
                        raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断事件必须是对象。")
                    seq = frame.get("seq")
                    if isinstance(seq, bool) or not isinstance(seq, int) or seq <= last_seq:
                        raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断事件序号无效。")
                    last_seq = seq
                    if frame.get("level") != "hidden":
                        events.append(frame)
                data_lines = []
                event_type = ""
            raise AppHubHttpError("APPHUB-PROTOCOL", "发布诊断事件流未正常结束。")
        except httpx.HTTPError as exc:
            raise AppHubHttpError("UPSTREAM_ERROR", "读取发布诊断失败。") from exc
        finally:
            if response is not None:
                response.close()

    def list_accessible_apps(self) -> dict[str, Any]:
        return self._request_json("GET", "/accessible-apps")

    def get_git_config(self, app_id: str) -> dict[str, Any]:
        """按公开 ID 获取平台保存的仓库绑定，不从 slug 拼接仓库。"""
        return self._request_json(
            "GET",
            f"/apps/{_segment(validate_app_id(app_id))}/git-config",
        )

    def get_app_env(self, app_id: str) -> dict[str, Any]:
        """读取应用完整的自定义环境变量和只读平台环境变量。"""
        return self._request_json(
            "GET",
            f"/apps/{_segment(validate_app_id(app_id))}/env",
        )

    def update_app_env(self, app_id: str, env: dict[str, str]) -> dict[str, Any]:
        """全量保存应用自定义环境变量；调用方负责保留已有键。"""
        return self._request_json(
            "PUT",
            f"/apps/{_segment(validate_app_id(app_id))}/env",
            json={"env": env},
        )

    def preflight_git_bind(self, app_id: str) -> dict[str, Any]:
        """首次绑定目标 origin 前确认平台仓库为空。"""
        payload = self._request_json(
            "GET", f"/apps/{_segment(validate_app_id(app_id))}/git-bind-preflight"
        )
        if payload.get("repository_empty") is not True:
            raise AppHubHttpError(
                "APPHUB-PROTOCOL",
                "AppHub 返回的 Git 仓库预检结果不合法。",
            )
        return payload

    def issue_git_credential(self, *, rotate: bool) -> dict[str, Any]:
        return self._request_json("POST", "/git/credentials", json={"rotate": rotate})

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """构造无 Cookie 的 Bearer 请求并复用现有 JSON 错误处理。"""
        try:
            request = self.http.build_request(
                method,
                self._url(path),
                headers={**self._headers(has_json="json" in kwargs), **kwargs.pop("headers", {})},
                **kwargs,
            )
            request.headers.pop("Cookie", None)
            response = self.http.send(request)
        except httpx.HTTPError as exc:
            raise AppHubHttpError(
                "UPSTREAM_ERROR",
                "无法连接 AppHub 服务。",
                fix_hint="检查当前 opscli 环境的 apphub_url 配置后重试。",
            ) from exc
        payload = self._json(response)
        data = payload.get("data")
        return data if isinstance(data, dict) else payload

    def _headers(self, *, accept: str = "application/json", has_json: bool = False) -> dict[str, str]:
        """每次请求复用 AuthClient 的 ops JWT 获取与刷新能力。"""
        if self.auth_client is None:
            self.auth_client = AuthClient()
        token = self.auth_client.get_token("ops")
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Opscli-Version": __version__,
        }
        headers["Accept"] = accept
        if has_json:
            headers["Content-Type"] = "application/json"
        return headers

    def _url(self, path: str) -> str:
        return f"{self.api_base_url}{path}"

    def _json(self, response: httpx.Response) -> dict[str, Any]:
        if response.status_code >= 400:
            self._raise_for_status(response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise AppHubHttpError("APPHUB-PROTOCOL", "AppHub 返回了无效 JSON。") from exc
        if not isinstance(payload, dict):
            raise AppHubHttpError("APPHUB-PROTOCOL", "AppHub JSON 响应必须是对象。")
        return payload

    def _raise_for_status(self, response: httpx.Response) -> None:
        payload: dict[str, Any] = {}
        try:
            raw = response.json()
            if isinstance(raw, dict):
                detail = raw.get("detail")
                payload = detail if isinstance(detail, dict) and detail.get("code") else raw
        except ValueError:
            pass
        status = response.status_code
        fix_hint = payload.get("fix_hint") or _status_fix_hint(status)
        raise AppHubHttpError(
            str(payload.get("code") or f"HTTP-{status}"),
            str(payload.get("message") or f"AppHub 请求失败（HTTP {status}）。"),
            fix_hint=fix_hint,
            request_id=payload.get("request_id") or response.headers.get("X-Request-Id"),
            detail=payload.get("detail") if isinstance(payload.get("detail"), dict) else None,
        )


def _segment(value: str) -> str:
    return quote(value, safe="")


def _status_fix_hint(status: int) -> str | None:
    return {
        401: "请先执行 opscli auth login 重新登录。",
        403: "当前账号没有该应用权限，请联系应用 owner。",
        426: "当前 opscli 版本过低，请升级后重试。",
        502: "AppHub 上游暂不可用；请先核对本次操作结果。",
        503: "AppHub 服务暂不可用；写操作请先核对结果。",
    }.get(status)
