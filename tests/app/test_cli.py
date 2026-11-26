"""opscli app 命令树注册测试。"""

import json
from pathlib import Path

from typer.main import get_command
from typer.testing import CliRunner

from opscli.cli import app
from opscli.app.commands.cli import _emit


def _json_output(output: str) -> dict:
    start = output.find("{\n")
    assert start >= 0
    payload, _ = json.JSONDecoder().raw_decode(output[start:])
    return payload


def test_app_exposes_expected_commands() -> None:
    root_command = get_command(app)
    # 懒加载：顶级 commands 不再急切持有子命令组，经 get_command 按需物化
    app_command = root_command.get_command(None, "app")

    assert set(app_command.list_commands(None)) == {
        "create",
            "abandon-create",
        "ensure-git",
        "clone-template",
        "init",
        "dev",
        "dev-status",
        "push",
        "migrate",
        "deployment",
    }
    migrate_command = app_command.get_command(None, "migrate")
    assert set(migrate_command.commands) == {
        "start",
        "status",
        "resume",
            "select-isolation",
        "select-legacy-data",
        "scan-startup",
        "verify",
        "convert-legacy",
    }
    assert set(app_command.get_command(None, "deployment").commands) == {"wait"}


def test_push_wait_json_reports_one_final_deployment_result(monkeypatch) -> None:
    class FakeManager:
        def push(self, path, *, message, wait, timeout):
            assert (message, wait, timeout) == ("publish", True, 1200)
            return {
                "pushed": True, "commit_sha": "a" * 40,
                "deployment": {
                    "status": "healthy", "is_current_release": True,
                    "entry_url": "https://ops.example/iframeEntry?menuId=apphub:Ab123",
                },
            }

        def close(self):
            pass

    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)
    result = CliRunner().invoke(app, ["app", "push", ".", "-m", "publish", "--wait", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["data"]["deployment"]["status"] == "healthy"
    assert payload["data"]["deployment"]["entry_url"].endswith("apphub:Ab123")


def test_healthy_deployment_text_shows_preview_address(capsys) -> None:
    url = "https://ops.example/iframeEntry?menuId=apphub:Ab123"
    _emit({
        "success": True, "data": {"deployment": {
            "status": "healthy", "is_current_release": True,
            "entry_url": url,
        }},
    }, json_output=False)
    assert capsys.readouterr().out.strip() == f"预览地址：{url}"


def test_migration_text_shows_user_isolation_next_steps_only_when_present(capsys) -> None:
    _emit({
        "success": True,
        "command": "app migrate status",
        "data": {
            "persistent_data_isolation": "Y",
            "user_isolation_guidance": {
                "summary": "需要核查目标副本的数据读写隔离。",
                "data_locations": ["data"],
                "public_snapshot_locations": ["public/report/data"],
                "next_steps": [{"code": "inventory_data", "action": "盘点业务数据归属。"}],
                "resume_command": 'opscli app migrate resume --target "target" --json',
                "verify_command": 'opscli app migrate verify --target "target" --json',
            },
        },
    }, json_output=False)
    output = capsys.readouterr().out
    assert "需要核查目标副本的数据读写隔离。" in output
    assert "1. 盘点业务数据归属。" in output
    assert "检测到的本地数据目录：data" in output
    assert "检测到的公开快照目录：public/report/data" in output
    assert 'opscli app migrate resume --target "target" --json' in output
    assert 'opscli app migrate verify --target "target" --json' in output

    _emit({
        "success": True,
        "command": "app create",
        "data": {"persistent_data_isolation": "N"},
    }, json_output=False)
    assert "盘点业务数据归属" not in capsys.readouterr().out


def test_migration_text_shows_only_available_follow_up_replies(capsys) -> None:
    _emit({
        "success": True, "command": "app migrate status",
        "data": {"follow_up": {"stage": "needs_validation", "actions": [
            {"reply": "启动当前项目", "description": "在本地预览和调试。"},
            {"reply": "继续验证当前迁移项目", "description": "继续完成验证。"},
        ]}},
    }, json_output=False)
    output = capsys.readouterr().out
    assert "可回复 `启动当前项目`" in output
    assert "可回复 `继续验证当前迁移项目`" in output
    assert "推送当前项目" not in output

    _emit({
        "success": True, "command": "app create",
        "data": {"follow_up": {"actions": [{"reply": "推送当前项目"}]}},
    }, json_output=False)
    assert "推送当前项目" not in capsys.readouterr().out


def test_migration_text_shows_only_two_legacy_data_choices(capsys) -> None:
    _emit({
        "success": True, "command": "app migrate status",
        "data": {
            "legacy_data_question": "源项目的旧业务数据迁移后由谁继承？",
            "legacy_data_choices": [
                {"code": "creator_only", "label": "仅创建人继承", "description": "其他成员从空数据开始。"},
                {"code": "none", "label": "全部不继承", "description": "旧数据留在本地。"},
            ],
        },
    }, json_output=False)
    output = capsys.readouterr().out
    assert "仅创建人继承" in output
    assert "全部不继承" in output
    assert "指定成员" not in output


def test_failed_deployment_text_lists_two_independent_files(capsys) -> None:
    _emit({
        "success": True, "data": {"deployment": {
            "status": "failed", "error_code": "BUILD-FAILED", "error_summary": "构建失败",
            "deployment_id": "dep-7",
            "build_log_attachment": {"path": "C:/logs/build.log"},
            "diagnosis_attachment": {"path": "C:/logs/diagnosis.log"},
        }},
    }, json_output=False)
    output = capsys.readouterr().out
    assert "完整构建日志：C:/logs/build.log" in output
    assert "发布诊断：C:/logs/diagnosis.log" in output


def test_migrate_start_forwards_paths_and_id(monkeypatch) -> None:
    captured = {}

    class FakeMigrationService:
        def start(self, source, target_root, *, app_name=None, migration_id=None, persistent_data_isolation="N"):
            captured.update(
                source=source,
                target_root=target_root,
                app_name=app_name,
                migration_id=migration_id,
                persistent_data_isolation=persistent_data_isolation,
            )
            return {"migration_id": migration_id, "phase": "initialized"}

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.MigrationService", FakeMigrationService)
    result = CliRunner().invoke(
        app,
        [
            "app",
            "migrate",
            "start",
            "--source",
            "legacy",
            "--target-root",
            "target",
            "--app-name",
            "项目十部-v31",
            "--migration-id",
            "migration-demo",
            "--persistent-data-isolation",
            "Y",
            "--json",
        ],
    )

    assert result.exit_code == 0
    assert str(captured["source"]) == "legacy"
    assert str(captured["target_root"]) == "target"
    assert captured["app_name"] == "项目十部-v31"
    assert captured["migration_id"] == "migration-demo"
    assert captured["persistent_data_isolation"] == "Y"
    assert _json_output(result.output)["command"] == "app migrate start"


def test_migrate_start_requires_isolation_choice() -> None:
    result = CliRunner().invoke(
        app, ["app", "migrate", "start", "--source", "legacy", "--json"],
    )
    assert result.exit_code != 0
    assert "--persistent-data-isolation" in result.output


def test_migrate_select_isolation_forwards_choice(monkeypatch) -> None:
    captured = {}

    class FakeMigrationService:
        def select_isolation(self, target, *, persistent_data_isolation, migration_id=None):
            captured.update(target=target, isolation=persistent_data_isolation)
            return {"persistent_data_isolation": persistent_data_isolation}

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.MigrationService", FakeMigrationService)
    result = CliRunner().invoke(
        app,
        ["app", "migrate", "select-isolation", "--target", "target",
         "--persistent-data-isolation", "Y", "--json"],
    )
    assert result.exit_code == 0
    assert str(captured["target"]) == "target"
    assert captured["isolation"] == "Y"


def test_migrate_select_legacy_data_forwards_decision(monkeypatch) -> None:
    captured = {}

    class FakeMigrationService:
        def select_legacy_data(self, target, *, disposition, migration_id=None):
            captured.update(target=target, disposition=disposition)
            return {"legacy_data_disposition": disposition}

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.MigrationService", FakeMigrationService)
    result = CliRunner().invoke(app, [
        "app", "migrate", "select-legacy-data", "--target", "target",
        "--disposition", "creator_only", "--json",
    ])
    assert result.exit_code == 0
    assert captured == {"target": Path("target"), "disposition": "creator_only"}


def test_abandon_create_requires_explicit_no_app_confirmation(monkeypatch) -> None:
    captured = {}

    class FakeManager:
        def abandon_creation(self, app_name, *, path, confirmed_not_created):
            captured.update(name=app_name, path=path, confirmed=confirmed_not_created)
            return {"archive_path": "archived.json"}

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)
    missing = CliRunner().invoke(app, ["app", "abandon-create", "新应用", "--path", "target"])
    assert missing.exit_code != 0
    result = CliRunner().invoke(
        app, ["app", "abandon-create", "新应用", "--path", "target",
              "--confirmed-not-created", "--json"],
    )
    assert result.exit_code == 0
    assert captured == {"name": "新应用", "path": Path("target"), "confirmed": True}


def test_migrate_verify_returns_stable_error_envelope(monkeypatch) -> None:
    class FakeMigrationService:
        def verify(self, target, *, migration_id=None):
            from opscli.app.domain.exceptions import AppProjectError

            raise AppProjectError(
                "APP-MIGRATION-GATE",
                "迁移复制校验未通过",
                detail={"checks": {"source_unchanged": False}},
            )

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.MigrationService", FakeMigrationService)
    result = CliRunner().invoke(
        app,
        ["app", "migrate", "verify", "--target", ".", "--json"],
    )

    assert result.exit_code == 1
    payload = _json_output(result.output)
    assert payload["error"]["code"] == "APP-MIGRATION-GATE"
    assert payload["error"]["detail"]["checks"]["source_unchanged"] is False


def test_migrate_resume_forwards_target_and_id(monkeypatch) -> None:
    captured = {}

    class FakeMigrationService:
        def resume(self, target, *, migration_id=None, retry_create=False):
            captured.update(target=target, migration_id=migration_id, retry_create=retry_create)
            return {"migration_id": migration_id, "delivery_ready": True}

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.MigrationService", FakeMigrationService)
    result = CliRunner().invoke(
        app,
        [
            "app",
            "migrate",
            "resume",
            "--target",
            "target",
            "--migration-id",
            "migration-demo",
            "--retry-create",
            "--json",
        ],
    )

    assert result.exit_code == 0
    assert str(captured["target"]) == "target"
    assert captured["migration_id"] == "migration-demo"
    assert captured["retry_create"] is True
    assert _json_output(result.output)["command"] == "app migrate resume"


def test_create_forwards_explicit_retry_flag(monkeypatch) -> None:
    captured = {}

    class FakeManager:
        def create_app(self, app_name, *, path=None, persistent_data_isolation="N", retry_create=False):
            captured.update(name=app_name, path=path, persistent_data_isolation=persistent_data_isolation, retry_create=retry_create)
            return {"app_id": "Ab123"}

        def close(self):
            return None

    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)
    result = CliRunner().invoke(
        app, ["app", "create", "新应用", "--path", "target", "--persistent-data-isolation", "Y", "--retry-create", "--json"],
    )
    assert result.exit_code == 0
    assert captured == {"name": "新应用", "path": Path("target"), "persistent_data_isolation": "Y", "retry_create": True}


