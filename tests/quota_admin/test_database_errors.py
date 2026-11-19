"""验证数据库故障保留可操作错误码，同时不泄露原始凭证或 SQL。"""

import logging

import pytest
from pymysql.err import OperationalError, ProgrammingError

from opscli.shared.collection_storage.config import MySqlSettings
from server.quota_admin.models import AdminError
from server.quota_admin.repository import Repository


@pytest.mark.parametrize("code,expected", [(1045, "账号"), (1044, "权限"), (1049, "数据库"),
                                         (1130, "白名单"), (2003, "网络"), (2005, "DNS"),
                                         (2026, "TLS"), (3159, "TLS"), (9999, "连接")])
def test_connection_error_code_preserved_without_raw_message(code, expected, caplog):
    """从实际启动检查入口抛出连接异常，诊断仅使用允许的错误码。"""
    def connect():
        raise OperationalError(code, "secret-password secret-user secret-host")

    repository = Repository(MySqlSettings(), grants_enabled=False, connect_factory=connect)
    with caplog.at_level(logging.ERROR), pytest.raises(AdminError) as caught:
        repository.check_schema()
    output = str(caught.value) + caplog.text
    assert str(code) in output
    assert expected in str(caught.value)
    assert "secret-" not in output


def test_schema_error_distinguished_from_connection_and_rolled_back(tmp_path, caplog):
    """缺表属于连接成功后的 SQL 故障，需提示迁移并保留事务回滚。"""
    from .support import make_repository

    repository = make_repository(tmp_path / "schema.sqlite3")
    connection = repository.connect()
    cursor = connection.cursor()

    def execute(*args):
        raise ProgrammingError(1146, "secret-table secret-host")

    cursor.execute = execute
    connection.cursor = lambda: cursor
    rolled_back = []
    rollback = connection.rollback
    connection.rollback = lambda: (rolled_back.append(True), rollback())
    repository.connect = lambda: connection
    with caplog.at_level(logging.ERROR), pytest.raises(AdminError) as caught:
        repository.check_schema()
    assert "1146" in str(caught.value) and "表" in str(caught.value)
    assert "schema.sql" in str(caught.value)
    assert rolled_back == [True]
    assert "secret-" not in str(caught.value) + caplog.text


def test_unclassified_os_error_never_exposes_original_message(caplog):
    def connect():
        raise OSError("secret-password")

    repository = Repository(MySqlSettings(), grants_enabled=False, connect_factory=connect)
    with caplog.at_level(logging.ERROR), pytest.raises(AdminError) as caught:
        repository.check_schema()
    assert "secret-password" not in str(caught.value) + caplog.text


@pytest.mark.parametrize("missing", [
    ("mcp_quota_policy",), ("mcp_quota_bonus_daily",), ("mcp_quota_daily",),
    ("mcp_quota_grants_daily",), ("mcp_quota_admin_actions",),
    ("mcp_system_config",),
    ("mcp_quota_grants_daily", "mcp_quota_admin_actions"),
])
def test_schema_check_lists_exact_missing_tables_and_correct_next_step(tmp_path, missing):
    """逐表检查安全的已知表名，核心额度表缺失时不引导创建空额度库。"""
    from .support import make_repository

    repository = make_repository(tmp_path / "missing.sqlite3")
    connection = repository.connect()
    cursor = connection.cursor()
    execute = cursor.execute

    def checked_execute(sql, params=()):
        table = sql.split(" FROM ")[1].split()[0]
        if table in missing:
            raise ProgrammingError(1146, "secret-host secret-table")
        return execute(sql, params)

    cursor.execute = checked_execute
    connection.cursor = lambda: cursor
    repository.connect = lambda: connection
    with pytest.raises(AdminError) as caught:
        repository.check_schema()
    message = str(caught.value)
    assert all(table in message for table in missing)
    assert "secret-" not in message
    if set(missing) & {"mcp_quota_policy", "mcp_quota_bonus_daily", "mcp_quota_daily"}:
        assert "实际扣额库" in message
    else:
        assert "server/quota_admin/schema.sql" in message
