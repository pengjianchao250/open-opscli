"""AppHub 应用与 Git HTTP 客户端测试。"""

from __future__ import annotations

import json

import httpx
import pytest

from opscli.app.domain.exceptions import AppHubHttpError
from opscli.app.domain.models import AppCreateRequest
from opscli.app.transport.client import AppHubClient
from opscli.config import __version__


class FakeAuth:
    def __init__(self, tokens: list[str] | None = None) -> None:
        self.token_aliases: list[str] = []
        self.tokens = iter(tokens or ["ops-jwt"])

    def get_token(self, alias: str) -> str:
        """按调用顺序返回 JWT，模拟 AuthClient 刷新结果。"""
        self.token_aliases.append(alias)
        return next(self.tokens)

    def get_me(self) -> dict:
        """模拟已认证用户资料，不读取本机登录态。"""
        return {"data": {"id": "42"}}


def test_capacity_check_uses_owner_bearer_and_preserves_error_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/apps/Ab123/capacity/push-check"
        assert request.headers["Authorization"] == "Bearer ops-jwt"
        assert "cookie" not in request.headers
        return httpx.Response(409, json={"code": "APP-CAPACITY-EXCEEDED",
                                         "message": "容量超过限额，需申请更多容量"})

    client = AppHubClient(base_url="https://apphub.example", auth_client=FakeAuth(),
                          http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(AppHubHttpError) as caught:
        client.check_capacity_before_push("Ab123")
    assert caught.value.code == "APP-CAPACITY-EXCEEDED"


def test_commit_status_and_complete_log_use_member_bearer_paths() -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(str(request.url.path))
        assert request.headers["Authorization"] == "Bearer ops-jwt"
        assert "cookie" not in request.headers
        if "by-commit" in request.url.path:
            return httpx.Response(200, json={"app_id": "Ab123", "commit_sha": "a" * 40, "status": "failed"})
        return httpx.Response(200, json={"app_id": "Ab123", "deployment_id": "dep-1", "release_id": 1, "text": "all lines", "redacted": False})

    client = AppHubClient(
        base_url="https://apphub.example", auth_client=FakeAuth(["ops-jwt", "ops-jwt"]),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert client.get_deployment_by_commit("Ab123", "a" * 40)["status"] == "failed"
    assert client.get_complete_build_log("Ab123", "dep-1")["text"] == "all lines"
    assert paths == [
        "/api/v1/apps/Ab123/deployments/by-commit/" + "a" * 40,
        "/api/v1/apps/Ab123/deployments/dep-1/logs/complete",
    ]


def test_release_diagnosis_replays_visible_events_until_done() -> None:
    auth = FakeAuth()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/apps/Ab123/releases/7/events"
        assert request.url.params["since_seq"] == "0"
        assert request.headers["Authorization"] == "Bearer ops-jwt"
        assert request.headers["Accept"] == "text/event-stream"
        assert "cookie" not in request.headers
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream", "X-Apphub-Release-Id": "7"},
            text=(
                'data: {"seq":1,"level":"info","message":"started"}\n\n'
                ': ping\n\n'
                'data: {"seq":2,"level":"hidden","message":"internal"}\n\n'
                'data: {"seq":3,"level":"error","status":"failed","message":"build failed"}\n\n'
                'event: done\ndata: {}\n\n'
            ),
        )

    client = AppHubClient(
        base_url="https://apphub.example", auth_client=auth,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    events = client.get_release_diagnosis("Ab123", 7)
    assert [event["seq"] for event in events] == [1, 3]
    assert events[-1]["status"] == "failed"


def test_release_diagnosis_rejects_incomplete_stream() -> None:
    client = AppHubClient(
        base_url="https://apphub.example", auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream", "X-Apphub-Release-Id": "7"},
            text='data: {"seq":1,"level":"info","message":"started"}\n\n',
        ))),
    )
    with pytest.raises(AppHubHttpError, match="未正常结束"):
        client.get_release_diagnosis("Ab123", 7)


def test_client_uses_current_apphub_api_prefix(monkeypatch) -> None:
    monkeypatch.setattr(
        "opscli.app.transport.client.get_apphub_url",
        lambda: "https://apphub.qa.aukeyit.com",
    )
    http = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"apps": []})
        )
    )

    client = AppHubClient(auth_client=FakeAuth(), http_client=http)

    assert client.api_base_url == "https://apphub.qa.aukeyit.com/api/v1"