def test_create_requires_isolation_choice() -> None:
    result = CliRunner().invoke(app, ["app", "create", "新应用", "--path", "target", "--json"])
    assert result.exit_code != 0
    assert "--persistent-data-isolation" in result.output


def test_ensure_git_check_is_read_only(monkeypatch) -> None:
    captured = {}

    class FakeGitEnvironmentService:
        def ensure(self, *, install=False):
            captured["install"] = install
            return {
                "ready": False,
                "status": "missing",
                "platform": "windows",
                "architecture": "x64",
                "translated": False,
                "git_path": None,
                "git_version": None,
                "minimum_version": "2.30.0",
                "install_method": None,
                "message": "未检测到可用 Git。",
            }

    monkeypatch.setattr(
        "opscli.app.commands.cli.GitEnvironmentService",
        FakeGitEnvironmentService,
    )
    result = CliRunner().invoke(app, ["app", "ensure-git", "--check", "--json"])

    assert result.exit_code == 0
    assert captured["install"] is False
    assert '"status": "missing"' in result.output


def test_ensure_git_install_requests_installation(monkeypatch) -> None:
    captured = {}

    class FakeGitEnvironmentService:
        def ensure(self, *, install=False):
            captured["install"] = install
            return {"ready": True, "status": "ready", "message": "Git 环境已就绪。"}

    monkeypatch.setattr(
        "opscli.app.commands.cli.GitEnvironmentService",
        FakeGitEnvironmentService,
    )
    result = CliRunner().invoke(app, ["app", "ensure-git", "--install", "--json"])

    assert result.exit_code == 0
    assert captured["install"] is True


