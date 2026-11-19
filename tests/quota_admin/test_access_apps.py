"""验证 URL 接入、数据库密钥更新及按应用限定 iframe 来源。"""

import hashlib
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.quota_admin.app import create_app

from .support import configure_app, make_repository

KEY = "test-url-access-key-32-characters-long"


@pytest.fixture
def repository(tmp_path):
    repo = make_repository(tmp_path / "access.sqlite3")
    configure_app(repo, "portal", KEY, ["https://portal.example.com"])
    return repo


def test_url_entry_and_api_headers_require_both_identifiers(repository):
    with TestClient(create_app(repository)) as client:
        for params in ({}, {"app_id": "portal"}, {"api_key": KEY},
                       {"app_id": "portal", "api_key": "wrong"}, {"app_id": "missing", "api_key": KEY}):
            assert client.get("/", params=params).status_code == 401
        page = client.get("/", params={"app_id": "portal", "api_key": KEY})
        assert page.status_code == 200
        assert KEY not in page.text
        assert "frame-ancestors https://portal.example.com;" in page.headers["content-security-policy"]
        assert page.headers["referrer-policy"] == "no-referrer"
        assert page.headers["cache-control"] == "no-store"
        assert "set-cookie" not in page.headers
        # API 只接受请求头，不把密钥继续放在每个查询 URL 上。
        assert client.get("/api/v1/me", params={"app_id": "portal", "api_key": KEY}).status_code == 401
        client.headers.update({"X-Quota-App-Id": "portal", "X-Quota-Api-Key": KEY,
                               "X-Quota-Actor": "forged-user"})
        assert client.get("/api/v1/me").json()["username"] == "portal"
        body = {"request_id": str(uuid4()), "action": "grant", "tool_name": "keepa_run",
                "email": "test@example.com", "amount": 2, "reason": "接入测试"}
        assert client.post("/api/v1/adjustments", json=body, headers={"X-Quota-Admin": "1"}).status_code == 200
        assert repository.actions()["items"][0]["actor"] == "portal"


def test_rotation_disabling_and_origins_take_effect_on_existing_clients(repository):
    with TestClient(create_app(repository)) as client:
        client.headers.update({"X-Quota-App-Id": "portal", "X-Quota-Api-Key": KEY})
        assert client.get("/api/v1/quotas").status_code == 200
        new_key = "rotated-url-access-key-32-characters-long"
        configure_app(repository, "portal", new_key, ["https://new.example.com"])
        assert client.get("/api/v1/quotas").status_code == 401
        client.headers["X-Quota-Api-Key"] = new_key
        response = client.get("/api/v1/quotas")
        assert response.status_code == 200
        assert "frame-ancestors https://new.example.com;" in response.headers["content-security-policy"]
        configure_app(repository, "portal", new_key, ["https://new.example.com"], enabled=0)
        assert client.get("/api/v1/quotas").status_code == 401


@pytest.mark.parametrize("origins", [["https://*.example.com"], ["https://ops.example.com/path"],
                                    ["https://ops.example.com; script-src *"], "https://ops.example.com", [3]])
def test_invalid_database_origins_fail_closed(repository, origins):
    configure_app(repository, "portal", KEY, origins)
    with TestClient(create_app(repository)) as client:
        response = client.get("/", params={"app_id": "portal", "api_key": KEY})
        assert response.status_code == 503
        assert "frame-ancestors 'none';" in response.headers["content-security-policy"]
        assert KEY not in response.text


@pytest.mark.parametrize("value", [[], "text", 10, {}, {"api_key_hash": 7},
                                 {"api_key_hash": hashlib.sha256(KEY.encode()).hexdigest()}])
def test_invalid_access_config_json_cannot_authorize(repository, value):
    with repository.transaction() as cursor:
        cursor.execute("UPDATE mcp_system_config SET config_value=%s "
                       "WHERE config_group='quota_admin.access_app' AND config_key='portal'", (json.dumps(value),))
    with TestClient(create_app(repository)) as client:
        response = client.get("/", params={"app_id": "portal", "api_key": KEY})
        assert response.status_code == 503
        assert KEY not in response.text
