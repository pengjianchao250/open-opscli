"""本地 MySQL 调试入口与回环网关边界测试，不连接实际数据库。"""

import sys

import pytest
from fastapi.testclient import TestClient

from server.quota_admin import __main__ as entry
from server.quota_admin.app import create_app
from server.quota_admin.local import enable_local_gateway

from .support import make_repository


def local_app(tmp_path):
    """创建隔离数据库和本地网关，不向页面传递共享密钥。"""
    app = create_app(make_repository(tmp_path / "local.sqlite3"))
    enable_local_gateway(app)
    return app


def test_local_gateway_authenticates_and_overwrites_actor(tmp_path):
    with TestClient(local_app(tmp_path), base_url="http://127.0.0.1:8790", client=("127.0.0.1", 1234)) as client:
        me = client.get("/api/v1/me", headers={"X-Quota-Actor": "forged", "X-Quota-Api-Key": "wrong"})
        assert me.status_code == 200 and me.json()["username"] == "local-debug"
        assert "set-cookie" not in me.headers
        assert client.post("/api/v1/adjustments", json={}).status_code == 403
        assert client.post("/api/v1/adjustments", json={}, headers={
            "X-Quota-Admin": "1", "Origin": "https://attacker.example",
        }).status_code == 403


@pytest.mark.parametrize("peer,host", [("192.0.2.10", "127.0.0.1"), ("127.0.0.1", "attacker.example")])
def test_local_gateway_rejects_remote_peer_and_foreign_host(tmp_path, peer, host):
    with TestClient(local_app(tmp_path), base_url=f"http://{host}", client=(peer, 1234)) as client:
        assert client.get("/api/v1/me", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403


def test_local_start_prompts_password_and_forces_loopback(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["quota_admin", "--local"])
    for field, value in {"HOST": "db.example", "DATABASE": "quota", "USER": "tester", "PASSWORD": "old"}.items():
        monkeypatch.setenv("OPSCLI_RUNTIME_MYSQL_" + field, value)
    monkeypatch.setenv("OPSCLI_MCP_QUOTA_BACKEND", "mysql")
    monkeypatch.setenv("QUOTA_ADMIN_HOST", "0.0.0.0")
    monkeypatch.setattr(entry, "getpass", lambda prompt: "entered-password")
    captured = {}

    def repository(settings, **kwargs):
        captured["settings"] = settings
        return make_repository(tmp_path / "entry.sqlite3")

    monkeypatch.setattr(entry, "Repository", repository)
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kwargs: captured.update(kwargs))
    entry.main()
    assert captured["settings"].password == "entered-password"
    assert captured["host"] == "127.0.0.1" and captured["proxy_headers"] is False
    assert captured["access_log"] is False
    assert "entered-password" not in capsys.readouterr().out


def test_production_start_uses_database_config_without_fixed_key(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["quota_admin"])
    for field, value in {"HOST": "db.example", "DATABASE": "quota", "USER": "tester", "PASSWORD": "secret"}.items():
        monkeypatch.setenv("OPSCLI_RUNTIME_MYSQL_" + field, value)
    monkeypatch.setenv("OPSCLI_MCP_QUOTA_BACKEND", "mysql")
    monkeypatch.delenv("QUOTA_ADMIN_API_KEY", raising=False)
    captured = {}
    monkeypatch.setattr(entry, "Repository", lambda *args, **kwargs: make_repository(tmp_path / "prod.sqlite3"))
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kwargs: captured.update(kwargs))
    entry.main()
    assert captured["access_log"] is False
