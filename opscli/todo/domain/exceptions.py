"""todo 模块异常定义。"""

from __future__ import annotations

from opscli.shared.exceptions import RemoteError


class TodoError(RemoteError):
    """todo 模块统一异常基类。"""

    code = "TODO_ERROR"


class InvalidTodoPayloadError(TodoError):
    """待办入参或载荷不合法。"""

    code = "INVALID_PAYLOAD"


class TodoPermissionError(TodoError):
    """待办操作或企微选人权限不足（例如尝试 @ 超出企微组织架构范围的成员）。"""

    code = "TODO_PERMISSION_DENIED"

    def __init__(self, message: str, details: dict | list | None = None):
        super().__init__(message)
        self.details = details

    def to_dict(self) -> dict:
        payload = super().to_dict()
        if self.details is not None:
            payload["details"] = self.details
        return payload


class TodoRemoteHttpError(TodoError):
    """待办远端 HTTP 请求失败。"""

    code = "REMOTE_HTTP_ERROR"

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code

    def to_dict(self) -> dict:
        payload = super().to_dict()
        payload["status_code"] = self.status_code
        return payload


class TodoRemoteBusinessError(TodoError):
    """待办远端业务层返回失败。"""

    code = "REMOTE_BUSINESS_ERROR"

    def __init__(self, business_code: int | str, message: str, details: dict | list | None = None):
        super().__init__(message)
        self.business_code = business_code
        self.details = details

    def to_dict(self) -> dict:
        payload = super().to_dict()
        payload["business_code"] = self.business_code
        if self.details is not None:
            payload["details"] = self.details
        return payload


class TodoBadJsonError(TodoError):
    """待办远端返回非法 JSON。"""

    code = "BAD_REMOTE_JSON"
