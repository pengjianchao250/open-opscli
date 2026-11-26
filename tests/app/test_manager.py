"""create、init、push 三命令业务编排测试。"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from opscli.app.domain.constants import (
    MCP_REST_API_BASE_URL_ENV_KEY,
)
from opscli.app.domain.exceptions import AppGitError, AppHubHttpError, AppProjectError
from opscli.app.domain.models import AppCreateRequest, SiteBinding
from opscli.app.services.binding import BindingStore
from opscli.app.services.creation_guard import CreationGuard
from opscli.app.services.manager import AppManager
from opscli.app.services.migration_contract import migration_release_fingerprint


def _repo_url(slug: str) -> str:
    return f"https://gitea.example/apps/{slug}.git"


class FakeClient:
    def __init__(self) -> None:
        self.closed = False
        self.create_payloads: list[dict] = []
        self.issue_calls: list[bool] = []
        self.preflight_calls: list[str] = []
        self.accessible_calls = 0
        self.detail_calls: list[str] = []
        self.git_calls: list[str] = []
        self.capacity_calls: list[str] = []
        self.capacity_error: AppHubHttpError | None = None
        self.scope = "qa-owner-1"
        self.guard_dir = TemporaryDirectory(prefix="opscli-create-test-")
        self.control_plane_url = "https://apphub.qa.aukeyit.com"
        self.api_base_url = "https://apphub.example/api/v1"
        self.env_calls: list[str] = []
        self.env_update_calls: list[tuple[str, dict[str, str]]] = []
        self.env_by_app: dict[str, dict[str, str]] = {}
        self.apps = {
            "Ab123": {
                "app_id": "Ab123",
                "slug": "sales-dashboard",
                "title": "销售看板",
                "status": "active",
                "repo_url": _repo_url("sales-dashboard"),
                "current_version": "v2",
                "url": "https://apps.example/sales-dashboard",
            }
        }
        self.accessible_slugs = ["sales-dashboard"]

    def creation_scope(self) -> str:
        """模拟稳定的账号与环境作用域。"""
        return self.scope

    def create_app(self, request_payload: dict) -> dict:
        self.create_payloads.append(request_payload)
        slug = request_payload["name"]
        detail = {
            "app_id": f"Ab{len(self.apps) + 1:03}",
            "slug": slug,
            "title": request_payload["title"],
            "status": "registered",
            "persistent_data_isolation": request_payload["persistent_data_isolation"],
            "repo_url": _repo_url(f"repo-{len(self.apps) + 1}"),
            "current_version": None,
            "url": None,
        }
        self.apps[detail["app_id"]] = detail
        if slug not in self.accessible_slugs:
            self.accessible_slugs.append(slug)
        response = {
            **detail,
            "git_username": "owner",
            "git_credential": {
                "username": "owner",
                "token": "one-time-secret",
                "token_hint": "12345678",
            },
        }
        return response

    def list_accessible_apps(self) -> dict:
        self.accessible_calls += 1
        return {
            "apps": [
                {
                    "app_id": detail["app_id"],
                    "slug": detail["slug"],
                    "title": detail["title"],
                    "status": detail["status"],
                }
                for detail in self.apps.values()
            ]
        }

    def get_app(self, app_id: str) -> dict:
        self.detail_calls.append(app_id)
        return dict(self.apps[app_id])

    def check_capacity_before_push(self, app_id: str) -> dict:
        self.capacity_calls.append(app_id)
        if self.capacity_error:
            raise self.capacity_error
        return {"allowed": True, "enabled": False, "status": "unavailable"}

    def get_git_config(self, app_id: str) -> dict:
        self.git_calls.append(app_id)
        return {
            "app_id": app_id,
            "repo_url": self.apps[app_id]["repo_url"],
            "default_branch": "master",
            "username": "owner",
            "bound": True,
        }

    def get_app_env(self, app_id: str) -> dict:
        self.env_calls.append(app_id)
        env = self.env_by_app.setdefault(
            app_id,
            {MCP_REST_API_BASE_URL_ENV_KEY: "https://mcp.ops.aukeyit.com"},
        )
        return {"env": dict(env), "platform_env": {"PORT": "8000"}}

    def update_app_env(self, app_id: str, env: dict[str, str]) -> dict:
        saved = dict(env)
        self.env_update_calls.append((app_id, saved))
        self.env_by_app[app_id] = saved
        return {"env": dict(saved), "platform_env": {"PORT": "8000"}}

    def preflight_git_bind(self, app_id: str) -> dict:
        self.preflight_calls.append(app_id)
        return {"repository_empty": True}

    def issue_git_credential(self, *, rotate: bool) -> dict:
        self.issue_calls.append(rotate)
        return {"username": "owner", "token": "rotated-secret", "token_hint": "87654321"}

    def close(self) -> None:
        self.closed = True


class FakeCredentialStore:
    def __init__(self, *, exists: bool = False) -> None:
        self.exists = exists
        self.erased: list[dict] = []
        self.saved: list[dict] = []

    def has_credential(self, root, *, repo_url, username, token_hint=None):
        return self.exists

    def save_credential(self, root, *, repo_url, username, token):
        self.saved.append(
            {"root": root, "repo_url": repo_url, "username": username, "token": token}
        )
        self.exists = True

    def erase_credential(self, root, *, repo_url, username):
        self.erased.append(
            {"root": root, "repo_url": repo_url, "username": username}
        )
        self.exists = False


class FakeGit:
    def __init__(
        self,
        *,
        pushed: bool = True,
        credential_valid: bool = True,
        tracked_files: tuple[str, ...] = (),
    ) -> None:
        self.init_calls: list[tuple[Path, dict]] = []
        self.push_calls: list[tuple[Path, dict]] = []
        self.probe_calls: list[tuple[Path, dict]] = []
        self.auth_probe_calls: list[tuple[Path, dict]] = []
        self.run_calls: list[tuple[Path, list[str], bool]] = []
        self.initialized_roots: set[Path] = set()
        self.pushed = pushed
        self.credential_valid = credential_valid
        self.tracked_files = tracked_files
        self.runner = self

    def run(self, root, args, check=False):
        self.run_calls.append((root, args, check))
        tracked_files = self.tracked_files
        if ":(exclude).env.example" in args:
            tracked_files = tuple(path for path in tracked_files if path != ".env.example")
        return SimpleNamespace(stdout="\n".join(tracked_files), stderr="", returncode=0)

    def origin_matches(self, root, **kwargs):
        return root in self.initialized_roots

    def probe_remote_branch(self, root, **kwargs):
        self.probe_calls.append((root, kwargs))
        if not self.credential_valid:
            raise AppGitError("GIT-002", "invalid credential")
        return "a" * 40

    def probe_remote_branch_with_basic_auth(self, root, **kwargs):
        self.auth_probe_calls.append((root, kwargs))
        return "a" * 40

    def initialize(self, root, **kwargs):
        self.init_calls.append((root, kwargs))
        self.initialized_roots.add(root)
        return {
            "git_created": len(self.init_calls) == 1,
            "remote_branch": "master",
            "remote_branch_sha": "a" * 40,
        }

    def push_all(self, root, **kwargs):
        self.push_calls.append((root, kwargs))
        return {
            "commit_sha": "b" * 40,
            "remote_commit_sha": "b" * 40,
            "committed": self.pushed,
            "pushed": self.pushed,
        }

def _manager(
    client: FakeClient,
    git: FakeGit,
    credentials: FakeCredentialStore | None = None,
) -> AppManager:
    return AppManager(
        client=client,
        creation_guard=CreationGuard(Path(client.guard_dir.name)),
        git_service=git,
        credential_store=credentials or FakeCredentialStore(exists=True),
    )


def _write_manifest(
    root: Path,
    *,
    app_id: str = "Tm123",
    title: str = "示例应用",
    sqlite: bool = False,
    include_runtime: bool = True,
) -> None:
    database = "database:\n  kind: sqlite\n  path: /data/app.db\n" if sqlite else ""
    runtime = "runtime: fastapi\n" if include_runtime else ""
    (root / "app.yaml").write_text(
        f"apiVersion: apps.aukeys/v1\napp_id: {app_id}\ntitle: {title}\n{database}"
        f"{runtime}",
        encoding="utf-8",
    )


def _write_migration_gate(root: Path, *, delivery_ready: bool = True) -> None:
    migration_id = "migration-manager"
    migration_dir = root / ".opscli" / "migration" / migration_id
    migration_dir.mkdir(parents=True, exist_ok=True)
    (root / ".opscli" / "project.json").write_text(
        json.dumps(
            {
                "origin_type": "migration_copy",
                "migration_id": migration_id,
                "source_root": str(root.parent / "source-project"),
            }
        ),
        encoding="utf-8",
    )
    for name, payload in {
        "copy-manifest.json": {},
        "startup-manifest.json": {"status": "ready"},
        "adaptation-manifest.json": {"status": "ready"},
        "migration.json": {
            "app_id": "Ab123",
            "phase": "push_ready",
            "delivery_ready": delivery_ready,
        },
    }.items():
        (migration_dir / name).write_text(json.dumps(payload), encoding="utf-8")
    (root / "server.js").write_text(
        'const port = Number(process.env.PORT || "8000");\n'
        'const healthPath = "/__apphub_healthz";\n',
        encoding="utf-8",
    )
    (root / "Dockerfile").write_text(
        "FROM node:22-alpine\n"
        "WORKDIR /app\n"
        "COPY . .\n"
        "EXPOSE 8000\n"
        'CMD ["node", "server.js"]\n',
        encoding="utf-8",
    )
    (root / ".gitignore").write_text(".opscli/\n/data/\n.env\n", encoding="utf-8")
    (root / ".dockerignore").write_text(".git\n.opscli\n/data/\n.env\n", encoding="utf-8")


def _write_migration_validation(root: Path, *, release_ready: bool = True) -> None:
    migration_id = "migration-manager"
    contracts = {
        name: {"passed": release_ready}
        for name in ("migration_integrity", "dual_runtime", "release_gate")
    }
    payload = {
        "schema_version": 1,
        "release_ready": release_ready,
        "contracts": contracts,
        "release_fingerprint": migration_release_fingerprint(root),
    }
    target = root / ".opscli" / "migration" / migration_id / "validation-manifest.json"
    target.write_text(json.dumps(payload), encoding="utf-8")


def test_create_only_creates_and_binds_application(tmp_path: Path) -> None:
    client = FakeClient()
    git = FakeGit()
    credentials = FakeCredentialStore()
    manager = _manager(client, git, credentials)
    _write_manifest(tmp_path)

    result = manager.create_app("新看板", path=tmp_path)
    assert not (tmp_path / "MIGRATION_ASSESSMENT.md").exists()

    assert len(client.create_payloads) == 1

    payload = client.create_payloads[0]
    assert payload["database"] == {"kind": "sqlite", "path": "/data/app.db"}
    assert "origin_type" not in payload
    assert "migration_id" not in payload
    assert "runtime" not in payload
    assert git.init_calls == []
    assert git.push_calls == []
    # 兼容旧服务响应，但 create 不再消费或保存内联 token。
    assert credentials.saved == []
    assert result["credential_saved"] is False
    binding_payload = json.loads(
        (tmp_path / ".opscli" / "app.json").read_text(encoding="utf-8")
    )
    assert binding_payload["schema_version"] == 4
    assert "template_repo_url" not in binding_payload
    assert result["app_name"] == "新看板"
    manifest = (tmp_path / "app.yaml").read_text(encoding="utf-8")
    assert f'app_id: "{result["app_id"]}"' in manifest
    assert "\nname:" not in manifest
    assert 'title: "新看板"' in manifest
    assert "runtime: fastapi" in manifest


def test_create_does_not_bind_when_server_isolation_differs(tmp_path: Path) -> None:
    client = FakeClient()
    original = client.create_app

    def mismatched(payload: dict) -> dict:
        return {**original(payload), "persistent_data_isolation": "N"}

    client.create_app = mismatched
    with pytest.raises(AppProjectError) as caught:
        _manager(client, FakeGit()).create_app("私有站点", path=tmp_path, persistent_data_isolation="Y")
    assert caught.value.code == "APPHUB-PROTOCOL"
    assert not (tmp_path / ".opscli" / "app.json").exists()


def test_migration_create_omits_database_without_changing_normal_default(tmp_path: Path) -> None:
    client = FakeClient()
    manager = _manager(client, FakeGit())

    manager.create_app("迁移应用", path=tmp_path, include_default_database=False)

    payload = client.create_payloads[0]
    assert "database" not in payload
    assert "origin_type" not in payload
    assert "migration_id" not in payload


def test_create_without_manifest_does_not_generate_one(tmp_path: Path) -> None:
    manager = _manager(FakeClient(), FakeGit(), FakeCredentialStore())

    manager.create_app("新应用", path=tmp_path)

    assert not (tmp_path / "app.yaml").exists()


def test_create_default_path_reuses_existing_binding(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "sales-dashboard"
    BindingStore().save(
        root,
        SiteBinding(
            app_id="Ab123",
            app_name="销售看板",
            slug="sales-dashboard",
            repo_url=_repo_url("sales-dashboard"),
            apphub_url="https://apphub.example/api/v1",
        ),
    )
    _write_manifest(root)
    client = FakeClient()
    monkeypatch.chdir(tmp_path)

    result = _manager(client, FakeGit()).create_app("sales-dashboard")

    assert client.create_payloads == []
    assert result["app_id"] == "Ab123"
    manifest = (root / "app.yaml").read_text(encoding="utf-8")
    assert 'app_id: "Ab123"' in manifest
    assert "\nname:" not in manifest
    assert 'title: "销售看板"' in manifest


def test_init_recovers_accessible_application_without_create(tmp_path: Path) -> None:
    app_root = tmp_path / "sales-dashboard"
    app_root.mkdir()
    client = FakeClient()
    git = FakeGit()

    result = _manager(client, git).init_git(app_root, app_id="Ab123")

    assert client.accessible_calls == 0
    assert client.create_payloads == []
    assert result["slug"] == "sales-dashboard"
    assert git.init_calls[0][1] == {
        "repo_url": _repo_url("sales-dashboard"),
        "branch": "master",
        "credential_username": "owner",
    }
    assert result["default_branch"] == "master"
    assert BindingStore().load(app_root).schema_version == 4
    assert client.preflight_calls == ["Ab123"]


def test_init_configures_missing_mcp_rest_env_and_preserves_existing_keys(
    tmp_path: Path,
) -> None:
    client = FakeClient()
    client.env_by_app["Ab123"] = {"EXISTING_KEY": "existing-value"}
    git = FakeGit()

    result = _manager(client, git).init_git(tmp_path, app_id="Ab123")

    assert client.env_calls == ["Ab123"]
    assert client.env_update_calls == [
        (
            "Ab123",
            {
                "EXISTING_KEY": "existing-value",
                MCP_REST_API_BASE_URL_ENV_KEY: "https://mcp.ops.aukeyit.com",
            },
        )
    ]
    assert result["runtime_env_status"] == "configured"
    assert result["runtime_env_updated"] is True
    assert git.init_calls


def test_init_preserves_existing_mismatched_mcp_rest_env(tmp_path: Path) -> None:
    client = FakeClient()
    client.env_by_app["Ab123"] = {
        MCP_REST_API_BASE_URL_ENV_KEY: "https://custom.example",
    }

    result = _manager(client, FakeGit()).init_git(tmp_path, app_id="Ab123")

    assert client.env_update_calls == []
    assert result["runtime_env_status"] == "mismatch_preserved"
    assert result["runtime_env_value"] == "https://custom.example"
    assert result["runtime_env_expected_value"] == "https://mcp.ops.aukeyit.com"


def test_init_uses_production_mcp_rest_env_mapping(tmp_path: Path) -> None:
    client = FakeClient()
    client.control_plane_url = "https://apphub.xenkee.com/"
    client.env_by_app["Ab123"] = {}

    result = _manager(client, FakeGit()).init_git(tmp_path, app_id="Ab123")

    assert client.env_update_calls[0][1][MCP_REST_API_BASE_URL_ENV_KEY] == (
        "https://ops.mcp.xenkee.com"
    )
    assert result["runtime_env_value"] == "https://ops.mcp.xenkee.com"


def test_repeated_init_does_not_repeat_app_env_update(tmp_path: Path) -> None:
    client = FakeClient()
    client.env_by_app["Ab123"] = {}
    manager = _manager(client, FakeGit())

    first = manager.init_git(tmp_path, app_id="Ab123")
    second = manager.init_git(tmp_path)

    assert first["runtime_env_status"] == "configured"
    assert second["runtime_env_status"] == "existing"
    assert len(client.env_update_calls) == 1


def test_push_backfills_missing_mcp_rest_env(tmp_path: Path) -> None:
    client = FakeClient()
    client.env_by_app["Ab123"] = {"EXISTING_KEY": "existing-value"}
    BindingStore().save(
        tmp_path,
        SiteBinding(
            app_id="Ab123",
            app_name="销售看板",
            slug="sales-dashboard",
            repo_url=_repo_url("sales-dashboard"),
            git_username="owner",
            apphub_url=client.api_base_url,
        ),
    )
    _write_manifest(tmp_path, app_id="Ab123")

    result = _manager(client, FakeGit()).push(tmp_path, message="补齐环境变量")

    assert result["runtime_env_status"] == "configured"
    assert client.env_update_calls[0][1] == {
        "EXISTING_KEY": "existing-value",
        MCP_REST_API_BASE_URL_ENV_KEY: "https://mcp.ops.aukeyit.com",
    }


def test_unknown_apphub_environment_stops_before_local_git_changes(tmp_path: Path) -> None:
    client = FakeClient()
    client.control_plane_url = "https://apphub.internal.example"
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).init_git(tmp_path, app_id="Ab123")

    assert caught.value.code == "APPHUB-ENVIRONMENT-UNSUPPORTED"
    assert client.env_calls == []
    assert git.init_calls == []


def test_invalid_app_env_payload_stops_before_local_git_changes(tmp_path: Path) -> None:
    client = FakeClient()
    client.get_app_env = lambda app_id: {"env": [], "platform_env": {}}
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).init_git(tmp_path, app_id="Ab123")

    assert caught.value.code == "APPHUB-PROTOCOL"
    assert git.init_calls == []


def test_init_requires_id_even_when_app_yaml_matches(tmp_path: Path) -> None:
    app_root = tmp_path / "local-worktree"
    app_root.mkdir()
    (app_root / "app.yaml").write_text(
        "name: sales-dashboard\ntitle: 销售看板\n",
        encoding="utf-8",
    )
    client = FakeClient()
    git = FakeGit()

    with pytest.raises(AppProjectError, match="未绑定"):
        _manager(client, git).init_git(app_root)

    assert client.create_payloads == []
    assert client.detail_calls == []
    assert client.accessible_calls == 0
    assert git.init_calls == []


def test_init_without_binding_does_not_create(tmp_path: Path) -> None:
    app_root = tmp_path / "inventory-dashboard"
    app_root.mkdir()
    client = FakeClient()
    client.accessible_slugs = []
    git = FakeGit()
    credentials = FakeCredentialStore()

    with pytest.raises(AppProjectError, match="未绑定"):
        _manager(client, git, credentials).init_git(app_root, app_slug="inventory-dashboard")

    assert client.create_payloads == []
    assert client.accessible_calls == 0
    assert client.issue_calls == []
    assert credentials.saved == []
    assert git.init_calls == []


def test_init_rejects_legacy_binding_even_with_explicit_id(tmp_path: Path) -> None:
    target = tmp_path / ".opscli" / "app.json"
    target.parent.mkdir()
    target.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "app_id": "Ab123",
                "site_name": "销售看板",
                "slug": "sales-dashboard",
                "repo_url": "https://gitea.example/legacy/apphub.git",
                "template_repo_url": "https://git.example/template.git",
                "template_branch": "main",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    client = FakeClient()
    git = FakeGit()
    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).init_git(tmp_path, app_id="Ab123")

    assert caught.value.code == "APP-BINDING-VERSION"
    assert client.detail_calls == []
    assert git.init_calls == []


def test_push_only_pushes_source_and_never_publishes(tmp_path: Path) -> None:
    BindingStore().save(
        tmp_path,
        SiteBinding(
            app_id="Ab123",
            app_name="销售看板",
            slug="sales-dashboard",
            repo_url=_repo_url("sales-dashboard"),
            git_username="owner",
            apphub_url="https://apphub.example/api/v1",
        ),
    )
    _write_manifest(tmp_path, app_id="Ab123", title="本地标题")
    client = FakeClient()
    git = FakeGit()
    git.initialized_roots.add(tmp_path)
    credentials = FakeCredentialStore()

    result = _manager(client, git, credentials).push(tmp_path, message="优化首页")

    assert client.issue_calls == []
    assert client.preflight_calls == []
    assert credentials.erased == []
    assert credentials.saved == []
    assert result["credential_refreshed"] is False
    assert git.push_calls[0][1]["message"] == "优化首页"
    assert git.push_calls[0][1]["branch"] == "master"
    assert "release_id" not in result
    assert "version" not in result
    assert result["message"] == (
        "推送成功；运营系统将自动部署并发布当前站点，"
        "您可以前往运营系统查看发布状态、或进行站点权限设置。"
    )
    assert "title: 本地标题" in (tmp_path / "app.yaml").read_text(encoding="utf-8")


def test_push_capacity_rejection_prevents_commit_and_remote_push(tmp_path: Path) -> None:
    BindingStore().save(
        tmp_path,
        SiteBinding(
            app_id="Ab123", app_name="销售看板", slug="sales-dashboard",
            repo_url=_repo_url("sales-dashboard"), git_username="owner",
            apphub_url="https://apphub.example/api/v1",
        ),
    )
    _write_manifest(tmp_path, app_id="Ab123", title="本地标题")
    client = FakeClient()
    client.capacity_error = AppHubHttpError("APP-CAPACITY-EXCEEDED", "容量超过限额，需申请更多容量")
    git = FakeGit()
    git.initialized_roots.add(tmp_path)

    with pytest.raises(AppHubHttpError) as caught:
        _manager(client, git).push(tmp_path, message="增加报表")

    assert caught.value.code == "APP-CAPACITY-EXCEEDED"
    assert client.capacity_calls == ["Ab123"]
    assert git.push_calls == []


def test_push_without_source_change_does_not_report_push_success(tmp_path: Path) -> None:
    BindingStore().save(
        tmp_path,
        SiteBinding(
            app_id="Ab123",
            app_name="销售看板",
            slug="sales-dashboard",
            repo_url=_repo_url("sales-dashboard"),
            git_username="owner",
            apphub_url="https://apphub.example/api/v1",
        ),
    )
    _write_manifest(tmp_path, app_id="Ab123")
    client = FakeClient()
    git = FakeGit(pushed=False)
    git.initialized_roots.add(tmp_path)

    result = _manager(client, git).push(tmp_path, message="检查最新源码")

    assert result["pushed"] is False
    assert result["message"] == "远端 master 已是最新源码，无需重复推送。"


def test_push_auto_refreshes_invalid_bound_credential(tmp_path: Path) -> None:
    BindingStore().save(
        tmp_path,
        SiteBinding(
            app_id="Ab123",
            app_name="销售看板",
            slug="sales-dashboard",
            repo_url=_repo_url("sales-dashboard"),
            git_username="owner",
            apphub_url="https://apphub.example/api/v1",
        ),
    )
    _write_manifest(tmp_path, app_id="Ab123")
    client = FakeClient()
    git = FakeGit(credential_valid=False)
    git.initialized_roots.add(tmp_path)
    credentials = FakeCredentialStore()

    result = _manager(client, git, credentials).push(tmp_path, message="优化首页")

    assert client.issue_calls == [True]
    assert credentials.erased[0]["username"] == "owner"
    assert credentials.saved[0]["token"] == "rotated-secret"
    assert result["credential_refreshed"] is True
    assert len(git.push_calls) == 1


def test_init_auto_refreshes_invalid_bound_credential(tmp_path: Path) -> None:
    client = FakeClient()
    git = FakeGit(credential_valid=False)
    credentials = FakeCredentialStore()

    result = _manager(client, git, credentials).init_git(tmp_path, app_id="Ab123")

    assert client.issue_calls == [True]
    assert credentials.erased[0]["username"] == "owner"
    assert credentials.saved[0]["token"] == "rotated-secret"
    assert git.auth_probe_calls[0][1]["token"] == "rotated-secret"
    assert result["credential_refreshed"] is True


def test_init_requests_initial_credential_for_private_repository(tmp_path: Path) -> None:
    """私有空仓库的伪装 404 应触发首次签发，不能提前报 GIT-010。"""
    client = FakeClient()
    original = client.get_git_config
    client.get_git_config = lambda app_id: {**original(app_id), "bound": False}
    git = FakeGit(credential_valid=False)
    credentials = FakeCredentialStore()

    result = _manager(client, git, credentials).init_git(tmp_path, app_id="Ab123")

    assert git.probe_calls[0][1]["repository_not_found_is_auth"] is True
    assert client.issue_calls == [False]
    assert credentials.erased[0]["username"] == "owner"
    assert credentials.saved[0]["token"] == "rotated-secret"
    assert result["credential_refreshed"] is True


def test_non_auth_git_failure_does_not_refresh_credential(tmp_path: Path) -> None:
    client = FakeClient()
    git = FakeGit()
    credentials = FakeCredentialStore()

    def fail_probe(root, **kwargs):
        raise AppGitError("GIT-010", "git service unavailable")

    git.probe_remote_branch = fail_probe

    with pytest.raises(AppGitError) as caught:
        _manager(client, git, credentials).init_git(tmp_path, app_id="Ab123")

    assert caught.value.code == "GIT-010"
    assert client.issue_calls == []
    assert credentials.erased == []
    assert credentials.saved == []


def test_preflight_failure_keeps_binding_manifest_and_git_unchanged(tmp_path: Path) -> None:
    client = FakeClient()
    client.preflight_git_bind = lambda app_id: (_ for _ in ()).throw(
        AppProjectError("GIT-BIND-CONFLICT", "remote is not empty")
    )
    git = FakeGit()
    credentials = FakeCredentialStore()
    _write_manifest(tmp_path)
    manifest_before = (tmp_path / "app.yaml").read_bytes()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git, credentials).init_git(tmp_path, app_id="Ab123")

    assert caught.value.code == "GIT-BIND-CONFLICT"
    assert not BindingStore().is_bound(tmp_path)
    assert (tmp_path / "app.yaml").read_bytes() == manifest_before
    assert credentials.saved == []
    assert git.init_calls == []


def test_issued_credential_failure_keeps_local_project_unchanged(tmp_path: Path) -> None:
    client = FakeClient()
    git = FakeGit(credential_valid=False)
    credentials = FakeCredentialStore()

    def fail_auth_probe(root, **kwargs):
        raise AppGitError("GIT-002", "issued credential rejected")

    git.probe_remote_branch_with_basic_auth = fail_auth_probe
    _write_manifest(tmp_path)
    manifest_before = (tmp_path / "app.yaml").read_bytes()

    with pytest.raises(AppGitError) as caught:
        _manager(client, git, credentials).init_git(tmp_path, app_id="Ab123")

    assert caught.value.code == "GIT-002"
    assert not BindingStore().is_bound(tmp_path)
    assert (tmp_path / "app.yaml").read_bytes() == manifest_before
    assert credentials.erased == []
    assert credentials.saved == []
    assert git.init_calls == []


def test_same_slug_and_case_sensitive_ids_keep_repositories_separate(tmp_path: Path) -> None:
    """同名应用只按 ID 读写，大小写不同也不能共享仓库。"""
    client = FakeClient()
    client.apps["ab123"] = {
        **client.apps["Ab123"], "app_id": "ab123", "repo_url": _repo_url("second-repo"),
    }
    git = FakeGit()
    manager = _manager(client, git)
    for index, app_id in enumerate(("Ab123", "ab123")):
        # Windows 目录不区分大小写，使用独立目录验证 ID 大小写隔离。
        root = tmp_path / f"project-{index}"
        root.mkdir()
        _write_manifest(root)
        manager.init_git(root, app_id=app_id)
        manager.push(root, message=f"修改 {app_id}")
        assert BindingStore().load(root).app_id == app_id
    assert [call[1]["repo_url"] for call in git.push_calls] == [
        _repo_url("sales-dashboard"), _repo_url("second-repo"),
    ]
    assert set(client.detail_calls) == {"Ab123", "ab123"}
    assert client.git_calls == ["Ab123", "Ab123", "ab123", "ab123"]
    assert client.accessible_calls == 0


@pytest.mark.parametrize("remote_id", [None, "wrong", "ab123"])
def test_wrong_or_missing_remote_id_never_changes_local_state(tmp_path: Path, remote_id) -> None:
    """返回缺 ID 或另一 ID 时，在修改文件、凭据和 Git 前拒绝。"""
    client = FakeClient()
    binding = SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
        apphub_url=client.api_base_url
    )
    target = BindingStore().save(tmp_path, binding)
    before = target.read_bytes()
    _write_manifest(tmp_path, app_id="Ab123")
    manifest = (tmp_path / "app.yaml").read_bytes()
    client.apps["Ab123"]["app_id"] = remote_id
    git = FakeGit()
    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="修改")
    assert caught.value.code == "APPHUB-PROTOCOL"
    assert target.read_bytes() == before
    assert (tmp_path / "app.yaml").read_bytes() == manifest
    assert git.init_calls == git.push_calls == client.git_calls == []


def test_push_missing_binding_does_not_contact_remote(tmp_path: Path) -> None:
    """push 缺绑定时不得隐式登记应用。"""
    client = FakeClient()
    with pytest.raises(AppProjectError) as caught:
        _manager(client, FakeGit()).push(tmp_path, message="修改")
    assert caught.value.code == "APP-NOT-BOUND"
    assert client.detail_calls == client.create_payloads == []


def test_push_requires_manifest_before_remote_or_git(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="修改")

    assert caught.value.code == "APP-MANIFEST-NOT-FOUND"
    assert client.detail_calls == client.git_calls == []
    assert git.init_calls == git.push_calls == []


def test_push_rejects_sqlite_without_apphub_compose_before_remote_or_git(
    tmp_path: Path,
) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_manifest(
        tmp_path,
        app_id="Ab123",
        title="销售看板",
        sqlite=True,
        include_runtime=False,
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="修改")

    assert caught.value.code == "APP-COMPOSE-REQUIRED"
    assert caught.value.detail == {
        "required_file": "compose.apphub.yaml",
        "database_kind": "sqlite",
    }
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_push_accepts_sqlite_with_apphub_compose(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_manifest(
        tmp_path,
        app_id="Ab123",
        title="销售看板",
        sqlite=True,
        include_runtime=False,
    )
    (tmp_path / "compose.apphub.yaml").write_text("services: {}\n", encoding="utf-8")
    git = FakeGit()

    result = _manager(client, git).push(tmp_path, message="修改")

    assert result["pushed"] is True
    assert client.detail_calls == ["Ab123"]
    assert len(git.push_calls) == 1


def test_push_without_database_does_not_require_apphub_compose(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    git = FakeGit()

    result = _manager(client, git).push(tmp_path, message="修改")

    assert result["pushed"] is True
    assert client.detail_calls == ["Ab123"]
    assert len(git.push_calls) == 1


def test_migration_push_rejects_incomplete_adaptation_before_remote(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path, delivery_ready=False)
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-GATE"
    assert client.detail_calls == client.git_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_still_requires_unified_app_manifest(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-RELEASE-GATE"
    assert client.detail_calls == client.git_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_rejects_sqlite_without_apphub_compose(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path,
        app_id="Ab123",
        title="销售看板",
        sqlite=True,
        include_runtime=False,
    )
    _write_migration_validation(tmp_path)
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-RELEASE-GATE"
    assert "compose.apphub.yaml" in caught.value.detail["detail"]["missing"]
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_allows_tracked_env_example(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    _write_migration_validation(tmp_path)
    git = FakeGit(tracked_files=(".env.example",))

    result = _manager(client, git).push(tmp_path, message="迁移交付")

    assert result["pushed"] is True
    assert ":(exclude).env.example" in git.run_calls[0][1]
    assert len(git.push_calls) == 1


def test_migration_push_still_rejects_tracked_environment_file(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    _write_migration_validation(tmp_path)
    git = FakeGit(tracked_files=(".env.example", ".env.local"))

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-SENSITIVE"
    assert caught.value.detail == {"tracked": [".env.local"]}
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_rejects_corepack_parent_directory_mismatch(
    tmp_path: Path,
) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text(
        json.dumps({"packageManager": "pnpm@10.15.0"}), encoding="utf-8"
    )
    (tmp_path / "Dockerfile").write_text(
        "FROM node:22-alpine AS frontend-build\n"
        "WORKDIR /app\n"
        "RUN corepack enable\n"
        "COPY frontend/package.json frontend/pnpm-lock.yaml ./frontend/\n"
        "RUN pnpm --dir frontend install && pnpm --dir frontend build\n",
        encoding="utf-8",
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-BUILD-CONTRACT"
    assert caught.value.detail["reason"] == "corepack_context_mismatch"
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_rejects_root_relative_browser_urls(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(
        '<link rel="stylesheet" href="/styles.css">', encoding="utf-8"
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-PUBLIC-PATH"
    assert caught.value.detail["reason"] == "root_relative_public_url"
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_rejects_unpacked_runtime_snapshot(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    snapshot = tmp_path / "public" / "dashboard" / "data"
    snapshot.mkdir(parents=True)
    (snapshot / "report.json").write_text('{"status":"ready"}', encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "server.py").write_text(
        'STATIC_DATA_ROOT = PROJECT_ROOT / "public" / "dashboard" / "data"\n',
        encoding="utf-8",
    )
    (tmp_path / ".gitignore").write_text("/data/\n", encoding="utf-8")
    (tmp_path / ".dockerignore").write_text("/data/\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.12-slim AS runtime\nCOPY scripts ./scripts\n",
        encoding="utf-8",
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-RUNTIME-ASSET"
    assert caught.value.detail["reason"] == "runtime_snapshot_not_packaged"
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_requires_validation_manifest(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-VALIDATION"
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_user_isolation_migration_push_requires_legacy_data_decision(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    state_path = tmp_path / ".opscli" / "migration" / "migration-manager" / "migration.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["persistent_data_isolation"] = "Y"
    state["legacy_data_disposition"] = "pending"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    _write_manifest(tmp_path, app_id="Ab123", title="销售看板", include_runtime=False)
    _write_migration_validation(tmp_path)
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-LEGACY-DATA"
    assert git.push_calls == []


def test_migration_push_rejects_failed_validation_contract(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    _write_migration_validation(tmp_path, release_ready=False)
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-VALIDATION"
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_migration_push_rejects_stale_validation_fingerprint(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    _write_migration_validation(tmp_path)
    (tmp_path / "server.js").write_text(
        'const port = Number(process.env.PORT || "8000");\n'
        'const healthPath = "/__apphub_healthz";\n'
        "const value = 2;\n",
        encoding="utf-8",
    )
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="迁移交付")

    assert caught.value.code == "APP-MIGRATION-VALIDATION-STALE"
    assert client.detail_calls == client.git_calls == client.env_calls == []
    assert git.init_calls == git.push_calls == []


def test_normal_push_does_not_apply_migration_frontend_build_contract(
    tmp_path: Path,
) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_manifest(tmp_path, app_id="Ab123", title="销售看板")
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text(
        json.dumps({"packageManager": "pnpm@10.15.0"}), encoding="utf-8"
    )
    (tmp_path / "Dockerfile").write_text(
        "FROM node:22-alpine AS frontend-build\n"
        "WORKDIR /app\n"
        "RUN corepack enable\n"
        "COPY frontend/package.json frontend/pnpm-lock.yaml ./frontend/\n"
        "RUN pnpm --dir frontend install && pnpm --dir frontend build\n",
        encoding="utf-8",
    )
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(
        '<link rel="stylesheet" href="/styles.css">', encoding="utf-8"
    )
    snapshot = tmp_path / "public" / "dashboard" / "data"
    snapshot.mkdir(parents=True)
    (snapshot / "report.json").write_text('{"status":"ready"}', encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "server.py").write_text(
        'STATIC_DATA_ROOT = PROJECT_ROOT / "public" / "dashboard" / "data"\n',
        encoding="utf-8",
    )
    git = FakeGit()

    result = _manager(client, git).push(tmp_path, message="普通项目交付")

    assert result["pushed"] is True
    assert client.detail_calls == ["Ab123"]
    assert len(git.push_calls) == 1


def test_migration_push_uses_normal_identity_gate_after_local_gate(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    _write_migration_gate(tmp_path)
    _write_manifest(
        tmp_path, app_id="Ab123", title="销售看板", include_runtime=False
    )
    _write_migration_validation(tmp_path)
    git = FakeGit()

    result = _manager(client, git).push(tmp_path, message="迁移交付")

    assert result["pushed"] is True
    assert client.detail_calls == ["Ab123"]
    assert len(git.push_calls) == 1


@pytest.mark.parametrize(
    ("content", "code"),
    (
        ("apiVersion: apps.aukeys/v1\napp_id: Cd456\n", "APP-IDENTITY-MISMATCH"),
        (
            "apiVersion: apps.aukeys/v1\napp_id: Ab123\nname: sales-dashboard\n",
            "APP-MANIFEST-LEGACY-NAME",
        ),
    ),
)
def test_push_rejects_invalid_manifest_before_remote_or_git(
    tmp_path: Path,
    content: str,
    code: str,
) -> None:
    client = FakeClient()
    BindingStore().save(
        tmp_path,
        SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
            apphub_url=client.api_base_url
        ),
    )
    (tmp_path / "app.yaml").write_text(content, encoding="utf-8")
    git = FakeGit()

    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).push(tmp_path, message="修改")

    assert caught.value.code == code
    assert client.detail_calls == client.git_calls == []
    assert git.init_calls == git.push_calls == []


def test_create_timeout_blocks_automatic_retry_but_allows_explicit_retry(tmp_path: Path) -> None:
    """响应丢失后默认不再发送 POST，人工明确重试可复用原目录。"""
    client = FakeClient()
    original = client.create_app
    observed_keys = []

    def timeout_after_create(payload):
        state = json.loads(
            (tmp_path / ".opscli" / "creation.json").read_text(encoding="utf-8")
        )
        observed_keys.append(state["key"])
        original(payload)
        raise TimeoutError("响应丢失")

    client.create_app = timeout_after_create
    with pytest.raises(AppProjectError) as failed:
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path)
    assert failed.value.code == "APP-CREATE-RESULT-UNKNOWN"
    client.create_app = original
    with pytest.raises(AppProjectError) as blocked:
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path)
    assert blocked.value.code == "APP-CREATE-RETRY-REQUIRES-USER"
    assert len(client.create_payloads) == 1
    result = _manager(client, FakeGit()).create_app(
        "新应用", path=tmp_path, retry_create=True,
    )
    assert len(client.apps) == 3
    assert result["app_id"] == "Ab003"
    state = json.loads((tmp_path / ".opscli" / "creation.json").read_text(encoding="utf-8"))
    assert observed_keys == [state["key"]]
    assert state["completed"] is True
    assert state["app_id"] == result["app_id"]
    assert "secret" not in json.dumps(state)


@pytest.mark.parametrize("changed", ["request", "scope"])
def test_pending_create_rejects_changed_request_or_scope(tmp_path: Path, changed: str) -> None:
    """失败创建的请求内容、账号或环境变化时不能复用键发送。"""
    client = FakeClient()
    def fail(payload):
        raise TimeoutError("发送失败")
    client.create_app = fail
    with pytest.raises(AppProjectError):
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path)
    if changed == "scope":
        client.scope = "production-owner-2"
    with pytest.raises(AppProjectError) as caught:
        _manager(client, FakeGit()).create_app("不同名称" if changed == "request" else "新应用", path=tmp_path)
    assert caught.value.code == "APP-CREATE-CONFLICT"


def test_pending_create_rejects_changed_isolation_choice(tmp_path: Path) -> None:
    client = FakeClient()
    client.create_app = lambda payload: (_ for _ in ()).throw(TimeoutError("发送失败"))
    with pytest.raises(AppProjectError):
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path, persistent_data_isolation="Y")
    with pytest.raises(AppProjectError) as caught:
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path, persistent_data_isolation="N")
    assert caught.value.code == "APP-CREATE-CONFLICT"


def test_abandon_uncreated_request_archives_intent_and_allows_new_choice(tmp_path: Path) -> None:
    client = FakeClient()
    original_create = client.create_app
    client.create_app = lambda payload: (_ for _ in ()).throw(TimeoutError("发送失败"))
    manager = _manager(client, FakeGit())
    with pytest.raises(AppProjectError):
        manager.create_app("新应用", path=tmp_path, persistent_data_isolation="Y")

    with pytest.raises(AppProjectError) as unconfirmed:
        manager.abandon_creation("新应用", path=tmp_path, confirmed_not_created=False)
    assert unconfirmed.value.code == "APP-CREATE-NOT-CONFIRMED"
    assert (tmp_path / ".opscli" / "creation.json").exists()

    result = manager.abandon_creation("新应用", path=tmp_path, confirmed_not_created=True)
    assert not (tmp_path / ".opscli" / "creation.json").exists()
    assert Path(result["archive_path"]).is_file()
    assert len(client.create_payloads) == 0

    client.create_app = original_create
    created = manager.create_app("新应用", path=tmp_path, persistent_data_isolation="N")
    assert created["app_id"]
    assert client.create_payloads[0]["persistent_data_isolation"] == "N"


def test_abandon_creation_rejects_existing_binding(tmp_path: Path) -> None:
    client = FakeClient()
    manager = _manager(client, FakeGit())
    manager.create_app("新应用", path=tmp_path)
    with pytest.raises(AppProjectError) as caught:
        manager.abandon_creation("新应用", path=tmp_path, confirmed_not_created=True)
    assert caught.value.code == "APP-ALREADY-BOUND"


def test_successful_new_directories_same_slug_create_distinct_apps(tmp_path: Path) -> None:
    """创建成功后仍允许用户在新目录明确新建同名应用。"""
    client = FakeClient()
    manager = _manager(client, FakeGit())
    a = manager.create_app("同名应用", path=tmp_path / "a")
    b = manager.create_app("同名应用", path=tmp_path / "b")
    assert a["slug"] == b["slug"]
    assert a["app_id"] != b["app_id"]
    assert a["repo_url"] != b["repo_url"]
    state_a = json.loads((tmp_path / "a" / ".opscli" / "creation.json").read_text())
    state_b = json.loads((tmp_path / "b" / ".opscli" / "creation.json").read_text())
    assert state_a["key"] != state_b["key"]


def test_create_502_blocks_other_directory_and_replaces_retry_hint(tmp_path: Path) -> None:
    client = FakeClient()
    original = client.create_app

    def fail_after_registration(payload):
        original(payload)
        raise AppHubHttpError(
            "HTTP-502", "AppHub 请求失败（HTTP 502）。",
            fix_hint="AppHub 上游暂不可用，请稍后幂等重试。",
            request_id="req-502",
        )

    client.create_app = fail_after_registration
    first = tmp_path / "first"
    with pytest.raises(AppHubHttpError) as failed:
        _manager(client, FakeGit()).create_app("同名应用", path=first)
    assert failed.value.code == "HTTP-502"
    assert failed.value.request_id == "req-502"
    assert failed.value.detail["target_root"] == str(first)
    assert "幂等重试" not in failed.value.fix_hint
    assert "--retry-create" in failed.value.fix_hint

    client.create_app = original
    with pytest.raises(AppProjectError) as blocked:
        _manager(client, FakeGit()).create_app("同名应用", path=tmp_path / "second")
    assert blocked.value.code == "APP-CREATE-PENDING-ELSEWHERE"
    with pytest.raises(AppProjectError) as bypass:
        _manager(client, FakeGit()).create_app(
            "同名应用", path=tmp_path / "second", retry_create=True,
        )
    assert bypass.value.code == "APP-CREATE-NO-PENDING-RETRY"
    assert len(client.create_payloads) == 1

    retried = _manager(client, FakeGit()).create_app(
        "同名应用", path=first, retry_create=True,
    )
    assert retried["app_id"] == "Ab003"
    assert len(client.create_payloads) == 2
    new = _manager(client, FakeGit()).create_app("同名应用", path=tmp_path / "second")
    assert new["app_id"] == "Ab004"


def test_explicit_retry_failure_keeps_guard(tmp_path: Path) -> None:
    client = FakeClient()
    attempts = []

    def fail(payload):
        attempts.append(payload)
        raise AppHubHttpError("HTTP-502", "资源准备失败")

    client.create_app = fail
    manager = _manager(client, FakeGit())
    with pytest.raises(AppHubHttpError):
        manager.create_app("新应用", path=tmp_path)
    with pytest.raises(AppHubHttpError):
        manager.create_app("新应用", path=tmp_path, retry_create=True)
    with pytest.raises(AppProjectError) as blocked:
        manager.create_app("新应用", path=tmp_path)
    assert blocked.value.code == "APP-CREATE-RETRY-REQUIRES-USER"
    assert len(attempts) == 2


def test_retry_flag_requires_pending_creation(tmp_path: Path) -> None:
    client = FakeClient()
    with pytest.raises(AppProjectError) as caught:
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path, retry_create=True)
    assert caught.value.code == "APP-CREATE-NO-PENDING-RETRY"
    assert client.create_payloads == []


def test_legacy_unfinished_creation_requires_explicit_retry(tmp_path: Path) -> None:
    client = FakeClient()
    BindingStore().prepare_creation(
        tmp_path, AppCreateRequest.from_app_name("新应用").to_dict(), scope=client.scope,
    )
    with pytest.raises(AppProjectError) as blocked:
        _manager(client, FakeGit()).create_app("新应用", path=tmp_path)
    assert blocked.value.code == "APP-CREATE-RETRY-REQUIRES-USER"
    assert client.create_payloads == []

    result = _manager(client, FakeGit()).create_app(
        "新应用", path=tmp_path, retry_create=True,
    )
    assert result["app_id"] == "Ab002"
    assert len(client.create_payloads) == 1


@pytest.mark.parametrize("legacy_id", [None, "sales-dashboard", "sales"])
def test_explicit_id_does_not_replace_untrusted_binding(tmp_path: Path, legacy_id) -> None:
    """只要 binding 文件存在且非法，即使显式提供 ID 也必须停止。"""
    client = FakeClient()
    payload = SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).migrated(
        apphub_url=client.api_base_url
    ).to_dict()
    payload["app_id"] = legacy_id
    payload["site_id"] = "legacy-id"
    if legacy_id == "sales":
        payload["slug"] = "sales"
    target = tmp_path / ".opscli" / "app.json"
    target.parent.mkdir()
    target.write_text(json.dumps(payload), encoding="utf-8")
    manager = _manager(client, FakeGit())
    with pytest.raises(AppProjectError):
        manager.init_git(tmp_path)
    assert client.detail_calls == []
    with pytest.raises(AppProjectError):
        manager.init_git(tmp_path, app_id="Ab123")
    assert client.detail_calls == []


def test_bound_project_rejects_another_environment_before_network(tmp_path: Path) -> None:
    """同一公开 ID 出现在另一控制面时，不覆盖原仓库。"""
    client = FakeClient()
    manager = _manager(client, FakeGit())
    manager.init_git(tmp_path, app_id="Ab123")
    client.api_base_url = "https://production.example/api/v1"
    client.detail_calls.clear()
    with pytest.raises(AppProjectError) as caught:
        manager.init_git(tmp_path, app_id="Ab123")
    assert caught.value.code == "APP-BINDING-ENVIRONMENT"
    assert client.detail_calls == []


def test_binding_without_environment_is_rejected_before_network(tmp_path: Path) -> None:
    """schema v4 缺少环境标识时立即停止，不允许显式恢复覆盖。"""
    client = FakeClient()
    payload = SiteBinding.from_app_detail("销售看板", client.apps["Ab123"]).to_dict()
    target = tmp_path / ".opscli" / "app.json"
    target.parent.mkdir()
    target.write_text(json.dumps(payload), encoding="utf-8")
    manager = _manager(client, FakeGit())
    with pytest.raises(AppProjectError) as caught:
        manager.init_git(tmp_path, app_id="Ab123")
    assert caught.value.code == "APP-BINDING-INVALID"
    assert client.git_calls == []


def test_completed_creation_does_not_recreate_after_binding_loss(tmp_path: Path) -> None:
    """已完成意图丢失绑定时仍拒绝新建，保留明确恢复的 ID。"""
    client = FakeClient()
    manager = _manager(client, FakeGit())
    result = manager.create_app("新应用", path=tmp_path)
    binding_path = tmp_path / ".opscli" / "app.json"
    binding_path.rename(binding_path.with_suffix(".backup"))
    with pytest.raises(AppProjectError) as caught:
        manager.create_app("新应用", path=tmp_path)
    assert caught.value.code == "APP-NOT-BOUND"
    assert result["app_id"] in str(caught.value)
    assert len(client.create_payloads) == 1


@pytest.mark.parametrize("config_id", [None, "ab123"])
def test_git_config_requires_matching_id_before_local_changes(tmp_path: Path, config_id) -> None:
    """Git 配置缺失 ID 或指向另一应用时不写绑定、不碰仓库。"""
    client = FakeClient()
    original = client.get_git_config
    client.get_git_config = lambda app_id: {**original(app_id), "app_id": config_id}
    git = FakeGit()
    with pytest.raises(AppProjectError) as caught:
        _manager(client, git).init_git(tmp_path, app_id="Ab123")
    assert caught.value.code == "APPHUB-PROTOCOL"
    assert not BindingStore().is_bound(tmp_path)
    assert git.init_calls == []


def test_confirmed_id_equal_to_slug_remains_usable(tmp_path: Path) -> None:
    """明确恢复后的五位同值 ID/slug 不再被当成历史 fallback。"""
    client = FakeClient()
    client.apps["sales"] = {**client.apps["Ab123"], "app_id": "sales", "slug": "sales"}
    manager = _manager(client, FakeGit())
    _write_manifest(tmp_path)
    manager.init_git(tmp_path, app_id="sales")
    assert manager.push(tmp_path, message="修改")["app_id"] == "sales"
