"""todo 模块 HTTP 客户端测试（respx + tmp_path，不发起真实网络请求）。"""

from __future__ import annotations

import httpx
import pytest
import respx

from opscli.todo.domain.exceptions import InvalidTodoPayloadError, TodoPermissionError
from opscli.todo.transport.client import TodoClient


class _StubAuthClient:
    """隔离测试凭证，跳过真实 Keychain 与磁盘读取。"""

    def build_request_auth(self, alias: str = "ops") -> tuple[dict[str, str], dict[str, str]]:
        assert alias == "ops"
        return (
            {"Authorization": "Bearer test-jwt", "X-Opscli-Version": "0.0.140"},
            {"polarisUserToken": "test-session"},
        )

    def build_request_auth_with_session(
        self, session_id: str, jwt: str | None = None, alias: str = "ops"
    ) -> tuple[dict[str, str], dict[str, str]]:
        return (
            {"Authorization": f"Bearer {jwt or 'sess-jwt'}", "X-Opscli-Version": "0.0.140"},
            {"polarisUserToken": session_id},
        )


def test_todo_client_uses_ops_system_url_and_accepts_201(monkeypatch):
    monkeypatch.setattr("opscli.todo.transport.client.get_ops_system_url", lambda: "https://ops.example.test")
    client = TodoClient(auth_client=_StubAuthClient())

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("https://ops.example.test/Todo/create").mock(
            return_value=httpx.Response(
                200,
                json={"code": 201, "msg": "创建成功", "data": {"id": 88, "title": "测试待办"}},
            )
        )
        res = client.create({"title": "测试待办", "assignee_ids": [2]})

    assert route.called
    sent_req = route.calls[0].request
    assert sent_req.headers["Authorization"] == "Bearer test-jwt"
    assert sent_req.headers["X-Opscli-Version"] == "0.0.140"
    assert res["code"] == 201
    assert res["data"]["id"] == 88


def test_todo_client_maps_403_out_of_scope_to_permission_error(monkeypatch):
    monkeypatch.setattr("opscli.todo.transport.client.get_ops_system_url", lambda: "https://ops.example.test")
    client = TodoClient(auth_client=_StubAuthClient())

    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://ops.example.test/Todo/create").mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": 403,
                    "msg": "指定的负责人或关注人不在当前企微组织架构允许 @ 的范围内",
                    "data": [],
                    "error_details": {"error_code": "TODO_MEMBER_OUT_OF_SCOPE", "denied_user_ids": [99]},
                },
            )
        )
        with pytest.raises(TodoPermissionError) as exc_info:
            client.create({"title": "越权测试", "assignee_ids": [99]})

    assert exc_info.value.code == "TODO_PERMISSION_DENIED"
    assert exc_info.value.details == {"error_code": "TODO_MEMBER_OUT_OF_SCOPE", "denied_user_ids": [99]}


def test_todo_client_upload_attachment_parses_201_and_validates_size(tmp_path, monkeypatch):
    monkeypatch.setattr("opscli.todo.transport.client.get_ops_system_url", lambda: "https://ops.example.test")
    client = TodoClient(auth_client=_StubAuthClient())
    client.api_base_url = "https://ops.example.test/api"

    sample = tmp_path / "notes.txt"
    sample.write_text("hello todo", encoding="utf-8")

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("https://ops.example.test/api/v1/file/upload").mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": 201,
                    "msg": "文件上传成功",
                    "data": {
                        "oss_key": "todo/attachments/2026/12/notes.txt",
                        "file_url": "https://oss.example.test/todo/attachments/2026/12/notes.txt",
                        "file_name": "notes.txt",
                        "file_size": 10,
                    },
                },
            )
        )
        uploaded = client.upload_attachment(sample)

    assert route.called
    assert uploaded["name"] == "notes.txt"
    assert uploaded["url"] == "https://oss.example.test/todo/attachments/2026/12/notes.txt"
    assert uploaded["size"] == 10
    assert uploaded["type"] == "text/plain"

    missing = tmp_path / "missing.txt"
    with pytest.raises(InvalidTodoPayloadError):
        client.upload_attachment(missing)