def test_create_app_sends_current_contract_without_cookie() -> None:
    observed = {}
    auth = FakeAuth()

    def handler(request: httpx.Request) -> httpx.Response:
        observed["request"] = request
        return httpx.Response(
            201,
            json={
                "data": {
                    "app_id": "Ab123",
                    "slug": "sales-dashboard",
                    "repo_url": "https://gitea.example/apps/sales-dashboard.git",
                }
            },
        )

    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=auth,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    payload = client.create_app(
        AppCreateRequest.from_app_name("销售看板", slug="sales-dashboard").to_dict()
    )

    request = observed["request"]
    assert request.url == "https://apphub.example/api/v1/apps"
    assert request.headers["Authorization"] == "Bearer ops-jwt"
    assert request.headers["X-Opscli-Version"] == __version__
    assert "Idempotency-Key" not in request.headers
    assert "x-session-id" not in request.headers
    assert "cookie" not in request.headers
    assert auth.token_aliases == ["ops"]
    body = json.loads(request.content)
    assert body["apiVersion"] == "apps.aukeys/v1"
    assert body["database"] == {"kind": "sqlite", "path": "/data/app.db"}
    assert body["opscli"] == {"auth_mode": "viewer", "datasets": []}
    assert body["persistent_data_isolation"] == "N"
    assert "contact" not in body
    assert "runtime" not in body
    assert "python" not in body
    assert "entrypoint" not in body
    assert "services" not in body
    assert payload["app_id"] == "Ab123"


def test_create_request_includes_explicit_contact() -> None:
    request = AppCreateRequest(
        name="sales-dashboard",
        title="销售看板",
        contact="owner@example.com",
    )

    assert request.to_dict()["contact"] == "owner@example.com"


def test_create_request_preserves_isolation_choice() -> None:
    assert AppCreateRequest.from_app_name("私有看板", persistent_data_isolation="Y").to_dict()["persistent_data_isolation"] == "Y"


def test_migration_create_request_uses_ordinary_server_contract() -> None:
    request = AppCreateRequest.from_app_name(
        "项目十部-v31",
        slug="project-10-v31",
        include_default_database=False,
    )

    payload = request.to_dict()

    assert "origin_type" not in payload
    assert "migration_id" not in payload
    assert "database" not in payload


def test_client_fetches_latest_jwt_for_every_request() -> None:
    authorizations = []

    def handler(request: httpx.Request) -> httpx.Response:
        authorizations.append(request.headers["Authorization"])
        return httpx.Response(200, json={"apps": []})

    auth = FakeAuth(["jwt-before-refresh", "jwt-after-refresh"])
    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=auth,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    client.list_accessible_apps()
    client.list_accessible_apps()

    assert authorizations == ["Bearer jwt-before-refresh", "Bearer jwt-after-refresh"]
    assert auth.token_aliases == ["ops", "ops"]


def test_client_does_not_replay_response_cookie() -> None:
    cookies = []

    def handler(request: httpx.Request) -> httpx.Response:
        cookies.append(request.headers.get("Cookie"))
        headers = {"Set-Cookie": "apphub_session=server-cookie; Path=/"}
        return httpx.Response(200, json={"apps": []}, headers=headers)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(["jwt-first", "jwt-second"]),
        http_client=http,
    )

    client.list_accessible_apps()
    client.list_accessible_apps()

    assert http.cookies.get("apphub_session") == "server-cookie"
    assert cookies == [None, None]


def test_list_accessible_apps_uses_current_path() -> None:
    observed = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(200, json={"apps": []})

    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert client.list_accessible_apps() == {"apps": []}
    assert observed[0].url.path == "/api/v1/accessible-apps"


def test_client_does_not_expose_release_apis() -> None:
    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200))
        ),
    )

    assert not hasattr(client, "list_releases")
    assert not hasattr(client, "publish_release")


def test_http_error_envelope_is_mapped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "detail": {
                    "code": "CONFLICT",
                    "message": "busy",
                    "fix_hint": "rename",
                }
            },
            headers={"X-Request-Id": "req-1"},
        )

    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(AppHubHttpError) as caught:
        client.create_app(AppCreateRequest.from_app_name("demo").to_dict())

    assert caught.value.code == "CONFLICT"
    assert caught.value.fix_hint == "rename"
    assert caught.value.request_id == "req-1"


