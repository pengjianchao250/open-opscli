"""通过真实 REST/Manager 链路验证 Keepa 原始业务响应不被表格格式化裁剪。"""

import asyncio
import copy
import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from opscli.api import create_api_app
from opscli.keepa.accounts import KeepaApiKey
from opscli.keepa.api.scenarios import SCENARIOS
from opscli.keepa.config import KeepaSettings
from opscli.keepa.services.api_manager import KeepaApiManager
from opscli.mcp.instrumentation import quota_wrap as governed_quota_wrap

PRODUCT = {
    "asin": "B0DPZWQ66D",
    "features": ["五点描述一", "五点描述二"],
    "aPlus": [{"modules": [{"text": "A+ 原文", "images": ["a.jpg"]}]}],
    "images": [{"l": "main.jpg"}],
    "offers": [{"sellerId": "SELLER1", "offerCSV": [100, 1999, 0]}],
    "variations": [{"asin": "B00939I7EK", "attributes": [{"color": "red"}]}],
    "stats": {"current": [1999], "avg": [1799]},
    "csv": [[100, 1999]],
    "futureContent": {"enabled": False, "values": [None, 0, {"text": "新字段"}]},
}

# 每个正式场景都覆盖其真实响应主字段和主表之外的元数据。
CASES = [
    ("product", {"asins": ["B0DPZWQ66D", "B00939I7EK"], "history": False, "aplus": True},
     {"products": [PRODUCT, {**PRODUCT, "asin": "B00939I7EK"}]}),
    ("product-search", {"term": "example"}, {"products": [PRODUCT]}),
    ("product-search", {"term": "example", "asins_only": True},
     {"asinList": ["B0DPZWQ66D", "B00939I7EK"]}),
    ("product-finder", {"selection": {"title": "example"}, "stats": True},
     {"asinList": ["B0DPZWQ66D"], "totalResults": 123,
      "searchInsights": {"brands": [{"name": "Example", "count": 12}]}}),
    ("category-search", {"term": "example"},
     {"categories": {"123": {"catId": 123, "name": "Example", "children": [456]}}}),
    ("category-lookup", {"category": "123", "parents": True},
     {"categories": {"123": {"catId": 123, "name": "Example"}},
      "categoryParents": {"1": {"catId": 1, "name": "Parent"}}}),
    ("seller", {"seller": "SELLER1", "storefront": True},
     {"sellers": {"SELLER1": {"sellerId": "SELLER1", "asinList": ["B0DPZWQ66D"]}}}),
    ("seller-finder", {"selection": {"perPage": 50}},
     {"sellerIdList": ["SELLER1"], "totalResults": 125}),
    ("top-seller", {}, {"sellers": [{"sellerId": "SELLER1", "ratings": [100, 95]}]}),
    ("bestsellers", {"category": "123"},
     {"bestSellersList": {"categoryId": 123, "asinList": ["B0DPZWQ66D"], "lastUpdate": 100}}),
    ("deals", {"selection": {"priceTypes": [0]}},
     {"deals": {"dr": [{"asin": "B0DPZWQ66D", "current": [1999]}], "total": 150}}),
    ("lightning-deals", {"asin": "B0DPZWQ66D"},
     {"lightningDeals": [{"asin": "B0DPZWQ66D", "dealPrice": 1999, "nested": {"text": "deal"}}]}),
]


@pytest.fixture
def client(monkeypatch, tmp_path):
    """隔离认证、数据库、遥测和上传，只允许 respx 模拟的 Keepa HTTP 请求。"""
    monkeypatch.setenv("LOCAL_AUTH_FALLBACK_ENABLED", "true")
    monkeypatch.setenv("OPSCLI_LOCAL_AUTH_EMAIL", "user@example.com")
    monkeypatch.setattr("opscli.mcp.tools.keepa._get_auth_pair", lambda *a: (None, None))
    monkeypatch.setattr("opscli.mcp.instrumentation.quota_wrap", lambda fn, **kw: fn)
    monkeypatch.setattr("opscli.mcp.instrumentation.telemetry_wrap", lambda fn, **kw: fn)
    provider = SimpleNamespace(get_default=lambda: KeepaApiKey("test", "test-key", "test"))
    settings = KeepaSettings(output_dir=tmp_path, api_key=None, reserve_tokens=0)
    monkeypatch.setattr(
        "opscli.keepa.services.KeepaApiManager",
        lambda **kwargs: KeepaApiManager(settings=settings, api_key_provider=provider, **kwargs),
    )
    with TestClient(create_api_app()) as http:
        yield http


