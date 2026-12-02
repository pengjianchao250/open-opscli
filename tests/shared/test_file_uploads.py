import httpx
import pytest

from opscli.auth.domain.exceptions import TokenFetchError
from opscli.mcp.context import mcp_request_ctx
from opscli.shared import file_uploads
from opscli.shared.file_uploads import (
    FileUploadBadJsonError,
    FileUploadBusinessError,
    FileUploadClient,
    FileUploadHttpError,
    is_upload_auth_error,
    sanitize_upload_error,
)


@pytest.mark.parametrize("response,error_class", [
    (httpx.Response(502, text="<html>private upstream data</html>"), FileUploadHttpError),
    (httpx.Response(400, json=["private upstream data"]), FileUploadHttpError),
    (httpx.Response(200, text="not json"), FileUploadBadJsonError),
    (httpx.Response(200, json=[]), FileUploadBadJsonError),
])
def test_upload_response_errors_keep_http_status_without_raw_body(response, error_class):
    """响应解析失败仍保留状态码，不把网关 HTML 或数组原样返回。"""
    with pytest.raises(error_class) as caught:
        file_uploads._parse_upload_response(response)
    assert caught.value.status_code == response.status_code
    assert "private upstream data" not in str(caught.value)


@pytest.mark.parametrize("value", ["sk-private-credential", "LTAI1234567890abc", {"token": "private"}, ["private"], "x" * 65, True])
def test_upload_error_rejects_unsafe_business_code(value):
    """业务码不能成为绕过消息脱敏的输出通道。"""
    from opscli.amazon_rufus.services.answer_report_publisher import _upload_error_details
    exc = FileUploadHttpError(403, "没有上传权限", business_code=value)
    assert exc.business_code is None
    assert _upload_error_details(exc)["business_code"] is None


def test_retry_exhaustion_is_safe_for_non_rufus_callers(monkeypatch, tmp_path):
    """其他模块直接序列化共享异常时也不能泄漏最后一次响应的认证材料。"""
    upload_file = tmp_path / "report.xlsx"
    upload_file.write_bytes(b"test")
    monkeypatch.setenv("OPSCLI_FILE_UPLOAD_RETRIES", "0")
    monkeypatch.setattr(file_uploads.httpx, "post", lambda *args, **kwargs: httpx.Response(
        503, json={"code": "sk-private-credential", "message": "Authorization: Bearer private-token"},
    ))
    with pytest.raises(FileUploadHttpError) as caught:
        FileUploadClient(auth_client=DummyAuthClient()).upload(upload_file, purpose="keepa_report")
    assert caught.value.to_dict()["message"] == "远端错误消息可能包含敏感信息，已隐藏"
    assert caught.value.business_code is None
    assert caught.value.status_code == 503


class DummyAuthClient:
    def build_request_auth(self, alias: str):
        assert alias == "ops"
        return {"Authorization": "Bearer test"}, {"ops_token": "test"}


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_upload_retry_exhaustion_preserves_last_error(monkeypatch, tmp_path, status):
    """重试耗尽后保留最后一次响应详情，不能只剩通用网关错误。"""
    upload_file = tmp_path / "report.md"
    upload_file.write_text("# report", encoding="utf-8")
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(status)
        return httpx.Response(status, json={"code": "UPLOAD_BUSY", "message": f"服务繁忙 {len(calls)}"})

    monkeypatch.setattr(file_uploads.httpx, "post", fake_post)
    monkeypatch.setattr(file_uploads.time, "sleep", lambda _: None)
    monkeypatch.setenv("OPSCLI_FILE_UPLOAD_RETRIES", "1")
    with pytest.raises(FileUploadHttpError) as caught:
        FileUploadClient(auth_client=DummyAuthClient()).upload(upload_file, purpose="report")
    assert len(calls) == 2
    assert caught.value.status_code == status
    assert caught.value.business_code == "UPLOAD_BUSY"
    assert str(caught.value) == "服务繁忙 2"


def test_file_upload_retries_retryable_http_status(monkeypatch, tmp_path):
    calls = []
    upload_file = tmp_path / "report.xlsx"
    upload_file.write_bytes(b"test")

    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        if len(calls) == 1:
            return httpx.Response(502, json={"message": "bad gateway"})
        return httpx.Response(200, json={"code": 200, "data": {"url": "https://oss.example/report.xlsx"}})

    monkeypatch.setattr(file_uploads.httpx, "post", fake_post)
    monkeypatch.setenv("OPSCLI_FILE_UPLOAD_RETRIES", "1")

    result = FileUploadClient(auth_client=DummyAuthClient()).upload(upload_file, purpose="asin_data_live_xlsx")

    assert result.url == "https://oss.example/report.xlsx"
    assert len(calls) == 2
    assert calls[0]["files"][0][0] == "folder"
    assert calls[1]["files"][-1][1][0] == "report.xlsx"


