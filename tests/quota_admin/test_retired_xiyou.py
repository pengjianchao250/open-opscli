"""废弃西柚工具不再展示或调整，清理只涉及指定旧策略。"""

from pathlib import Path
from uuid import uuid4

import pytest

from server.quota_admin.auth import Principal
from server.quota_admin.models import Adjustment, AdminError

from .support import make_repository

# 与历史数据库中的四个废弃入口逐项匹配。
OLD_TOOLS = (
    "ext_xydc_get_asin_info", "ext_xydc_get_asin_traffic",
    "ext_xydc_get_keyword_info", "ext_xydc_get_keyword_asin_analysis",
)


@pytest.fixture
def repository(tmp_path):
    repo = make_repository(tmp_path / "retired.sqlite3")
    with repo.transaction() as cursor:
        for tool in OLD_TOOLS:
            cursor.execute("INSERT INTO mcp_quota_policy(tool_name,service,daily_limit) VALUES (%s,'xiyou',10)", (tool,))
        cursor.execute("INSERT INTO mcp_quota_bonus_daily VALUES ('xiyou','demo@example.com',50)")
    return repo


def test_retired_tools_hidden_before_and_after_pagination(repository):
    policies = repository.policies()
    assert [p["tool_name"] for p in policies if p["service"] == "xiyou"] == ["ext_xydc_openapi_call"]
    # 历史使用者列表、精确邮箱列表及分页总数必须使用相同过滤口径。
    for email in ("", "demo@example.com"):
        data = repository.quotas(email=email, service="xiyou", limit=1)
        assert data["total"] == 1
        assert data["items"][0]["tool_name"] == "ext_xydc_openapi_call"
        assert data["items"][0]["bonus"] == 50
        assert repository.quotas(email=email, service="xiyou", limit=1, offset=1)["items"] == []


@pytest.mark.parametrize("tool", OLD_TOOLS)
def test_retired_tool_adjustment_rejected_without_changes(repository, tool):
    request = Adjustment(request_id=str(uuid4()), action="grant", tool_name=tool,
                         email="demo@example.com", amount=5, reason="废弃入口测试")
    with pytest.raises(AdminError, match="废弃"):
        repository.adjust(request, Principal("tester"))
    assert repository.actions()["total"] == 0
    with repository.transaction() as cursor:
        cursor.execute("SELECT amount FROM mcp_quota_grants_daily WHERE service='xiyou'")
        assert cursor.fetchall() == []


def test_cleanup_sql_deletes_only_old_xiyou_policies(repository):
    sql = (Path(__file__).resolve().parents[2] / "server/quota_admin/cleanup_legacy_xiyou.sql").read_text(encoding="utf-8")
    # 实际执行脚本中的 DELETE，验证只删除指定服务的四个精确工具名。
    delete = "DELETE FROM mcp_quota_policy" + sql.split("DELETE FROM mcp_quota_policy", 1)[1].split(";", 1)[0]
    request = Adjustment(request_id=str(uuid4()), action="grant", tool_name="ext_xydc_openapi_call",
                         email="demo@example.com", amount=7, reason="保留共享额度记录")
    repository.adjust(request, Principal("tester"))
    actions_before = repository.actions()
    with repository.transaction() as cursor:
        cursor.execute("INSERT INTO mcp_quota_policy(tool_name,service,daily_limit) VALUES ('ext_xydc_custom_future','xiyou',20)")
        cursor.execute("UPDATE mcp_quota_policy SET daily_limit=23 WHERE tool_name='ext_xydc_openapi_call'")
        cursor.execute("INSERT INTO mcp_quota_daily VALUES ('xiyou','2026-11-17',"
                       "SHA2('email:demo@example.com',256),'demo@example.com','email',8,2)")
        cursor.execute(delete)
        cursor.execute("SELECT tool_name FROM mcp_quota_policy WHERE service='xiyou' ORDER BY tool_name")
        assert [r["tool_name"] for r in cursor.fetchall()] == ["ext_xydc_custom_future", "ext_xydc_openapi_call"]
        cursor.execute("SELECT bonus_daily_limit FROM mcp_quota_bonus_daily WHERE service='xiyou'")
        assert cursor.fetchone()["bonus_daily_limit"] == 50
        cursor.execute("SELECT amount FROM mcp_quota_grants_daily WHERE service='xiyou'")
        assert cursor.fetchone()["amount"] == 7
        cursor.execute("SELECT calls, failures FROM mcp_quota_daily WHERE service='xiyou'")
        assert cursor.fetchone() == {"calls": 8, "failures": 2}
        cursor.execute("SELECT daily_limit FROM mcp_quota_policy WHERE tool_name='ext_xydc_openapi_call'")
        assert cursor.fetchone()["daily_limit"] == 23
        # 模拟其他服务恰有相同名字的策略，重复清理也不能误删。
        cursor.execute("INSERT INTO mcp_quota_policy(tool_name,service,daily_limit) VALUES (%s,'other',11)", (OLD_TOOLS[0],))
        cursor.execute(delete)
        cursor.execute("SELECT service FROM mcp_quota_policy WHERE tool_name=%s", (OLD_TOOLS[0],))
        assert cursor.fetchone()["service"] == "other"
    assert repository.actions() == actions_before
