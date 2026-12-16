"""todo CLI 子命令测试。"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from opscli.cli import app
from opscli.todo.domain.exceptions import TodoPermissionError

runner = CliRunner()


def test_todo_cli_validation_rejects_invalid_due_date_minutes():
    result = runner.invoke(
        app,
        ["todo", "create", "--title", "分钟步长校验", "--due-date", "2026-12-18 14:15"],
    )
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["success"] is False
    assert payload["command"] == "todo create"
    assert payload["error"]["code"] == "INVALID_PAYLOAD"
    # 确保终端输出兼容 GBK 编码
    result.stdout.encode("gbk")


def test_todo_cli_users_and_list_and_update(monkeypatch):
    captured: dict = {}

    class _DummyManager:
        def users(self, **kwargs):
            captured["users"] = kwargs
            return {
                "list": [
                    {
                        "id": 2,
                        "name": "陈本立",
                        "email": "chenbenli@aukeys.com",
                        "wechat_department": "支持中心 / 平台数据分析部",
                        "relations": ["supervisor"],
                    }
                ],
                "total": 1,
                "scope_mode": "org_scoped",
            }

        def list_todos(self, **kwargs):
            captured["list"] = kwargs
            return {"list": [{"id": 10, "title": "核对报表"}], "total": 1}

        def update(self, todo_id, payload, *, full=False):
            captured["update"] = (todo_id, payload, full)
            return {"id": todo_id, "updated_at": "2026-12-16 18:00:00"}

    monkeypatch.setattr("opscli.todo.cli.TodoManager", _DummyManager)

    res_users = runner.invoke(app, ["todo", "users", "--keyword", "陈", "--relation", "supervisor"])
    assert res_users.exit_code == 0
    users_json = json.loads(res_users.stdout)
    assert users_json["success"] is True
    assert users_json["data"]["scope_mode"] == "org_scoped"
    assert captured["users"]["relation"] == "supervisor"

    res_list = runner.invoke(app, ["todo", "list", "--view", "responsible", "--tag-type", "asin", "--tag-value", "B0DEMO1234"])
    assert res_list.exit_code == 0
    assert captured["list"]["tag_type"] == "asin"

    res_upd = runner.invoke(app, ["todo", "update", "10", "--title", "新标题", "--assignee", "2,3"])
    assert res_upd.exit_code == 0
    assert captured["update"] == (10, {"title": "新标题", "assignee_ids": [2, 3]}, False)


def test_todo_cli_create_permission_error_returns_exit_1(monkeypatch):
    class _DummyManager:
        def create(self, payload):
            raise TodoPermissionError("超出企微组织范围", details={"denied_user_ids": [99]})

    monkeypatch.setattr("opscli.todo.cli.TodoManager", _DummyManager)

    result = runner.invoke(app, ["todo", "create", "--title", "越权任务", "--assignee", "99"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["success"] is False
    assert payload["error"]["code"] == "TODO_PERMISSION_DENIED"
    assert payload["error"]["details"] == {"denied_user_ids": [99]}
