"""验证通用配置分组隔离、JSON 值及旧接入数据的无覆盖迁移。"""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from server.quota_admin.app import create_app

from .support import make_repository


def test_generic_config_values_groups_and_disabled_rows(tmp_path):
    repo = make_repository(tmp_path / "generic.sqlite3")
    with repo.transaction() as cursor:
        for group, key, value, enabled in (
            ("reports", "display", {"page_size": 50, "columns": ["a", "b"]}, 1),
            ("reports", "days", 7, 1), ("reports", "note", "中文说明", 1),
            ("reports", "disabled", True, 0), ("another", "days", 30, 1),
        ):
            cursor.execute("INSERT INTO mcp_system_config(config_group,config_key,config_value,enabled) "
                           "VALUES (%s,%s,%s,%s)", (group, key, json.dumps(value), enabled))
    assert repo.get_config("reports", "display") == {"page_size": 50, "columns": ["a", "b"]}
    assert repo.get_config("reports", "days") == 7
    assert repo.get_config("reports", "note") == "中文说明"
    assert repo.get_config("another", "days") == 30
    assert repo.get_config("reports", "disabled") is None
    assert repo.get_config("missing", "days") is None
    with repo.transaction() as cursor:
        cursor.execute("UPDATE mcp_system_config SET config_value='14' WHERE config_group='reports' AND config_key='days'")
    assert repo.get_config("reports", "days") == 14
    # 其他配置分组不能被当作接入凭证，也不应有公开配置读取接口。
    with TestClient(create_app(repo)) as client:
        assert client.get("/?app_id=days&api_key=" + "x" * 32).status_code == 401
        assert client.get("/api/v1/config").status_code == 404


def test_legacy_app_migration_is_repeatable_and_preserves_new_configs(tmp_path):
    repo = make_repository(tmp_path / "migrate-config.sqlite3")
    sql = (Path(__file__).resolve().parents[2] / "server/quota_admin/migrate_access_apps.sql").read_text(encoding="utf-8")
    statement = "INSERT INTO mcp_system_config" + sql.split("INSERT INTO mcp_system_config", 1)[1].split(";", 1)[0]
    with repo.transaction() as cursor:
        cursor.execute("CREATE TABLE mcp_quota_admin_apps (app_id TEXT PRIMARY KEY, api_key_hash TEXT, "
                       "frame_origins TEXT, enabled INTEGER, created_at TEXT, updated_at TEXT)")
        for app_id, enabled in (("legacy", 1), ("disabled", 0), ("operator", 1)):
            cursor.execute("INSERT INTO mcp_quota_admin_apps VALUES (%s,%s,%s,%s,'2026-11-01','2026-11-02')",
                           (app_id, "a" * 64, '["https://old.example.com"]', enabled))
        cursor.execute(statement)
        cursor.execute(statement)
        cursor.execute("SELECT COUNT(*) AS total FROM mcp_system_config WHERE config_group='quota_admin.access_app'")
        assert cursor.fetchone()["total"] == 3
        cursor.execute("SELECT COUNT(*) AS total FROM mcp_quota_admin_apps")
        assert cursor.fetchone()["total"] == 3
        cursor.execute("SELECT created_at,updated_at FROM mcp_system_config WHERE config_key='legacy'")
        assert cursor.fetchone() == {"created_at": "2026-11-01", "updated_at": "2026-11-02"}
    assert repo.get_config("quota_admin.access_app", "legacy") == {
        "api_key_hash": "a" * 64, "frame_origins": ["https://old.example.com"],
    }
    assert repo.get_config("quota_admin.access_app", "disabled") is None
    assert repo.get_config("quota_admin.access_app", "operator")["api_key_hash"] != "a" * 64
