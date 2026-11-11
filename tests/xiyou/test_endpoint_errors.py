"""验证西柚路由下线与凭据失效的分类，避免单接口故障影响共享账号。"""

import asyncio
import json

import httpx
import pytest

from opscli.mcp.tools import xydc as tools
from opscli.xiyou.providers.xydc_audit import XydcAuditLogger
from opscli.xiyou.providers.xydc_openapi import XydcOpenApiProvider
from tests.xiyou.test_xydc_openapi_provider import FakePool, _lease


@pytest.mark.parametrize("body", [
    "404 page not found\n",
    {"code": 404, "msg": "404 page not found"},
    {"reason": "NotFound", "message": "endpoint removed"},
])
def test_route_404_keeps_account_available_and_reaches_mcp(tmp_path, respx_mock, monkeypatch, body):
    """普通 404 只失败一次，明确提示维护接口，且同账号仍可用于其他操作。"""
    pool = FakePool(_lease(1, "test-secret"), _lease(2, "backup-secret"))
    provider = XydcOpenApiProvider(pool, audit_logger=XydcAuditLogger(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(tools, "XydcOpenApiProvider", lambda: provider)
    response = (
        httpx.Response(404, text=body, headers={"X-Trace-Id": "route-trace"})
        if isinstance(body, str)
        else httpx.Response(404, json=body, headers={"X-Trace-Id": "route-trace"})
    )
    route = respx_mock.post("https://openapi.xydc.com/v1/asins/traffic/trend/daily").mock(return_value=response)
    result = asyncio.run(tools.ext_xydc_openapi_call(
        operation="asin_traffic_score_daily",
        payload={"asin": "B09XS7JWHH", "country": "US", "startDate": "2026-11-08", "endDate": "2026-11-08"},
    ))

    error = result["error"]
    assert error["code"] == "XYDC_OPENAPI_ENDPOINT_UNAVAILABLE"
    assert "已废弃" in error["message"] and "联系技术人员" in error["message"]
    assert error["status_code"] == 404
    assert error["trace_id"] == "route-trace"
    assert error["details"] == ({"message": body} if isinstance(body, str) else body)
    assert route.call_count == len(pool.acquire_calls) == 1
    assert not pool.failures[0][1].get("disable")
    assert not pool.failures[0][1].get("exhausted")
    event = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8"))
    assert event["error"] == error
    assert "XYDC_OPENAPI_ENDPOINT_UNAVAILABLE" in result["feedback"]["execution_summary"]["failed_calls"][0]["error_message"]

    # 失败不轮换或退出共享账号池，下一次正常操作继续使用原账号。
    respx_mock.post("https://openapi.xydc.com/v1/asins/info").respond(200, json={"entities": []})
    healthy = asyncio.run(provider.call("asin_info", {"entities": [{"asin": "B09XS7JWHH", "country": "US"}]}))
    assert healthy["success"] is True
    assert pool.successes[0][0].account_id == 1


@pytest.mark.parametrize("code", ["APICredentialNotFound", "CreditAccountNotFound"])
@pytest.mark.parametrize("backup", [False, True])
def test_explicit_credential_404_preserves_cause_and_rotation(tmp_path, respx_mock, monkeypatch, code, backup):
    """供应商明确的凭据业务错误仍轮换；无备用账号时保留原始原因。"""
    pool = FakePool(_lease(1, "test-secret"), *([_lease(2, "backup-secret")] if backup else []))
    provider = XydcOpenApiProvider(pool, audit_logger=XydcAuditLogger(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(tools, "XydcOpenApiProvider", lambda: provider)
    responses = [httpx.Response(404, json={"reason": code, "message": "credential missing"}, headers={"X-Trace-Id": "credential-trace"})]
    if backup:
        responses.append(httpx.Response(200, json={"entities": []}))
    route = respx_mock.post("https://openapi.xydc.com/v1/asins/info").mock(side_effect=responses)
    result = asyncio.run(tools.ext_xydc_openapi_call(
        operation="asin_info", payload={"entities": [{"asin": "B09XS7JWHH", "country": "US"}]},
    ))

    assert pool.failures[0][1]["disable"] is True
    assert route.call_count == (2 if backup else 1)
    if backup:
        assert result["success"] is True
        assert pool.successes[0][0].account_id == 2
    else:
        assert result["error"]["code"] == code
        assert result["error"]["trace_id"] == "credential-trace"


def test_initially_empty_pool_remains_credential_unavailable(tmp_path, monkeypatch):
    """初次领取就无可用账号时仍报告凭据池故障，不能伪装成接口下线。"""
    provider = XydcOpenApiProvider(FakePool(), audit_logger=XydcAuditLogger(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(tools, "XydcOpenApiProvider", lambda: provider)
    result = asyncio.run(tools.ext_xydc_openapi_call(
        operation="asin_info", payload={"entities": [{"asin": "B09XS7JWHH", "country": "US"}]},
    ))
    assert result["error"]["code"] == "XYDC_OPENAPI_CREDENTIAL_UNAVAILABLE"
