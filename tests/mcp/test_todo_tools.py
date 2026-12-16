"""todo MCP 工具单元测试。"""

from __future__ import annotations

import asyncio

from opscli.mcp.server import get_catalog
from opscli.mcp.tools import todo as todo_tools


def _run(coro):
    return asyncio.run(coro)


def test_todo_mcp_tools_registered_in_catalog():
    names = {item["name"] for item in get_catalog()}
    expected = {
        "todo_counts",
        "todo_list",
        "todo_detail",
        "todo_users",
        "todo_tag_types",
        "todo_create",
        "todo_update",
        "todo_change_status",
        "todo_batch_complete",
        "todo_delete",
        "todo_upload_attachment",
    }
    assert expected.issubset(names)


def test_todo_mcp_requires_auth(monkeypatch):
    monkeypatch.setattr(todo_tools, "_get_auth_pair", lambda system, session_id, jwt: (None, None))
    result = _run(todo_tools.todo_counts())
    assert result["success"] is False
    assert "feedback" not in result


def test_todo_create_accepts_json_strings_and_calls_manager(monkeypatch):
    captured: dict = {}

    class _DummyManager:
        def create(self, payload):
            captured["payload"] = payload
            return {"id": 101, "title": payload["title"]}

    monkeypatch.setattr(todo_tools, "_get_auth_pair", lambda system, session_id, jwt: ("sid", "jwt"))
    monkeypatch.setattr(todo_tools, "_todo_manager", lambda jwt=None, session_id=None: _DummyManager())

    result = _run(
        todo_tools.todo_create(
            title="MCP 派发测试",
            assignee_ids="[2, 3]",
            tags='[{"type": "asin", "value": "B0DEMO1234"}]',
        )
    )
    assert result["success"] is True
    assert result["data"]["id"] == 101
    assert captured["payload"]["assignee_ids"] == [2, 3]
    assert captured["payload"]["tags"] == [{"type": "asin", "value": "B0DEMO1234"}]


def test_todo_users_and_status_tools(monkeypatch):
    class _DummyManager:
        def users(self, **kwargs):
            return {"list": [{"id": 2, "name": "陈本立"}], "total": 1}

        def change_status(self, todo_id, *, status, scope):
            return {"id": todo_id, "status": status, "scope": scope}

    monkeypatch.setattr(todo_tools, "_get_auth_pair", lambda system, session_id, jwt: ("sid", "jwt"))
    monkeypatch.setattr(todo_tools, "_todo_manager", lambda jwt=None, session_id=None: _DummyManager())

    users_res = _run(todo_tools.todo_users(keyword="陈", relation="supervisor"))
    assert users_res["success"] is True
    assert users_res["data"]["total"] == 1

    status_res = _run(todo_tools.todo_change_status(todo_id=55, status="completed", scope="self"))
    assert status_res["success"] is True
    assert status_res["data"] == {"id": 55, "status": "completed", "scope": "self"}