def test_dev_forwards_project_and_ports(monkeypatch) -> None:
    captured = {}

    class FakeDevService:
        def run(self, path, **kwargs):
            captured["path"] = path
            captured.update(kwargs)

    monkeypatch.setattr("opscli.app.commands.cli.DevService", FakeDevService)
    result = CliRunner().invoke(
        app,
        ["app", "dev", ".", "--backend-port", "8036", "--frontend-port", "5174"],
    )

    assert result.exit_code == 0
    assert str(captured["path"]) in {"", "."}
    assert captured["backend_port"] == 8036
    assert captured["frontend_port"] == 5174


def test_dev_omits_ports_for_automatic_selection(monkeypatch) -> None:
    captured = {}

    class FakeDevService:
        def run(self, path, **kwargs):
            captured["path"] = path
            captured.update(kwargs)

    monkeypatch.setattr("opscli.app.commands.cli.DevService", FakeDevService)
    result = CliRunner().invoke(app, ["app", "dev", "."])

    assert result.exit_code == 0
    assert captured["backend_port"] is None
    assert captured["frontend_port"] is None


def test_dev_status_emits_project_identity_as_json(monkeypatch) -> None:
    class FakeDevService:
        def status(self, path):
            return {
                "project_root": str(path),
                "status": "running",
                "running": True,
                "identity_verified": True,
                "frontend_url": "http://127.0.0.1:5174",
                "backend_url": "http://127.0.0.1:8036",
                "message": "项目身份已验证。",
            }

    monkeypatch.setattr("opscli.app.commands.cli.DevService", FakeDevService)
    result = CliRunner().invoke(app, ["app", "dev-status", "project", "--json"])

    assert result.exit_code == 0
    payload = _json_output(result.output)
    assert payload["command"] == "app dev-status"
    assert payload["data"]["running"] is True
    assert payload["data"]["identity_verified"] is True
    assert payload["data"]["frontend_url"] == "http://127.0.0.1:5174"