def test_file_upload_does_not_retry_unauthorized(monkeypatch, tmp_path):
    calls = []
    upload_file = tmp_path / "report.xlsx"
    upload_file.write_bytes(b"test")

    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return httpx.Response(401, json={"message": "unauthorized"})

    monkeypatch.setattr(file_uploads.httpx, "post", fake_post)
    monkeypatch.setenv("OPSCLI_FILE_UPLOAD_RETRIES", "2")

    with pytest.raises(FileUploadHttpError) as exc:
        FileUploadClient(auth_client=DummyAuthClient()).upload(upload_file, purpose="asin_data_live_xlsx")

    assert exc.value.status_code == 401
    assert len(calls) == 1


@pytest.mark.parametrize(
    "exc,expected",
    [
        (TokenFetchError("获取 ops JWT 失败: 401", status_code=401), True),
        (TokenFetchError("获取 ops JWT 失败: 403", status_code=403), True),
        (TokenFetchError("获取 ops JWT 失败: 500", status_code=500), False),
        (FileUploadHttpError(401, "未授权"), True),
        (FileUploadHttpError(403, "无权限"), True),
        (FileUploadHttpError(422, "不支持的类型"), False),
        (FileUploadBusinessError(407, "未提供令牌"), True),
        (FileUploadBusinessError("407", "您已登出"), True),
        (FileUploadBusinessError("401", "未认证"), True),
        (FileUploadBusinessError(422, "不支持的文件类型: json"), False),
        (TimeoutError("timed out"), False),
    ],
)
def test_is_upload_auth_error_classifies_auth_and_non_auth(exc, expected):
    assert is_upload_auth_error(exc) is expected


def test_is_upload_auth_error_checks_cause_chain():
    root = TokenFetchError("获取 ops JWT 失败: 401", status_code=401)
    wrapped = RuntimeError("outer failure")
    wrapped.__cause__ = root
    assert is_upload_auth_error(wrapped) is True


def test_sanitize_upload_error_redacts_sensitive_text():
    exc = RuntimeError("Bearer eyJsecret.payload failed")
    sanitized = sanitize_upload_error(exc)
    assert sanitized["code"] == "RuntimeError"
    assert sanitized["message"] == "远端错误消息可能包含敏感信息，已隐藏"


def test_file_upload_recovers_from_token_fetch_401_via_auth_refresher(monkeypatch, tmp_path):
    """换票遇到 401 时，触发一次 auth_refresher 后使用新凭证重传成功。"""
    upload_file = tmp_path / "report.json"
    upload_file.write_text('{"ok":true}', encoding="utf-8")
    posted = []
    refreshes = 0

    class StaleSessionAuthClient:
        def get_token_by_session(self, session_id, alias):
            if session_id == "stale-sid":
                raise TokenFetchError("获取 ops JWT 失败: 401", status_code=401)
            assert session_id == "fresh-sid"
            assert alias == "ops"
            return "fresh-jwt"

    def fake_post(url, **kwargs):
        posted.append((url, kwargs["headers"], kwargs["cookies"]))
        return httpx.Response(200, json={"code": 200, "data": {"url": "https://oss.example/report.json"}})

    def refresher():
        nonlocal refreshes
        refreshes += 1
        return "fresh-sid", "fresh-jwt"

    monkeypatch.setattr(file_uploads.httpx, "post", fake_post)
    client = FileUploadClient(
        auth_client=StaleSessionAuthClient(),
        session_id="stale-sid",
        auth_refresher=refresher,
    )
    result = client.upload(upload_file, purpose="keepa_export")

    assert result.url == "https://oss.example/report.json"
    assert refreshes == 1
    assert len(posted) == 1
    assert posted[0][1]["Authorization"] == "Bearer fresh-jwt"
    assert posted[0][2] == {"polarisUserToken": "fresh-sid"}


