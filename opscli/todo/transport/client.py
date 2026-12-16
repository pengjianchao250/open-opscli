"""todo 模块远端 HTTP 客户端。

注意事项：
- 后端 /Todo/* 路由挂在 ops_system_url 根路径（无 /api 前缀），因此使用 get_ops_system_url()；
- 附件上传路由 /api/v1/file/upload 挂在 /api 前缀下，因此基于 get_ops_url() 构造；
- 后端 ApiResponse::created() 与 FileUploadController::upload() 返回业务 code=201，
  本客户端在解析响应时同时放行 200 与 201，并将 403 映射为 TodoPermissionError。
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

import httpx

from opscli.auth import AuthClient, OPS_URL
from opscli.auth.config import get_ops_system_url
from opscli.mcp.context import get_mcp_request_headers
from opscli.shared.http import (
    _with_details,
    describe_non_json_response,
    extract_error_message,
)
from opscli.todo.domain.exceptions import (
    TodoBadJsonError,
    TodoPermissionError,
    TodoRemoteBusinessError,
    TodoRemoteHttpError,
)
from opscli.todo.domain.models import validate_upload_file

# 远端待办成功业务码：普通操作为 200/0，创建与上传返回 201
_SUCCESS_BUSINESS_CODES = (None, 0, 200, 201)


class TodoClient:
    """统一封装待办模块的全部远端 HTTP 请求。"""

    def __init__(
        self,
        auth_client: AuthClient | None = None,
        jwt: str | None = None,
        session_id: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.auth_client = auth_client or AuthClient()
        self.jwt = jwt
        self.session_id = session_id
        self.timeout = timeout
        self.base_url = get_ops_system_url().rstrip("/")
        self.api_base_url = OPS_URL.rstrip("/")

    def _get_auth(self, alias: str = "ops") -> tuple[dict[str, str], dict[str, str]]:
        """构造统一鉴权 Header（含 X-Opscli-Version）与 Cookie。"""
        if self.session_id:
            headers, cookies = self.auth_client.build_request_auth_with_session(
                self.session_id, self.jwt, alias
            )
            headers.update(get_mcp_request_headers())
            return headers, cookies
        headers, cookies = self.auth_client.build_request_auth(alias)
        headers.update(get_mcp_request_headers())
        return headers, cookies

    def _build_upload_url(self) -> str:
        """构造附件上传接口完整 URL（避免重复 /api）。"""
        if self.api_base_url.endswith("/api"):
            return f"{self.api_base_url}/v1/file/upload"
        return f"{self.api_base_url}/api/v1/file/upload"

    @staticmethod
    def _parse_response(response: httpx.Response) -> dict[str, Any]:
        """解析待办远端 JSON 响应，兼容 code=201 并将 403 映射为 TodoPermissionError。"""
        try:
            payload = response.json()
        except Exception as exc:
            diagnosis = describe_non_json_response(response)
            if response.status_code >= 400:
                raise TodoRemoteHttpError(
                    response.status_code,
                    f"远端请求失败，HTTP {response.status_code}（非 JSON 响应；{diagnosis}）",
                ) from exc
            raise TodoBadJsonError(
                f"远端返回了无法解析的 JSON（HTTP {response.status_code}；{diagnosis}）"
            ) from exc

        if response.status_code >= 400:
            message = (extract_error_message(payload) if isinstance(payload, dict) else None) or (
                f"远端请求失败，HTTP {response.status_code}"
            )
            if isinstance(payload, dict):
                message = _with_details(message, payload)
            if response.status_code == 403:
                details = payload.get("error_details") if isinstance(payload, dict) else None
                raise TodoPermissionError(message, details=details)
            raise TodoRemoteHttpError(response.status_code, message)

        if not isinstance(payload, dict):
            raise TodoBadJsonError("远端返回结构不是 JSON 对象")

        business_code = payload.get("code")
        if business_code not in _SUCCESS_BUSINESS_CODES:
            message = _with_details(extract_error_message(payload) or "远端业务执行失败", payload)
            details = payload.get("error_details")
            if business_code == 403:
                raise TodoPermissionError(message, details=details)
            raise TodoRemoteBusinessError(business_code, message, details=details)

        return payload

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """发送标准 JSON/Query 请求并返回已校验的响应字典。"""
        headers, cookies = self._get_auth("ops")
        url = f"{self.base_url}{path}"
        response = httpx.request(
            method,
            url,
            params=params,
            json=json_body,
            headers=headers,
            cookies=cookies,
            timeout=self.timeout,
        )
        return self._parse_response(response)

    def sidebar_counts(self) -> dict[str, Any]:
        """获取侧边栏 6 视图待办数量。"""
        return self._request("GET", "/Todo/sidebarCounts")

    def statistics(self) -> dict[str, Any]:
        """获取待办状态统计。"""
        return self._request("GET", "/Todo/statistics")

    def upcoming(self, days: int = 7) -> dict[str, Any]:
        """获取未来 N 天即将到期的待办数量。"""
        return self._request("GET", "/Todo/upcoming", params={"days": days})

    def overdue(self, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        """获取已过期待办列表。"""
        return self._request("GET", "/Todo/overdue", params={"page": page, "per_page": per_page})

    def list_todos(self, params: dict[str, Any]) -> dict[str, Any]:
        """查询待办列表（含筛选、分组、排序、标签检索）。"""
        return self._request("GET", "/Todo/list", params=params)

    def detail(self, todo_id: int) -> dict[str, Any]:
        """获取待办详情。"""
        return self._request("GET", f"/Todo/detail/{todo_id}")

    def logs(self, todo_id: int, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        """获取待办动态日志。"""
        return self._request(
            "GET",
            "/Todo/Log/list",
            params={"todo_id": todo_id, "page": page, "per_page": per_page},
        )

    def completion_detail(self, todo_id: int) -> dict[str, Any]:
        """获取多人完成模式下的负责人完成明细。"""
        return self._request("GET", f"/Todo/{todo_id}/completionDetail")

    def search_users(
        self,
        *,
        keyword: str | None = None,
        page: int = 1,
        per_page: int = 20,
        relation: str | None = None,
    ) -> dict[str, Any]:
        """搜索当前用户企微组织架构范围内允许 @ 的用户。"""
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if keyword is not None and keyword != "":
            params["keyword"] = keyword
        if relation is not None and relation != "":
            params["relation"] = relation
        return self._request("GET", "/Todo/userSearch", params=params)

    def tag_types(self) -> dict[str, Any]:
        """获取启用的标签类型字典。"""
        return self._request("GET", "/Todo/tagTypes")

    def group_options(self) -> dict[str, Any]:
        """获取待办分组可选维度。"""
        return self._request("GET", "/Todo/groupOptions")

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        """创建待办。"""
        return self._request("POST", "/Todo/create", json_body=payload)

    def update(self, todo_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """全字段更新待办。"""
        return self._request("PUT", f"/Todo/update/{todo_id}", json_body=payload)

    def quick_update(self, todo_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """快捷局部更新待办。"""
        return self._request("PATCH", f"/Todo/quickUpdate/{todo_id}", json_body=payload)

    def change_status(self, todo_id: int, status: str, scope: str = "all") -> dict[str, Any]:
        """变更待办完成/重启状态。"""
        return self._request(
            "PATCH",
            f"/Todo/subtasks/{todo_id}/status",
            json_body={"status": status, "scope": scope},
        )

    def batch_complete(self, ids: list[int]) -> dict[str, Any]:
        """批量标记待办为已完成。"""
        return self._request("POST", "/Todo/batchComplete", json_body={"ids": ids})

    def delete(self, todo_id: int) -> dict[str, Any]:
        """删除待办（仅创建人可删除）。"""
        return self._request("DELETE", f"/Todo/delete/{todo_id}")

    def upload_attachment(self, file_path: str | Path, folder: str = "todo/attachments") -> dict[str, Any]:
        """上传本地附件到 OSS，并返回可直接用于待办 attachments 字段的元信息。"""
        path = validate_upload_file(file_path)
        headers, cookies = self._get_auth("ops")
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        url = self._build_upload_url()

        with path.open("rb") as fh:
            response = httpx.post(
                url,
                files={"file": (path.name, fh, mime_type)},
                data={"folder": folder},
                headers=headers,
                cookies=cookies,
                timeout=max(self.timeout, 30.0),
            )

        body = self._parse_response(response)
        raw = body.get("data") if isinstance(body.get("data"), dict) else body
        return {
            "name": raw.get("file_name") or path.name,
            "url": raw.get("file_url") or "",
            "size": int(raw.get("file_size") or path.stat().st_size),
            "type": mime_type,
            "oss_key": raw.get("oss_key") or "",
        }
