"""其他取数 REST 出口保留嵌套业务内容，避免只返回展示摘要。"""

import pytest
from starlette.testclient import TestClient

from opscli.api import create_api_app


@pytest.fixture
def client(monkeypatch):
    """使用隔离身份，业务调用在测试中替换，不连接真实服务。"""
    monkeypatch.setenv("LOCAL_AUTH_FALLBACK_ENABLED", "true")
    monkeypatch.setenv("OPSCLI_LOCAL_AUTH_EMAIL", "user@example.com")
    monkeypatch.setattr("opscli.mcp.instrumentation.quota_wrap", lambda fn, **kw: fn)
    monkeypatch.setattr("opscli.mcp.instrumentation.telemetry_wrap", lambda fn, **kw: fn)
    return TestClient(create_api_app())


def test_xydc_rest_preserves_provider_nested_response(client, monkeypatch):
    """西柚原始分页信息、嵌套数组及未知扩展字段均透传。"""
    business = {"items": [{"features": ["原文"], "trend": {"values": [0, None, False]}}],
                "total": 250, "futureMetadata": {"nested": [1, 2]}}

    class Provider:
        async def call(self, operation, payload):
            return {"success": True, "data": business, "error": None}

    monkeypatch.setattr("opscli.mcp.tools.xydc.XydcOpenApiProvider", Provider)
    result = client.post("/api/v1/xydc/run", json={
        "operation": "search_terms_info", "payload": {"country": "US", "searchTerms": ["test"]},
    })
    assert result.status_code == 200
    assert result.json()["data"] == business


def test_query_rest_preserves_rows_and_pagination_metadata(client, monkeypatch):
    """query REST 不把完整结果替换成 MCP 摘要，保留分页标记。"""
    business = {"rows": [{"content": {"features": ["原文"], "values": [0, None, False]}}] * 7,
                "total_count": 250, "truncated": True, "futureMetadata": {"nested": [1, 2]}}

    class Manager:
        def run_payload(self, payload, **kwargs):
            return business

    monkeypatch.setattr("opscli.api.routers.query.build_query_manager", lambda **kw: Manager())
    result = client.post("/api/v1/query/run", json={"payload": {"tableId": 1, "query": {}}})
    assert result.status_code == 200
    assert result.json()["data"] == business


@pytest.mark.parametrize("path", [
    "/api/v1/seller-sprite/jobs/job-json/result",
    "/api/v1/seller-sprite/jobs/job-json/export",
    "/api/v1/seller-sprite/listing-analysis/jobs/job-json/result",
])
def test_seller_sprite_result_preserves_cli_json_workbook(client, monkeypatch, path):
    """所有 JSON 结果出口均保留 CLI 工作簿的明细表及扩展内容。"""
    workbook = {
        "schema_version": "2.0", "columns": ["ASIN", "内容"],
        "rows": [["B0DPZWQ66D", {"features": ["原文"], "values": [0, None, False]}]],
        "additional_sheets": [{"name": "明细", "columns": ["原文"], "rows": [["A+"]]}],
        "futureMetadata": {"nested": [1, 2]},
    }

    async def fake_proxy(_fn, **kwargs):
        return {"success": True, "error": None, "data": {
            "job_id": "job-json", "state": "succeeded", "row_count": 1,
            "export": {"format": "json", "json_data": workbook},
        }}

    monkeypatch.setattr("opscli.api.seller_sprite._call_gateway_proxy", fake_proxy)
    result = client.get(path)
    assert result.status_code == 200
    assert result.json()["data"]["result"] == workbook
