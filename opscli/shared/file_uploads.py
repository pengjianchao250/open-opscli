"""公共文件上传客户端。"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

import httpx

from opscli.auth import AuthClient, OPS_URL
from opscli.auth.domain.exceptions import TokenFetchError
from opscli.mcp.context import get_mcp_request_headers
from opscli.shared.exceptions import RemoteError
from opscli.shared.http import extract_error_message

_logger = logging.getLogger("opscli.file_uploads")


ENV_FILE_UPLOAD_ENDPOINT = "OPSCLI_FILE_UPLOAD_ENDPOINT"
ENV_FILE_UPLOAD_FIELD = "OPSCLI_FILE_UPLOAD_FIELD"
ENV_FILE_UPLOAD_FOLDER = "OPSCLI_FILE_UPLOAD_FOLDER"
ENV_FILE_UPLOAD_PUBLIC = "OPSCLI_FILE_UPLOAD_PUBLIC"
ENV_FILE_UPLOAD_RETRIES = "OPSCLI_FILE_UPLOAD_RETRIES"

DEFAULT_ENDPOINT = "/v1/file/upload"
DEFAULT_FILE_FIELD = "file"
DEFAULT_FOLDER = "uploads"
DEFAULT_PUBLIC = "0"
DEFAULT_TIMEOUT = 60
DEFAULT_RETRIES = 2
RETRYABLE_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}


_SENSITIVE_UPLOAD_TEXT = re.compile(
    r"authorization|bearer|cookie|token|secret|password|credential|"
    r"api[\s_-]?key|access[\s_-]?key|private[\s_-]?key|device[\s_-]?code|"
    r"session|signature|签名|密钥|密码|凭证|"
    r"eyJ[\w-]*\.[\w-]+|sk-[\w-]+|(?:LTAI|AKIA)[A-Za-z0-9]+|"
    r"[{}<>]|https?://|(?:^|\s)\[", re.IGNORECASE,
)


def _safe_upload_message(message: str) -> str:
    """在共享异常边界隐藏疑似凭证及响应转储，保护所有上传调用方。"""
    if _SENSITIVE_UPLOAD_TEXT.search(message):
        return "远端错误消息可能包含敏感信息，已隐藏"
    return " ".join(message.split())[:500] or "文件上传失败"


def _safe_upload_business_code(value: int | str | None) -> int | str | None:
    """业务码也来自远端，只保留短标识符，排除凭证样式内容。"""
    if type(value) not in (int, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(value)):
        return None
    if _SENSITIVE_UPLOAD_TEXT.search(str(value)):
        return None
    return value


class FileUploadError(RemoteError):
    """文件上传错误。"""

    code = "FILE_UPLOAD_ERROR"

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(_safe_upload_message(message))
        self.status_code = status_code


class FileUploadHttpError(FileUploadError):
    """文件上传 HTTP 错误。"""

    code = "FILE_UPLOAD_HTTP_ERROR"

    def __init__(self, status_code: int, message: str, *, business_code: int | str | None = None):
        super().__init__(message, status_code=status_code)
        self.business_code = _safe_upload_business_code(business_code)


class FileUploadBusinessError(FileUploadError):
    """文件上传业务错误。"""

    code = "FILE_UPLOAD_BUSINESS_ERROR"

    def __init__(self, business_code: int | str, message: str, *, status_code: int | None = None):
        super().__init__(message, status_code=status_code)
        self.business_code = _safe_upload_business_code(business_code)


class FileUploadBadJsonError(FileUploadError):
    """文件上传响应结构错误。"""

    code = "FILE_UPLOAD_BAD_JSON"


def is_upload_auth_error(exc: BaseException) -> bool:
    """判断异常链中是否包含可通过刷新 OPS 凭证恢复的认证错误。"""
    current: BaseException | None = exc
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if isinstance(current, FileUploadHttpError) and current.status_code in {401, 403}:
            return True
        if isinstance(current, FileUploadBusinessError) and str(current.business_code) in {"401", "407"}:
            return True
        if isinstance(current, TokenFetchError) and getattr(current, "status_code", None) in {401, 403}:
            return True
        current = current.__cause__ or current.__context__
    return False


def sanitize_upload_error(exc: BaseException) -> dict[str, Any]:
    """生成脱敏后的上传错误字典，供任务落盘与服务端日志复用。"""
    if isinstance(exc, FileUploadError):
        payload: dict[str, Any] = {
            "code": exc.code,
            "message": str(exc),
        }
        if exc.status_code is not None:
            payload["status_code"] = exc.status_code
        business_code = getattr(exc, "business_code", None)
        if business_code is not None:
            payload["business_code"] = business_code
        return payload

    payload = {
        "code": type(exc).__name__,
        "message": _safe_upload_message(str(exc)),
    }
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        payload["status_code"] = status_code
    return payload


@dataclass(frozen=True)
class FileUploadResult:
    """文件上传结果。"""

    url: str
    raw: dict[str, Any]


class FileUploadClient:
    """复用 OPS 鉴权的公共文件上传客户端。"""

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        file_field: str | None = None,
        folder: str | None = None,
        public: str | None = None,
        auth_client: AuthClient | None = None,
        jwt: str | None = None,
        session_id: str | None = None,
        auth_refresher: Callable[[], tuple[str | None, str | None]] | None = None,
    ) -> None:
        self.endpoint = endpoint or os.getenv(ENV_FILE_UPLOAD_ENDPOINT) or DEFAULT_ENDPOINT
        self.file_field = file_field or os.getenv(ENV_FILE_UPLOAD_FIELD) or DEFAULT_FILE_FIELD
        self.folder = folder or os.getenv(ENV_FILE_UPLOAD_FOLDER) or DEFAULT_FOLDER
        self.public = public or os.getenv(ENV_FILE_UPLOAD_PUBLIC) or DEFAULT_PUBLIC
        self.auth_client = auth_client or AuthClient()
        self.jwt = jwt
        self.session_id = session_id
        self.auth_refresher = auth_refresher

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint)

    def upload(
        self,
        path: str | Path,
        *,
        purpose: str,
        folder: str | None = None,
        public: str | None = None,
        metadata: dict[str, Any] | None = None,
        filename: str | None = None,
    ) -> FileUploadResult:
        """上传文件并返回远端下载链接；遇到认证失效时尝试刷新凭证并重试一次。"""
        file_path = Path(path)
        upload_filename = filename or file_path.name
        try:
            return self._upload_once(
                file_path,
                purpose=purpose,
                folder=folder,
                public=public,
                metadata=metadata,
                upload_filename=upload_filename,
            )
        except Exception as exc:
            final_exc: Exception = exc
            if is_upload_auth_error(exc):
                refresher = self._resolve_auth_refresher()
                if refresher is not None:
                    old_auth = (self.session_id, self.jwt)
                    refreshed_auth: tuple[str | None, str | None] = (None, None)
                    try:
                        refreshed_auth = refresher()
                    except Exception as refresh_exc:  # noqa: BLE001 刷新失败时保留原始认证错误
                        _logger.warning(
                            "[FILE-UPLOAD] auth_refresh_failed purpose=%s filename=%s error=%s",
                            purpose,
                            upload_filename,
                            sanitize_upload_error(refresh_exc),
                        )
                    new_sid, new_jwt = refreshed_auth
                    if (new_sid or new_jwt) and (new_sid, new_jwt) != old_auth:
                        _logger.info(
                            "[FILE-UPLOAD] auth_refreshed_retrying purpose=%s filename=%s",
                            purpose,
                            upload_filename,
                        )
                        self.session_id = new_sid
                        self.jwt = new_jwt
                        try:
                            return self._upload_once(
                                file_path,
                                purpose=purpose,
                                folder=folder,
                                public=public,
                                metadata=metadata,
                                upload_filename=upload_filename,
                            )
                        except Exception as retry_exc:
                            final_exc = retry_exc
            _logger.warning(
                "[FILE-UPLOAD] upload_failed purpose=%s filename=%s error=%s",
                purpose,
                upload_filename,
                sanitize_upload_error(final_exc),
            )
            raise final_exc

    def _upload_once(
        self,
        file_path: Path,
        *,
        purpose: str,
        folder: str | None,
        public: str | None,
        metadata: dict[str, Any] | None,
        upload_filename: str,
    ) -> FileUploadResult:
        """执行单次文件上传（含网关类瞬时状态重试）。"""
        if not self.endpoint:
            raise FileUploadError(f"缺少 {ENV_FILE_UPLOAD_ENDPOINT}")
        if not file_path.exists():
            raise FileUploadError(f"上传文件不存在：{file_path}")

        headers, cookies = self._get_auth("ops")
        upload_folder = folder or self.folder
        upload_public = public or self.public
        mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"

        response = self._post_with_retry(
            file_path,
            headers=headers,
            cookies=cookies,
            purpose=purpose,
            folder=upload_folder,
            public=upload_public,
            metadata=metadata,
            upload_filename=upload_filename,
            mime_type=mime_type,
        )
        payload = _parse_upload_response(response)
        url = _extract_upload_url(payload)
        if not url:
            raise FileUploadBadJsonError("文件上传响应缺少下载链接", status_code=response.status_code)
        return FileUploadResult(url=url, raw=payload)

    def _resolve_auth_refresher(self) -> Callable[[], tuple[str | None, str | None]] | None:
        if self.auth_refresher is not None:
            return self.auth_refresher
        if _has_mcp_api_key(get_mcp_request_headers()):
            from opscli.mcp.ops_credentials import reauth_ops_upload_auth_sync

            return reauth_ops_upload_auth_sync
        return None

    def _post_with_retry(
        self,
        file_path: Path,
        *,
        headers: dict[str, str],
        cookies: dict[str, str],
        purpose: str,
        folder: str,
        public: str,
        metadata: dict[str, Any] | None,
        upload_filename: str,
        mime_type: str,
    ) -> httpx.Response:
        """执行文件上传，并对网关类瞬时错误做有限重试。"""
        endpoint = _resolve_endpoint(self.endpoint)
        max_attempts = _upload_attempt_count()
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = self._post_once(
                    file_path,
                    endpoint=endpoint,
                    headers=headers,
                    cookies=cookies,
                    purpose=purpose,
                    folder=folder,
                    public=public,
                    metadata=metadata,
                    upload_filename=upload_filename,
                    mime_type=mime_type,
                )
                if response.status_code not in RETRYABLE_HTTP_STATUS_CODES:
                    return response
                if attempt >= max_attempts:
                    # 交回统一解析器，保留最后一次响应的业务码和错误消息。
                    return response
                last_error = FileUploadHttpError(
                    response.status_code,
                    _upload_context_message(
                        file_path,
                        endpoint=endpoint,
                        purpose=purpose,
                        folder=folder,
                        attempt=attempt,
                        max_attempts=max_attempts,
                        message=f"远端返回 HTTP {response.status_code}",
                    ),
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= max_attempts:
                    raise FileUploadError(
                        _upload_context_message(
                            file_path,
                            endpoint=endpoint,
                            purpose=purpose,
                            folder=folder,
                            attempt=attempt,
                            max_attempts=max_attempts,
                            message=str(exc),
                        )
                    ) from exc
            time.sleep(min(0.2 * attempt, 1.0))
        if last_error:
            raise last_error
        raise FileUploadError("文件上传失败：未执行上传请求")

    def _post_once(
        self,
        file_path: Path,
        *,
        endpoint: str,
        headers: dict[str, str],
        cookies: dict[str, str],
        purpose: str,
        folder: str,
        public: str,
        metadata: dict[str, Any] | None,
        upload_filename: str,
        mime_type: str,
    ) -> httpx.Response:
        """单次上传请求；每次重试都重新打开文件句柄。"""
        fields: list[tuple[str, Any]] = [
            ("folder", (None, folder)),
            ("public", (None, public)),
            ("purpose", (None, purpose)),
        ]
        if metadata:
            fields.append(("metadata", (None, json.dumps(metadata, ensure_ascii=False))))
        with file_path.open("rb") as file_handle:
            fields.append((self.file_field, (upload_filename, file_handle, mime_type)))
            return httpx.post(
                endpoint,
                headers=headers,
                cookies=cookies,
                files=fields,
                timeout=DEFAULT_TIMEOUT,
            )

    def _get_auth(self, alias: str) -> tuple[dict[str, str], dict[str, str]]:
        mcp_headers = get_mcp_request_headers()
        if self.session_id:
            jwt = self.jwt or self.auth_client.get_token_by_session(self.session_id, alias)
            headers = {"Authorization": f"Bearer {jwt}"}
            headers.update(mcp_headers)
            return headers, {"polarisUserToken": self.session_id}
        if self.jwt:
            headers = {"Authorization": f"Bearer {self.jwt}"}
            headers.update(mcp_headers)
            return headers, {}
        if _has_mcp_api_key(mcp_headers):
            return mcp_headers, {}
        headers, cookies = self.auth_client.build_request_auth(alias)
        headers.update(mcp_headers)
        return headers, cookies


def _resolve_endpoint(endpoint: str) -> str:
    text = endpoint.strip()
    if text.startswith(("http://", "https://")):
        return text
    if not text.startswith("/"):
        text = f"/{text}"
    return f"{OPS_URL.rstrip('/')}{text}"


def _has_mcp_api_key(headers: dict[str, str]) -> bool:
    return bool(headers.get("X-MCP-API-Key"))


def _upload_attempt_count() -> int:
    value = os.getenv(ENV_FILE_UPLOAD_RETRIES)
    if not value:
        return DEFAULT_RETRIES + 1
    try:
        retries = max(int(value), 0)
    except ValueError:
        retries = DEFAULT_RETRIES
    return retries + 1


def _upload_context_message(
    file_path: Path,
    *,
    endpoint: str,
    purpose: str,
    folder: str,
    attempt: int,
    max_attempts: int,
    message: str,
) -> str:
    size = file_path.stat().st_size if file_path.exists() else 0
    return (
        f"文件上传失败：{message}；"
        f"endpoint={endpoint}，folder={folder}，purpose={purpose}，"
        f"file={file_path.name}，size={size}，attempt={attempt}/{max_attempts}"
    )


def _parse_upload_response(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception as exc:
        # 网关可能返回 HTML；仍保留 HTTP 状态，但不暴露响应正文。
        if response.status_code >= 400:
            raise FileUploadHttpError(response.status_code, "远端错误响应不是有效 JSON") from exc
        raise FileUploadBadJsonError("远端返回了无法解析的 JSON", status_code=response.status_code) from exc
    if not isinstance(payload, dict):
        if response.status_code >= 400:
            raise FileUploadHttpError(response.status_code, "远端错误响应不是 JSON 对象")
        raise FileUploadBadJsonError("远端返回结构不是 JSON 对象", status_code=response.status_code)
    if response.status_code >= 400:
        raise FileUploadHttpError(
            response.status_code,
            extract_error_message(payload) or f"远端请求失败，HTTP {response.status_code}",
            business_code=payload.get("code"),
        )
    code = payload.get("code")
    if code not in (None, 0, 200, 201, "0", "200", "201"):
        raise FileUploadBusinessError(code, extract_error_message(payload) or "远端业务执行失败", status_code=response.status_code)
    return payload


def _extract_upload_url(payload: dict[str, Any]) -> str | None:
    for source in (payload.get("data"), payload):
        if not isinstance(source, dict):
            continue
        for key in ("url", "download_url", "downloadUrl", "file_url", "fileUrl"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None