@pytest.mark.parametrize("export_format", ["json", "xls"])
@pytest.mark.parametrize("scenario,params,business", CASES, ids=[case[0] for case in CASES])
def test_rest_preserves_complete_keepa_response(
    client, respx_mock, tmp_path, scenario, params, business, export_format,
):
    """原始响应与 CLI JSON 业务内容一致，且不受导出格式和主表拆分影响。"""
    upstream = copy.deepcopy(business)
    upstream["futureMetadata"] = {"items": [False, None, 0], "total": 250}
    expected = copy.deepcopy(upstream)
    upstream.update(tokensLeft=50000, tokensConsumed=1, refillIn=1000, refillRate=100)
    respx_mock.get("https://api.keepa.com/token").mock(
        return_value=httpx.Response(200, json={"tokensLeft": 50000}),
    )
    endpoint = respx_mock.get(f"https://api.keepa.com/{SCENARIOS[scenario].endpoint}").mock(
        return_value=httpx.Response(200, json=upstream),
    )
    result = client.post("/api/v1/keepa/run", json={
        "scenario": scenario, "site": "US", "params": params,
        "export_format": export_format, "job_id": "complete-response", "view": "raw",
    })

    assert result.status_code == 200
    body = result.json()
    assert body["success"] is True
    data = body["data"]
    assert data == expected
    assert {key: body["meta"][key] for key in ("job_id", "scenario", "site", "view")} == {
        "job_id": "complete-response", "scenario": scenario, "site": "US",
        "view": "raw",
    }
    assert isinstance(body["meta"]["row_count"], int)
    assert set(body) == {"success", "data", "meta", "error"}
    assert "test-key" not in result.text
    assert "tokensLeft" not in result.text
    assert endpoint.call_count == 1
    if scenario == "product":
        # 显式 history=false 必须覆盖默认值；A+ 只请求一次，无额外查询补字段。
        query = endpoint.calls.last.request.url.params
        assert query["history"] == "0" and query["aplus"] == "1"
        assert "stats" not in query and "offers" not in query
        assert body["meta"]["row_count"] == 2
    if export_format == "json":
        exported = json.loads((tmp_path / "complete-response/complete-response.json").read_text("utf-8"))
        assert data == exported["response"]
    # 大型原始响应不重复进入 result.json/MCP 摘要，原始文件仍正常落盘。
    persisted = json.loads((tmp_path / "complete-response/result.json").read_text("utf-8"))
    assert "raw_response" not in persisted


@pytest.mark.parametrize("products", [[], [{**PRODUCT, "asin": f"B{index:09d}"} for index in range(7)]])
def test_rest_preserves_empty_and_large_product_responses(client, respx_mock, products):
    """空结果仍保留上游元数据，多商品不套用 MCP 的五行摘要限制。"""
    respx_mock.get("https://api.keepa.com/token").mock(
        return_value=httpx.Response(200, json={"tokensLeft": 50000}),
    )
    respx_mock.get("https://api.keepa.com/product").mock(
        return_value=httpx.Response(200, json={"products": products, "timestamp": 1000}),
    )
    result = client.post("/api/v1/keepa/run", json={
        "scenario": "product", "params": {"asin": "B0DPZWQ66D"}, "export_format": "json",
        "view": "raw",
    })
    assert result.json()["success"] is True
    assert result.json()["data"] == {"products": products, "timestamp": 1000}
    assert result.json()["meta"]["row_count"] == len(products)


def test_response_cases_cover_all_keepa_scenarios():
    """新增场景时必须补齐原始业务响应的 REST 回归样例。"""
    assert {case[0] for case in CASES} == set(SCENARIOS)


