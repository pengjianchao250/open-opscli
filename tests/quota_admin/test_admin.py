"""额度后台的认证、真实事务逻辑、并发重试及界面资源合同测试。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.quota_admin.app import create_app
from server.quota_admin.auth import Principal
from server.quota_admin.models import Adjustment, AdminError

from .support import configure_app, make_auth, make_repository


@pytest.fixture
def repository(tmp_path):
    return make_repository(tmp_path / "quota-test.sqlite3")


@pytest.fixture
def auth(repository):
    return make_auth(repository)


@pytest.fixture
def client(repository, auth):
    with TestClient(create_app(repository, auth)) as client:
        yield client


def intent(action="grant", **kwargs):
    """创建不同重试可复用的业务意图。"""
    values = {"request_id": str(uuid4()), "action": action, "tool_name": "seller_sprite_run",
              "email": "user@example.com", "reason": "竞品调研补额"}
    if action != "refill":
        values["amount"] = 100
    if action in {"set_bonus", "set_base"}:
        values["expected_amount"] = 0 if action == "set_bonus" else 100
    if action == "set_base":
        values["email"] = ""
    return Adjustment(**(values | kwargs))


def authorize(client, actor="operator"):
    """模拟页面携带应用凭证，操作人固定为数据库应用标识。"""
    headers = {"X-Quota-Api-Key": "test-quota-admin-key-32-characters-long",
               "X-Quota-App-Id": actor, "X-Quota-Admin": "1"}
    client.headers.update(headers)
    return headers


def test_grant_preserves_usage_and_expires_at_beijing_midnight(repository):
    digest = hashlib.sha256(b"email:user@example.com").hexdigest()
    with repository.transaction() as cursor:
        cursor.execute("INSERT INTO mcp_quota_daily VALUES (%s,%s,%s,%s,%s,%s,%s)",
                       ("seller_sprite", "2026-11-17", digest, "user@example.com", "email", 150, 2))
    actor = Principal("operator", "operator")
    repository.adjust(intent("set_bonus", amount=50), actor)
    result = repository.adjust(intent("refill"), actor)
    row = next(r for r in repository.quotas(email="user@example.com")["items"] if r["tool_name"] == "seller_sprite_run")
    assert result["after"] == 100
    assert (row["used"], row["bonus"], row["temporary"], row["remaining"]) == (150, 50, 100, 100)
    repository.clock = lambda: datetime(2026, 11, 17, 16, tzinfo=UTC)
    row = next(r for r in repository.quotas(email="user@example.com")["items"] if r["tool_name"] == "seller_sprite_run")
    assert (row["used"], row["bonus"], row["temporary"], row["remaining"]) == (0, 50, 0, 150)


def test_parallel_retries_only_grant_once(repository):
    request = intent()
    actor = Principal("operator", "operator")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: repository.adjust(request, actor), range(16)))
    assert all(result == results[0] for result in results)
    assert repository.actions()["total"] == 1
    assert repository.quotas(email=request.email, service="seller_sprite")["items"][0]["temporary"] == 100


def test_parallel_different_intents_accumulate(repository):
    actor = Principal("operator", "operator")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: repository.adjust(intent(amount=7), actor), range(8)))
    assert repository.actions()["total"] == 8
    assert repository.quotas(email="user@example.com", service="seller_sprite")["items"][0]["temporary"] == 56


def test_idempotency_key_bound_to_payload_and_actor(repository):
    actor = Principal("operator", "operator")
    request = intent()
    repository.adjust(request, actor)
    for body, identity in [(intent(request_id=request.request_id, amount=200), actor),
                           (request, Principal("admin", "admin"))]:
        with pytest.raises(AdminError, match="请求编号"):
            repository.adjust(body, identity)
    assert repository.actions()["total"] == 1


def test_stale_changes_rollback_and_new_base_used_by_refill(repository):
    actor = Principal("admin", "admin")
    repository.adjust(intent("set_base", amount=120), actor)
    with pytest.raises(AdminError, match="其他人"):
        repository.adjust(intent("set_base", amount=300), actor)
    repository.adjust(intent("set_bonus", amount=50), actor)
    with pytest.raises(AdminError, match="其他人"):
        repository.adjust(intent("set_bonus", amount=200), actor)
    result = repository.adjust(intent("refill"), actor)
    assert result["after"] == 120
    assert repository.actions()["total"] == 3


def test_grant_failure_rolls_back_audit_and_balance(repository):
    actor = Principal("operator", "operator")
    repository.adjust(intent(amount=1_000_000), actor)
    with pytest.raises(AdminError, match="100 万"):
        repository.adjust(intent(amount=1), actor)
    assert repository.actions()["total"] == 1
    assert repository.quotas(email="user@example.com", service="seller_sprite")["items"][0]["temporary"] == 1_000_000


def test_replay_after_midnight_does_not_grant_again(repository):
    actor = Principal("operator", "operator")
    request = intent()
    first = repository.adjust(request, actor)
    repository.clock = lambda: datetime(2026, 11, 17, 16, tzinfo=UTC)
    assert repository.adjust(request, actor) == first
    assert repository.quotas(email=request.email, service="seller_sprite")["items"][0]["temporary"] == 0


def test_confirm_committed_grant_after_feature_disabled(repository):
    """功能停用后仍可确认未知结果，不能重复发放或丢失原结果。"""
    actor = Principal("operator", "operator")
    request = intent()
    result = repository.adjust(request, actor)
    repository.grants_enabled = False
    assert repository.adjust(request, actor) == result
    with pytest.raises(AdminError, match="尚未启用"):
        repository.adjust(intent(), actor)
    assert repository.actions()["total"] == 1


def test_disabled_and_missing_policies_rejected_without_audit(repository):
    with repository.transaction() as cursor:
        cursor.execute("UPDATE mcp_quota_policy SET enabled=0 WHERE tool_name='keepa_run'")
    for tool in ("keepa_run", "missing_tool"):
        with pytest.raises(AdminError):
            repository.adjust(intent(tool_name=tool), Principal("admin", "admin"))
    assert repository.actions()["total"] == 0


@pytest.mark.parametrize("path", ["me", "policies", "quotas", "actions"])
def test_anonymous_cannot_read_business_data(client, path):
    assert client.get(f"/api/v1/{path}").status_code == 401


@pytest.mark.parametrize("role,action,status", [("viewer", "grant", 403), ("operator", "set_base", 403),
                                                ("operator", "grant", 200), ("admin", "set_base", 200)])
def test_repository_roles_remain_enforced(repository, role, action, status):
    actor = Principal(role, role)
    if status == 403:
        with pytest.raises(AdminError) as caught:
            repository.adjust(intent(action), actor)
        assert caught.value.status == 403
    else:
        assert repository.adjust(intent(action), actor)["action"] == action


def test_api_key_origin_and_custom_header_required(client):
    body = intent().model_dump()
    assert client.post("/api/v1/adjustments", json=body).status_code == 403
    assert client.post("/api/v1/adjustments", json=body, headers={"X-Quota-Admin": "1"}).status_code == 401
    headers = authorize(client)
    assert client.post("/api/v1/adjustments", json=body,
                       headers=headers | {"X-Quota-Admin": ""}).status_code == 403
    assert client.post("/api/v1/adjustments", json=body,
                       headers=headers | {"Origin": "https://attacker.example"}).status_code == 403


def test_api_pagination_email_normalization(client):
    headers = authorize(client)
    request = intent(email=" User@Example.COM ")
    assert request.email == "user@example.com"
    assert client.post("/api/v1/adjustments", json=request.model_dump(), headers=headers).status_code == 200
    response = client.get("/api/v1/quotas?limit=1&email=User@Example.COM&offset=1").json()
    assert response["total"] == 4 and len(response["items"]) == 1
    assert client.get("/api/v1/quotas?limit=1000").status_code == 422
    assert client.get("/api/v1/quotas?email=not-an-email").status_code == 422


def test_malformed_input_and_disabled_grants(client, repository):
    headers = authorize(client)
    for change in ({"amount": -1}, {"amount": True}, {"reason": "  "}, {"request_id": "bad"},
                   {"unexpected": "field"}, {"email": "bad"}, {"amount": 0}):
        response = client.post("/api/v1/adjustments", json=intent().model_dump() | change, headers=headers)
        assert response.status_code == 422
    repository.grants_enabled = False
    assert client.post("/api/v1/adjustments", json=intent().model_dump(), headers=headers).status_code == 409
    assert client.post("/api/v1/adjustments", json=intent("set_bonus").model_dump(), headers=headers).status_code == 200


def test_api_key_and_identity_integrity(client, auth):
    assert auth.resolve("", "") is None
    assert auth.resolve("operator", "wrong-key") is None
    assert auth.resolve("operator", "test-quota-admin-key-32-characters-long") == Principal("operator")
    assert auth.resolve("missing-app", "test-quota-admin-key-32-characters-long") is None
    assert auth.resolve("bad\nactor", "test-quota-admin-key-32-characters-long") is None
    assert client.get("/api/v1/me", headers={"X-Quota-Actor": "admin", "X-Quota-Role": "admin"}).status_code == 401
    assert client.get("/api/v1/me?api_key=test-quota-admin-key-32-characters-long").status_code == 401
    assert client.get("/api/v1/me", headers={"Cookie": "quota_admin_session=legacy"}).status_code == 401


def test_static_page_csp_without_login_or_secrets(client):
    response = client.get("/", params={"app_id": "operator", "api_key": "test-quota-admin-key-32-characters-long"})
    assert response.status_code == 200
    assert 'id="adjust-dialog"' in response.text
    assert "login-form" not in response.text
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "test-quota-admin-key-32-characters-long" not in js.text + response.text
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.post("/api/v1/session", json={}, headers={"X-Quota-Admin": "1"}).status_code == 404
    assert client.post("/api/v1/logout", json={}, headers={"X-Quota-Admin": "1"}).status_code == 404
    authorize(client)
    me = client.get("/api/v1/me")
    assert me.status_code == 200
    assert "csrf" not in me.json() and "api_key" not in me.json()
    assert "set-cookie" not in me.headers


def test_database_errors_are_redacted(repository, auth):
    repository.policies = lambda: (_ for _ in ()).throw(RuntimeError("secret-host-password"))
    with TestClient(create_app(repository, auth), raise_server_exceptions=False) as client:
        authorize(client)
        response = client.get("/api/v1/policies")
        assert response.status_code == 503
        assert "secret-host-password" not in response.text


def test_iframe_allowlist_preserves_write_security(repository, auth):
    origins = ("https://ops.example.com", "https://portal.example.com:8443")
    configure_app(repository, origins=origins)
    with TestClient(create_app(repository, auth)) as client:
        response = client.get("/", params={"app_id": "operator", "api_key": "test-quota-admin-key-32-characters-long"})
        assert "frame-ancestors " + " ".join(origins) + ";" in response.headers["content-security-policy"]
        assert "x-frame-options" not in response.headers
        assert client.get("/api/v1/quotas").status_code == 401
        headers = authorize(client)
        # 允许父页面嵌入不等于允许父页面直接跨站写入。
        assert client.post("/api/v1/adjustments", json=intent().model_dump(),
                           headers=headers | {"Origin": origins[0]}).status_code == 403
        assert client.post("/api/v1/adjustments", json=intent().model_dump(),
                           headers={"X-Quota-Admin": "1", "X-Quota-Api-Key": "", "Origin": "http://testserver"}).status_code == 401
        assert client.post("/api/v1/adjustments", json=intent().model_dump(),
                           headers=headers | {"Origin": "http://testserver"}).status_code == 200


@pytest.mark.parametrize("origin", ["*", "https://*.example.com", "https://ops.example.com/path",
                                   "https://ops.example.com/", "https://ops.example.com?x=1",
                                   "https://user:pass@example.com", "https://example.com; script-src *",
                                   "null", "javascript:alert(1)", "https://example.com:99999"])
def test_invalid_iframe_origin_rejected_from_database(repository, auth, origin):
    configure_app(repository, origins=[origin])
    with TestClient(create_app(repository, auth)) as client:
        authorize(client)
        assert client.get("/api/v1/me").status_code == 503


@pytest.mark.parametrize("key", ["", "short", " " * 40, "key-with-spaces " * 3])
def test_invalid_api_key_rejected(auth, key):
    assert auth.resolve("operator", key) is None