def test_file_upload_recovers_from_business_407_via_auth_refresher(monkeypatch, tmp_path):
    """上传接口返回业务码 407 时，触发一次 auth_refresher 后重传成功。"""
    upload_file = tmp_path / "report.json"
    upload_file.write_text('{"ok":true}', encoding="utf-8")
    posted = []

    def fake_post(url, **kwargs):
        posted.append(kwargs["headers"]["Authorization"])
        if len(posted) == 1:
            return httpx.Response(200, json={"code": 407, "msg": "您已登出"})
        return httpx.Response(200, json={"code": 200, "data": {"url": "https://oss.example/ok.json"}})

    monkeypatch.setattr(file_uploads.httpx, "post", fake_post)
    client = FileUploadClient(
        auth_client=DummyAuthClient(),
        jwt="stale-jwt",
        session_id="stale-sid",
        auth_refresher=lambda: ("fresh-sid", "fresh-jwt"),
    )
    result = client.upload(upload_file, purpose="keepa_export")

    assert result.url == "https://oss.example/ok.json"
    assert posted == ["Bearer stale-jwt", "Bearer fresh-jwt"]


def test_file_upload_does_not_refresh_on_non_auth_error(monkeypatch, tmp_path):
    """非认证类错误（如 422 扩展名不允许）不应触发凭证刷新。"""
    upload_file = tmp_path / "report.json"
    upload_file.write_text('{"ok":true}', encoding="utf-8")
    refreshes = 0

    def refresher():
        nonlocal refreshes
        refreshes += 1
        return "fresh-sid", "fresh-jwt"

    monkeypatch.setattr(
        file_uploads.httpx,
        "post",
        lambda *args, **kwargs: httpx.Response(200, json={"code": 422, "msg": "不支持的文件类型: json"}),
    )
    client = FileUploadClient(
        auth_client=DummyAuthClient(),
        jwt="valid-jwt",
        session_id="valid-sid",
        auth_refresher=refresher,
    )
    with pytest.raises(file_uploads.FileUploadBusinessError) as caught:
        client.upload(upload_file, purpose="keepa_export")

    assert caught.value.business_code == 422
    assert refreshes == 0


def test_file_upload_retries_auth_refresh_at_most_once(monkeypatch, tmp_path):
    """刷新后再次遇到 401 必须停止，不能无限循环。"""
    upload_file = tmp_path / "report.json"
    upload_file.write_text('{"ok":true}', encoding="utf-8")
    refreshes = 0
    posts = 0

    def refresher():
        nonlocal refreshes
        refreshes += 1
        return "fresh-sid", "fresh-jwt"

    def fake_post(*args, **kwargs):
        nonlocal posts
        posts += 1
        return httpx.Response(401, json={"message": "still unauthorized"})

    monkeypatch.setattr(file_uploads.httpx, "post", fake_post)
    client = FileUploadClient(
        auth_client=DummyAuthClient(),
        jwt="stale-jwt",
        session_id="stale-sid",
        auth_refresher=refresher,
    )
    with pytest.raises(FileUploadHttpError) as caught:
        client.upload(upload_file, purpose="keepa_export")

    assert caught.value.status_code == 401
    assert refreshes == 1
    assert posts == 2


def test_file_upload_auto_uses_mcp_reauth_when_api_key_in_context(monkeypatch, tmp_path):
    """未显式传 auth_refresher 但存在 X-MCP-API-Key 上下文时，自动走 reauth_ops_upload_auth_sync。"""
    from opscli.mcp import ops_credentials

    upload_file = tmp_path / "report.json"
    upload_file.write_text('{"ok":true}', encoding="utf-8")
    reauth_calls = 0

    class StaleThenFreshAuth:
        def get_token_by_session(self, session_id, alias):
            if session_id == "stale-sid":
                raise TokenFetchError("获取 ops JWT 失败: 401", status_code=401)
            return "fresh-jwt"

    def fake_reauth():
        nonlocal reauth_calls
        reauth_calls += 1
        return "fresh-sid", "fresh-jwt"

    monkeypatch.setattr(ops_credentials, "reauth_ops_upload_auth_sync", fake_reauth)
    monkeypatch.setattr(
        file_uploads.httpx,
        "post",
        lambda *args, **kwargs: httpx.Response(200, json={"code": 200, "data": {"url": "https://oss.example/auto.json"}}),
    )

    token = mcp_request_ctx.set({"api_key": "mcp-key-auto"})
    try:
        result = FileUploadClient(
            auth_client=StaleThenFreshAuth(),
            session_id="stale-sid",
        ).upload(upload_file, purpose="keepa_export")
    finally:
        mcp_request_ctx.reset(token)

    assert result.url == "https://oss.example/auto.json"
    assert reauth_calls == 1