def test_keepa_openapi_describes_complete_business_response(client):
    """原接口公开可选视图及新信封，不再提供 v2 路径。"""
    schema = client.get("/openapi.json").json()
    assert "/api/v2/keepa/run" not in schema["paths"]
    response_schema = schema["paths"]["/api/v1/keepa/run"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert response_schema["$ref"].endswith("/KeepaRunResponse")
    request = schema["components"]["schemas"]["KeepaRunRequest"]
    assert request["properties"]["view"]["anyOf"][0]["enum"] == ["raw", "formatted"]
    assert request["properties"]["view"].get("default") is None
    assert "view" not in request["required"]
    assert "KeepaRunV2Request" not in schema["components"]["schemas"]
    assert "KeepaRunV2Response" not in schema["components"]["schemas"]
    assert "KeepaRunData" not in schema["components"]["schemas"]


@pytest.mark.parametrize("view_params", [{}, {"view": None}])
def test_keepa_default_keeps_original_formatted_contract(client, respx_mock, view_params):
    """不选视图时旧用户无需改造，原主表及元数据位置保持兼容。"""
    respx_mock.get("https://api.keepa.com/token").mock(
        return_value=httpx.Response(200, json={"tokensLeft": 50000}),
    )
    respx_mock.get("https://api.keepa.com/product").mock(
        return_value=httpx.Response(200, json={"products": [PRODUCT]}),
    )
    body = client.post("/api/v1/keepa/run", json={
        "scenario": "product", "params": {"asin": "B0DPZWQ66D"}, **view_params,
    }).json()
    assert body["success"] is True
    assert "meta" not in body
    assert "response" not in body["data"]
    assert body["data"]["response_mode"] == "formatted_data"
    assert body["data"]["data"][0]["hasAPlus"] is True


@pytest.mark.parametrize("export_format", ["json", "xls"])
def test_keepa_formatted_view_includes_detail_tables(client, respx_mock, tmp_path, export_format):
    """格式化视图保留拆出的五点、A+、Offer 等明细，且不附带重复原始对象。"""
    from opscli.keepa.product_formatter import format_product_export

    respx_mock.get("https://api.keepa.com/token").mock(
        return_value=httpx.Response(200, json={"tokensLeft": 50000}),
    )
    respx_mock.get("https://api.keepa.com/product").mock(
        return_value=httpx.Response(200, json={"products": [PRODUCT]}),
    )
    response = client.post("/api/v1/keepa/run", json={
        "scenario": "product", "params": {"asin": "B0DPZWQ66D"},
        "view": "formatted", "export_format": export_format, "job_id": "formatted",
    })
    body = response.json()
    expected = format_product_export([PRODUCT], site="US", domain_id=1, offers_requested=False)
    assert body["success"] is True
    assert body["data"] == {"rows": expected.products, "tables": expected.extra_sheets()}
    assert "product_list_values" in body["data"]["tables"]
    assert "product_nested_values" in body["data"]["tables"]
    assert body["meta"]["view"] == "formatted"
    assert body["meta"]["row_count"] == 1
    persisted = json.loads((tmp_path / "formatted/result.json").read_text("utf-8"))
    assert "additional_sheets" not in persisted


@pytest.mark.parametrize("payload", [
    {"view": "both"}, {"job_id": "../outside"}, {"unexpected": True},
])
def test_keepa_rejects_invalid_request(client, payload):
    response = client.post("/api/v1/keepa/run", json={"scenario": "product", **payload})
    assert response.status_code == 422
    assert response.json()["success"] is False


def test_keepa_view_requires_authenticated_user(client, monkeypatch):
    """显式视图沿用 AppHub 认证，未登录不能执行业务查询。"""
    monkeypatch.delenv("LOCAL_AUTH_FALLBACK_ENABLED")
    response = client.post("/api/v1/keepa/run", json={"scenario": "product", "view": "raw"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


@pytest.mark.parametrize("view", ["raw", "formatted"])
def test_keepa_view_preserves_quota_and_refunds_failure(
    client, monkeypatch, tmp_path, respx_mock, view,
):
    """真实限额切面为新信封补充 quota，失败仍退回额度。"""
    from opscli.mcp import quota

    monkeypatch.setenv("OPSCLI_MCP_QUOTA_ENABLED", "1")
    store = quota.SQLiteQuotaStore(tmp_path / "quota.sqlite3")
    monkeypatch.setattr(quota, "_default_limiter", quota.QuotaLimiter(store=store))
    monkeypatch.setattr("opscli.mcp.instrumentation.quota_wrap", governed_quota_wrap)
    respx_mock.get("https://api.keepa.com/token").mock(
        return_value=httpx.Response(200, json={"tokensLeft": 50000}),
    )
    endpoint = respx_mock.get("https://api.keepa.com/product").mock(
        return_value=httpx.Response(200, json={"products": [PRODUCT]}),
    )
    success = client.post("/api/v1/keepa/run", json={
        "scenario": "product", "params": {"asin": "B0DPZWQ66D"}, "view": view,
    }).json()
    assert success["success"] is True
    assert success["meta"]["view"] == view
    assert success["quota"]["used"] == 1
    failure = client.post("/api/v1/keepa/run", json={"scenario": "product", "view": view}).json()
    assert failure["success"] is False
    assert failure["data"] is None and failure["meta"] is None
    assert failure["quota"]["used"] == 1
    assert failure["quota"]["failures"] == 1
    assert "feedback" not in failure
    assert endpoint.call_count == 1


@pytest.mark.parametrize("code", ["KEEPA_RATE_LIMITED", "MCP_QUOTA_EXCEEDED"])
def test_keepa_view_reports_quota_rejection(client, monkeypatch, code):
    """上游或每日额度拒绝返回 429，保留额度及重试提示。"""
    async def denied(_payload):
        return {
            "success": False, "data": None,
            "error": {"code": code, "message": "稍后重试", "retry_after_seconds": 12},
            "quota": {"remaining": 0}, "feedback": {"internal": "hidden"},
        }

    monkeypatch.setattr("opscli.api.routers.keepa._run_keepa_scenario", denied)
    response = client.post("/api/v1/keepa/run", json={"scenario": "product", "view": "raw"})
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "12"
    assert response.json()["quota"] == {"remaining": 0}
    assert response.json()["error"]["code"] == code
    assert "feedback" not in response.json()


@pytest.mark.parametrize("fail", [False, True])
def test_keepa_views_are_isolated_across_concurrent_calls(monkeypatch, fail):
    """新旧视图并发或异常退出时，不会串入其他 REST 或 MCP 调用。"""
    from opscli.api.routers.keepa import _run_keepa_scenario
    from opscli.api.schemas.keepa import KeepaRunRequest
    from opscli.mcp.tools import keepa as tools

    async def keepa_run(**kwargs):
        assert "view" not in kwargs
        assert tools._KEEPA_API_MODE.get() is True
        await asyncio.sleep(0)
        assert tools._KEEPA_API_VIEW.get() == {
            "raw": "raw", "formatted": "formatted", "legacy": None,
        }[kwargs["job_id"]]
        if fail and kwargs["job_id"] == "raw":
            raise RuntimeError("模拟异常")
        return {"success": True, "data": {}, "error": None}

    monkeypatch.setattr(tools, "keepa_run", keepa_run)
    monkeypatch.setattr("opscli.mcp.instrumentation.quota_wrap", lambda fn, **kw: fn)
    monkeypatch.setattr("opscli.mcp.instrumentation.telemetry_wrap", lambda fn, **kw: fn)

    async def execute(payload):
        try:
            return await _run_keepa_scenario(payload)
        finally:
            assert tools._KEEPA_API_MODE.get() is False
            assert tools._KEEPA_API_VIEW.get() is None

    async def concurrent():
        return await asyncio.gather(
            execute(KeepaRunRequest(scenario="product", job_id="legacy")),
            execute(KeepaRunRequest(scenario="product", view="raw", job_id="raw")),
            execute(KeepaRunRequest(scenario="product", view="formatted", job_id="formatted")),
            return_exceptions=True,
        )

    results = asyncio.run(concurrent())
    assert results[0]["success"] is True
    assert results[2]["success"] is True
    if fail:
        assert isinstance(results[1], RuntimeError)
    else:
        assert results[1]["success"] is True