def test_clone_template_forwards_options_and_emits_json(monkeypatch) -> None:
    captured = {}

    class FakeTemplateService:
        def clone(self, path, **kwargs):
            captured["path"] = path
            captured.update(kwargs)
            return {"path": str(path), "message": "模板已准备完成。"}

    monkeypatch.setattr("opscli.app.commands.cli.TemplateService", FakeTemplateService)
    result = CliRunner().invoke(
        app,
        [
            "app",
            "clone-template",
            "project",
            "--repo-url",
            "https://example.test/template.git",
            "--branch",
            "main",
            "--json",
        ],
    )

    assert result.exit_code == 0
    assert str(captured["path"]) == "project"
    assert captured["repo_url"] == "https://example.test/template.git"
    assert captured["branch"] == "main"
    assert _json_output(result.output)["command"] == "app clone-template"


def test_init_forwards_explicit_id_without_reinterpreting_app(monkeypatch) -> None:
    """新 ID 参数与旧 slug 核对参数分别传到业务层。"""
    captured = {}
    class FakeManager:
        def init_git(self, path, **kwargs):
            captured.update(kwargs)
            return {}
        def close(self):
            pass
    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)
    result = CliRunner().invoke(app, ["app", "init", ".", "--app-id", "Ab123", "--app", "sales", "--json"])
    assert result.exit_code == 0
    assert captured == {
        "app_id": "Ab123",
        "app_slug": "sales",
    }


def test_init_no_longer_exposes_manual_credential_rotation() -> None:
    result = CliRunner().invoke(app, ["app", "init", "--help"])

    assert result.exit_code == 0
    assert "--rotate-git-credential" not in result.output


def test_init_reports_automatic_credential_refresh(monkeypatch) -> None:
    class FakeManager:
        def init_git(self, path, **kwargs):
            return {"credential_refreshed": True}

        def close(self):
            pass

    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)
    result = CliRunner().invoke(app, ["app", "init", "."])

    assert result.exit_code == 0
    assert "Git 认证已自动刷新。" in result.output


def test_push_reports_unified_success_message(monkeypatch) -> None:
    expected_message = (
        "推送成功；运营系统将自动部署并发布当前站点，"
        "您可以前往运营系统查看发布状态、或进行站点权限设置。"
    )

    class FakeManager:
        def push(self, path, *, message):
            return {"message": expected_message, "pushed": True}

        def close(self):
            pass

    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)

    result = CliRunner().invoke(app, ["app", "push", ".", "-m", "优化首页"])

    assert result.exit_code == 0
    assert expected_message in result.output


def test_push_json_keeps_unified_success_message(monkeypatch) -> None:
    expected_message = (
        "推送成功；运营系统将自动部署并发布当前站点，"
        "您可以前往运营系统查看发布状态、或进行站点权限设置。"
    )

    class FakeManager:
        def push(self, path, *, message):
            return {"message": expected_message, "pushed": True}

        def close(self):
            pass

    monkeypatch.setattr("opscli.app.commands.cli.AppManager", FakeManager)

    result = CliRunner().invoke(
        app,
        ["app", "push", ".", "-m", "优化首页", "--json"],
    )

    assert result.exit_code == 0
    assert _json_output(result.output)["data"]["message"] == expected_message
