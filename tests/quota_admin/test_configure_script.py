"""执行配置模板的校验、写入与提交流程；只适配本脚本所需 MySQL 语法。"""

import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from .support import make_repository

SCRIPT = Path(__file__).resolve().parents[2] / "server/quota_admin/configure_access_app.sql"
TEST_KEY = "script-test-random-key-32-characters-long"


def execute_script(path, overrides=None):
    """运行实际脚本表达式，返回结果集与本连接数据；不声称覆盖 MySQL 方言细节。"""
    # 配置模板可能已填入本地密钥；测试只使用固定输入，不能读取真实接入值参与验证。
    inputs = {"quota_admin_app_id": "ops",
              "quota_admin_api_key": "REPLACE_WITH_A_RANDOM_KEY_AT_LEAST_32_CHARACTERS",
              "quota_admin_frame_origins": '["https://ops.example.com"]'} | (overrides or {})
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.create_function("CHAR_LENGTH", 1, lambda value: len(value) if value is not None else None)
    connection.create_function("SHA2", 2, lambda value, _bits: hashlib.sha256(value.encode()).hexdigest() if value else None)
    connection.create_function("REGEXP", 2, lambda pattern, value: bool(re.search(pattern, value)) if value else False)
    connection.create_function("JSON_TYPE", 1, lambda value: "ARRAY" if isinstance(json.loads(value), list) else "OBJECT")
    connection.create_function("DATABASE", 0, lambda: "isolated_test")
    connection.create_function("ROW_COUNT", 0, lambda: connection.execute("SELECT changes()").fetchone()[0])
    variables, results = {}, []
    source = re.sub(r"^--.*$", "", SCRIPT.read_text(encoding="utf-8"), flags=re.MULTILINE)
    try:
        for statement in source.split(";"):
            statement = statement.strip()
            if not statement:
                continue
            assignment = re.fullmatch(r"SET @(\w+)\s*=\s*(.*)", statement, re.DOTALL)
            expression = assignment[2] if assignment else statement
            bindings = {name: variables.get(name) for name in re.findall(r"@(\w+)", expression)}
            if assignment:
                # 仅替换输入 SET 的值；其余诊断及结果均执行脚本中的实际表达式。
                if assignment[1] in inputs and expression != "NULL":
                    variables[assignment[1]] = inputs[assignment[1]]
                else:
                    variables[assignment[1]] = connection.execute("SELECT " + expression, bindings).fetchone()[0]
                continue
            statement = statement.replace("START TRANSACTION", "BEGIN")
            statement = statement.replace("ON DUPLICATE KEY UPDATE", "ON CONFLICT(config_group,config_key) DO UPDATE SET")
            cursor = connection.execute(statement, bindings)
            if statement.startswith("SELECT"):
                results.extend(dict(row) for row in cursor.fetchall())
        rows = [dict(row) for row in connection.execute("SELECT * FROM mcp_system_config "
                                                       "WHERE config_group='quota_admin.access_app' AND config_key='ops'")]
        return results, rows
    finally:
        connection.close()


def test_unchanged_placeholder_reports_why_no_row_is_written(tmp_path):
    path = tmp_path / "placeholder.sqlite3"
    make_repository(path)
    results, rows = execute_script(path)
    assert rows == []
    assert results[-1]["status"] == "not_configured"
    assert "示例密钥" in results[-1]["message"]


def test_valid_template_commits_and_repeated_execution_keeps_single_record(tmp_path):
    path = tmp_path / "configured.sqlite3"
    make_repository(path)
    for _ in range(2):
        results, rows = execute_script(path, {"quota_admin_api_key": TEST_KEY})
        assert results[-1]["status"] == "configured"
        assert results[-1]["configured_rows"] == 1
        assert len(rows) == 1
        payload = json.loads(rows[0]["config_value"])
        assert payload["api_key_hash"] == hashlib.sha256(TEST_KEY.encode()).hexdigest()
        assert payload["frame_origins"] == ["https://ops.example.com"]
        assert TEST_KEY not in json.dumps(results)
        # 从另一连接读取，避免只验证当前连接中尚未提交的数据。
        with sqlite3.connect(path) as other:
            assert other.execute("SELECT COUNT(*) FROM mcp_system_config WHERE config_key='ops'").fetchone()[0] == 1


@pytest.mark.parametrize("overrides,expected", [
    ({"quota_admin_api_key": "short"}, "32"),
    ({"quota_admin_api_key": "x" * 32 + " "}, "空白"),
    ({"quota_admin_api_key": TEST_KEY, "quota_admin_app_id": "bad app"}, "应用标识"),
    ({"quota_admin_api_key": TEST_KEY, "quota_admin_frame_origins": "not-json"}, "JSON"),
    ({"quota_admin_api_key": TEST_KEY, "quota_admin_frame_origins": "{}"}, "数组"),
])
def test_invalid_input_explains_rejection_without_disclosing_key(tmp_path, overrides, expected):
    path = tmp_path / "invalid.sqlite3"
    make_repository(path)
    results, rows = execute_script(path, overrides)
    assert rows == []
    assert results[-1]["status"] == "not_configured"
    assert expected in results[-1]["message"]
    assert TEST_KEY not in json.dumps(results)
