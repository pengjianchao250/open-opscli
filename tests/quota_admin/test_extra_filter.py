"""验证额外额度筛选、日期口径和分页使用真实查询结果。"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from server.quota_admin.app import create_app

from .support import make_auth, make_repository


@pytest.fixture
def repository(tmp_path):
    repo = make_repository(tmp_path / "extra-filter.sqlite3")
    with repo.transaction() as cursor:
        for service, email, amount in (
            ("seller_sprite", "a@example.com", 20), ("keepa", "b@example.com", 0),
            ("xiyou", "c@example.com", 0),
        ):
            cursor.execute("INSERT INTO mcp_quota_bonus_daily VALUES (%s,%s,%s)", (service, email, amount))
        for email, day, amount in (
            ("b@example.com", "2026-11-16", 9), ("c@example.com", "2026-11-17", 0),
            ("d@example.com", "2026-11-17", 7),
        ):
            cursor.execute("INSERT INTO mcp_quota_grants_daily VALUES ('keepa',%s,%s,%s)", (email, day, amount))
        # 旧工具不应因额外额度筛选重新出现。
        cursor.execute("INSERT INTO mcp_quota_policy VALUES ('ext_xydc_get_asin_info','xiyou',10,1,'Asia/Shanghai')")
    return repo


@pytest.mark.parametrize("enabled", [True, False])
def test_extra_filter_counts_before_pagination_and_excludes_expired(repository, enabled):
    repository.grants_enabled = enabled
    with TestClient(create_app(repository, make_auth(repository))) as client:
        client.headers["X-Quota-App-Id"] = "operator"
        client.headers["X-Quota-Api-Key"] = "test-quota-admin-key-32-characters-long"
        pages = [client.get("/api/v1/quotas", params={"extra_only": "true", "limit": 1, "offset": i}).json()
                 for i in range(4)]
        assert [page["total"] for page in pages] == [3, 3, 3, 3]
        assert [page["items"][0]["email"] for page in pages[:3]] == ["a@example.com", "a@example.com", "d@example.com"]
        assert pages[3]["items"] == []
        assert pages[2]["items"][0]["temporary"] == 7
        assert client.get("/api/v1/quotas?extra_only=invalid").status_code == 422
        assert client.get("/api/v1/quotas?extra_only=false").json()["total"] == 6


def test_extra_filter_combines_email_service_and_new_user(repository):
    assert repository.quotas(extra_only=True, email="a@example.com", service="seller_sprite")["total"] == 2
    assert repository.quotas(extra_only=True, email="a@example.com", service="keepa")["total"] == 0
    assert repository.quotas(extra_only=True, email="new@example.com")["items"] == []
    assert repository.quotas(email="new@example.com")["total"] == 4
    assert repository.quotas(extra_only=True, service="xiyou")["items"] == []


def test_temporary_only_setting_expires_at_beijing_midnight(repository):
    assert repository.quotas(extra_only=True)["total"] == 3
    repository.clock = lambda: datetime(2026, 11, 17, 16, tzinfo=UTC)
    data = repository.quotas(extra_only=True)
    assert data["total"] == 2
    assert {row["email"] for row in data["items"]} == {"a@example.com"}