def test_create_502_fallback_does_not_claim_idempotent_retry() -> None:
    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(502, text="Bad Gateway"),
        )),
    )
    with pytest.raises(AppHubHttpError) as caught:
        client.create_app(AppCreateRequest.from_app_name("demo").to_dict())
    assert caught.value.code == "HTTP-502"
    assert "幂等重试" not in str(caught.value.fix_hint)


def test_flat_create_error_keeps_request_id_and_registered_app_id() -> None:
    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(502, json={
                "code": "HTTP-502",
                "message": "资源准备失败",
                "request_id": "req-502",
                "detail": {"app_id": "Ab123"},
            }),
        )),
    )
    with pytest.raises(AppHubHttpError) as caught:
        client.create_app(AppCreateRequest.from_app_name("demo").to_dict())
    assert caught.value.code == "HTTP-502"
    assert caught.value.request_id == "req-502"
    assert caught.value.detail == {"app_id": "Ab123"}


def test_get_app_uses_case_sensitive_app_id_path() -> None:
    """应用详情路径必须精确携带公开 ID。"""
    paths = []
    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={})
    client = AppHubClient(
        base_url="https://apphub.example", auth_client=FakeAuth(["jwt"] * 2),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    for app_id in ("Ab123", "ab123"):
        client.get_app(app_id)
    assert paths == [
        "/api/v1/apps/Ab123", "/api/v1/apps/ab123",
    ]


def test_get_git_config_uses_case_sensitive_app_id_path() -> None:
    """Git 配置路径必须精确携带公开 ID。"""
    paths = []
    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={})
    client = AppHubClient(
        base_url="https://apphub.example", auth_client=FakeAuth(["jwt"] * 2),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    for app_id in ("Ab123", "ab123"):
        client.get_git_config(app_id)
    assert paths == [
        "/api/v1/apps/Ab123/git-config", "/api/v1/apps/ab123/git-config",
    ]


def test_get_app_env_uses_case_sensitive_app_id_path() -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"env": {}, "platform_env": {"PORT": "8000"}})

    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(["jwt"] * 2),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    for app_id in ("Ab123", "ab123"):
        client.get_app_env(app_id)

    assert paths == [
        "/api/v1/apps/Ab123/env",
        "/api/v1/apps/ab123/env",
    ]


def test_update_app_env_sends_complete_custom_env_without_cookie() -> None:
    observed = {}

    def handler(request: httpx.Request) -> httpx.Response:
        observed["request"] = request
        return httpx.Response(200, json={"env": json.loads(request.content)["env"]})

    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    env = {
        "EXISTING_KEY": "existing-value",
        "OPSCLI_MCP_REST_API_BASE_URL": "https://mcp.ops.aukeyit.com",
    }

    payload = client.update_app_env("Ab123", env)

    request = observed["request"]
    assert request.method == "PUT"
    assert request.url.path == "/api/v1/apps/Ab123/env"
    assert request.headers["Authorization"] == "Bearer ops-jwt"
    assert "cookie" not in request.headers
    assert json.loads(request.content) == {"env": env}
    assert payload == {"env": env}


def test_preflight_git_bind_requires_empty_repository() -> None:
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"repository_empty": True})

    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert client.preflight_git_bind("Ab123") == {"repository_empty": True}
    assert paths == ["/api/v1/apps/Ab123/git-bind-preflight"]


def test_preflight_git_bind_rejects_invalid_payload() -> None:
    client = AppHubClient(
        base_url="https://apphub.example",
        auth_client=FakeAuth(),
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={}))
        ),
    )

    with pytest.raises(AppHubHttpError) as caught:
        client.preflight_git_bind("Ab123")

    assert caught.value.code == "APPHUB-PROTOCOL"


def test_creation_scope_is_stable_and_separates_environment_and_owner() -> None:
    """请求作用域只存摘要，令牌刷新不改变主体，切账号和环境不能复用。"""
    auth = FakeAuth()
    client = AppHubClient(base_url="https://qa.example", auth_client=auth)
    try:
        original = client.creation_scope()
        assert client.creation_scope() == original
        auth.get_me = lambda: {"data": {"id": "43"}}
        assert client.creation_scope() != original
        auth.get_me = lambda: {"data": {"id": "42"}}
        client.api_base_url = "https://production.example/api/v1"
        assert client.creation_scope() != original
    finally:
        client.close()
