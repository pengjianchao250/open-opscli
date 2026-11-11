"""离线回放 2026-11-11 官方现行接口实测，守护路径迁移和供应商新字段。"""

import asyncio
import json
from pathlib import Path

import pytest

from opscli.mcp.tools import xydc as tools
from opscli.xiyou.providers.xydc_audit import XydcAuditLogger
from opscli.xiyou.providers.xydc_openapi import XydcOpenApiProvider, list_operations
from tests.xiyou.test_xydc_openapi_provider import FakePool, _lease


# 仅保留脱敏业务请求/响应；测试不读取本机密钥，也不访问供应商。
CASES = json.loads((Path(__file__).parent / "fixtures/current_openapi_2026_11_11.json").read_text(encoding="utf-8"))


def test_public_catalog_matches_all_current_v2_endpoints():
    catalog = {item["operation"]: item for item in list_operations()}
    assert len(catalog) == len(CASES) == 21
    assert {op: spec["endpoint"] for op, spec in catalog.items()} == {
        case["operation"]: case["endpoint"] for case in CASES
    }
    for period, page in [("daily", "534361468e0"), ("weekly", "534361471e0"), ("monthly", "534361472e0")]:
        spec = catalog[f"asin_traffic_score_{period}"]
        assert spec["documentation_url"] == f"https://openapi-doc.xydc.com/{page}.md"
        assert "流量得分" not in spec["title"]
        assert "summaryTraffic" in " ".join(spec["constraints"])


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["operation"])
def test_current_supplier_response_reaches_mcp_unchanged(tmp_path, respx_mock, monkeypatch, case):
    """从公共 MCP operation 经真实 Provider 发送新路径，保留新字段及合法零值。"""
    pool = FakePool(_lease(1, "test-secret"))
    provider = XydcOpenApiProvider(pool, audit_logger=XydcAuditLogger(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(tools, "XydcOpenApiProvider", lambda: provider)
    route = respx_mock.post("https://openapi.xydc.com" + case["endpoint"]).respond(200, json=case["response"])
    result = asyncio.run(tools.ext_xydc_openapi_call(operation=case["operation"], payload=case["payload"]))
    assert result["success"] is True
    assert result["data"] == case["response"]
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == case["payload"]
    dimensions = tools.ext_xydc_openapi_call.__opscli_telemetry_dimension_resolver__({"operation": case["operation"]})
    assert dimensions["endpoint"] == case["endpoint"]
    assert dimensions["scenario"] == case["operation"]
