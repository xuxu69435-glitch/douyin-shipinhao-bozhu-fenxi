"""test_fixture: synthetic device login, credentials, and SSE; no real account/network."""

import asyncio
import base64
import json
import os
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from app import codex, codex_catalog
from app.codex import CodexClient, CodexError, CodexInsightGenerator
from app.chatgpt_plan import make_generator
from app.runtime_settings import RuntimeSettings, load_runtime_settings, save_runtime_settings


def fixture_tokens(expires_in=3600):
    claims = {"https://api.openai.com/auth": {"chatgpt_account_id": "fixture-account"},
              "email": "fixture@example.invalid", "exp": time.time() + expires_in}
    token = "fixture." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".fixture"
    return {"access_token": token, "refresh_token": "fixture-refresh-secret", "expires_in": expires_in}


def response(data=None, status=200):
    return httpx.Response(status, json=data or {}, request=httpx.Request("POST", codex.ISSUER))


@pytest.fixture
def account(tmp_path):
    return CodexClient(tmp_path)


def start(account, monkeypatch):
    monkeypatch.setattr(account, "_post", lambda *args, **kwargs: response({
        "user_code": "TEST-1234", "device_auth_id": "fixture-private-device-id", "interval": 5}))
    state = account.start()
    account._pending["next_poll_at"] = 0
    return state["device"]["authorization_id"]


@pytest.mark.skipif(os.name != "nt", reason="actual Windows DPAPI integration")
def test_device_authorization_encrypts_and_restarts_without_exposing_tokens(account, monkeypatch, tmp_path):
    attempt = start(account, monkeypatch)
    public = json.dumps(account.status())
    assert "TEST-1234" in public and "fixture-private-device-id" not in public
    calls = []
    def post(path, **kwargs):
        calls.append((path, kwargs))
        return response({"authorization_code": "fixture-code", "code_verifier": "fixture-verifier"}
                        if len(calls) == 1 else fixture_tokens())
    monkeypatch.setattr(account, "_post", post)
    state = account.poll(attempt)
    assert state == {"status": "connected", "sharing": True, "identity": {"email": "fixture@example.invalid"}}
    assert calls[1][1]["data"]["redirect_uri"] == codex.ISSUER + "/deviceauth/callback"
    assert "fixture-refresh-secret" not in json.dumps(state)
    assert b"fixture-refresh-secret" not in account.path.read_bytes()
    assert b"fixture@example.invalid" not in account.path.read_bytes()
    assert CodexClient(tmp_path).status() == state
    account.disconnect()
    assert not account.path.exists() and not CodexClient(tmp_path).status()["sharing"]


@pytest.mark.skipif(os.name != "nt", reason="Windows device login")
def test_poll_interval_slowdown_expiry_and_stale_cancel(account, monkeypatch):
    attempt = start(account, monkeypatch)
    calls = []
    monkeypatch.setattr(account, "_post", lambda *args, **kwargs: (calls.append(1) or response(status=429)))
    assert account.poll(attempt)["device"]["interval"] == 10
    account.poll(attempt)
    assert len(calls) == 1
    account.cancel("different-attempt")
    assert account.status()["device"]["authorization_id"] == attempt
    account._pending["expires_at"] = 0
    assert account.poll(attempt)["status"] == "expired"
    assert len(calls) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows device login")
def test_cancel_fences_inflight_exchange_and_preserves_existing_login(account, monkeypatch):
    account._write(codex._tokens(fixture_tokens()))
    original = account.path.read_bytes()
    attempt = start(account, monkeypatch)
    def post(path, **kwargs):
        if path == "/oauth/token":
            account.cancel(attempt)
            return response(fixture_tokens())
        return response({"authorization_code": "fixture-code", "code_verifier": "fixture-verifier"})
    monkeypatch.setattr(account, "_post", post)
    assert account.poll(attempt)["sharing"]
    assert account.path.read_bytes() == original


@pytest.mark.skipif(os.name != "nt", reason="Windows device login")
def test_concurrent_polls_exchange_only_once(account, monkeypatch):
    attempt = start(account, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def post(path, **kwargs):
        calls.append(path)
        if path != "/oauth/token":
            entered.set()
            assert release.wait(5)
            return response({"authorization_code": "fixture-code", "code_verifier": "fixture-verifier"})
        return response(fixture_tokens())
    monkeypatch.setattr(account, "_post", post)
    result = []
    thread = threading.Thread(target=lambda: result.append(account.poll(attempt)))
    thread.start()
    try:
        assert entered.wait(5)
        assert account.poll(attempt)["status"] == "pending"
    finally:
        release.set()
        thread.join(5)
    assert result[0]["sharing"] and calls == ["/api/accounts/deviceauth/token", "/oauth/token"]


@pytest.mark.skipif(os.name != "nt", reason="Windows device login")
def test_consumed_authorization_is_not_replayed_after_exchange_timeout(account, monkeypatch):
    attempt = start(account, monkeypatch)
    def post(path, **kwargs):
        if path == "/oauth/token":
            raise CodexError("network_error", True)
        return response({"authorization_code": "fixture-code", "code_verifier": "fixture-verifier"})
    monkeypatch.setattr(account, "_post", post)
    with pytest.raises(CodexError):
        account.poll(attempt)
    assert "device" not in account.status()


@pytest.mark.skipif(os.name != "nt", reason="actual Windows DPAPI integration")
def test_refresh_rotation_is_shared_and_transient_errors_preserve_credentials(account, monkeypatch, tmp_path):
    tokens = codex._tokens(fixture_tokens())
    tokens["expires_at"] = 1
    account._write(tokens)
    original = account.path.read_bytes()
    monkeypatch.setattr(CodexClient, "_post", staticmethod(lambda *a, **k: response({"error": "temporary"}, 503)))
    with pytest.raises(CodexError):
        account.access()
    assert account.path.read_bytes() == original
    calls = []
    def post(*args, **kwargs):
        calls.append(kwargs)
        return response({**fixture_tokens(), "refresh_token": "fixture-rotated-secret"})
    monkeypatch.setattr(CodexClient, "_post", staticmethod(post))
    assert account.access()["refresh_token"] == "fixture-rotated-secret"
    assert CodexClient(tmp_path).access()["refresh_token"] == "fixture-rotated-secret"
    assert len(calls) == 1
    tokens["expires_at"] = 1
    account._write(tokens)
    monkeypatch.setattr(account, "_post", lambda *a, **k: response({"error": "invalid_grant"}, 400))
    with pytest.raises(CodexError, match="重新登录"):
        account.access()
    assert not account.path.exists()


def test_codex_settings_do_not_decrypt_api_key_and_cache_includes_effort(tmp_path, monkeypatch):
    from app import runtime_settings
    save_runtime_settings(tmp_path, RuntimeSettings(OPENAI_API_KEY="fixture-api-key"))
    original = json.loads((tmp_path / "model-settings.json").read_text())
    def forbidden(*args, **kwargs):
        raise AssertionError("separate API key must not be read")
    monkeypatch.setattr(runtime_settings, "_crypt_key", forbidden)
    save_runtime_settings(tmp_path, RuntimeSettings(model_provider="codex", CODEX_MODEL="fixture-model",
                                                  CODEX_REASONING_EFFORT="high"), preserve_key=True)
    settings = load_runtime_settings(tmp_path)
    assert settings.OPENAI_API_KEY is None
    generator = make_generator(settings, tmp_path)
    assert generator.cache_identity.endswith("fixture-model|high")
    field = "protected_api_key" if os.name == "nt" else "OPENAI_API_KEY"
    assert json.loads((tmp_path / "model-settings.json").read_text())[field] == original[field]


def test_catalog_filters_hidden_models_and_returns_account_reasoning_levels(account, monkeypatch):
    monkeypatch.setattr(codex_catalog, "stable_version", lambda: None)
    original = httpx.Client
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"models": [
            {"slug": "fixture-visible", "display_name": "Fixture", "supported_reasoning_levels": [
                {"effort": "low"}, {"effort": "high"}, {"effort": "unsupported"}]},
            {"slug": "fixture-hidden", "visibility": "hide"},
            {"slug": "fixture-audio", "input_modalities": ["audio"]}, None]})
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(account, "access", lambda: {"access_token": "fixture-secret", "account_id": "fixture-account"})
    assert account.models() == [{"slug": "fixture-visible", "displayName": "Fixture", "reasoning_levels": ["low", "high"]}]
    assert calls[0].headers["ChatGPT-Account-ID"] == "fixture-account"
    assert str(calls[0].url).startswith(codex.BASE_URL + "/models?")
    assert calls[0].url.params["client_version"] == codex_catalog.BASELINE


@pytest.mark.skipif(os.name != "nt", reason="actual Windows DPAPI integration")
def test_corrupt_credentials_are_reported_but_allow_reauthorization(account, monkeypatch):
    account.path.parent.mkdir(parents=True)
    account.path.write_bytes(b"test_fixture-corrupt-encrypted-data")
    assert account.status()["error"]["code"] == "credential_storage_failed"
    attempt = start(account, monkeypatch)
    assert account.status()["device"]["authorization_id"] == attempt
    account.cancel(attempt)
    assert account.disconnect() == {"status": "disconnected", "sharing": False}


def install_stream(monkeypatch, events, status=200):
    original_client = httpx.AsyncClient
    requests = []
    raw = ": test_fixture heartbeat\r\n\r\n" + "".join(
        "data: " + (json.dumps(item) if isinstance(item, dict) else item) + "\r\n\r\n" for item in events)
    def handle(request):
        requests.append(request)
        return httpx.Response(status, text=raw, headers={"Content-Type": "text/event-stream"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(CodexClient, "access", lambda self: {"access_token": "fixture-token", "account_id": "fixture-account"})
    return requests


def completed(text="{}", usage=None):
    return {"type": "response.completed", "response": {"status": "completed", "usage": usage or {},
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}}


def test_stream_requires_completed_and_sends_fixed_codex_route(account, monkeypatch):
    requests = install_stream(monkeypatch, [{"type": "response.output_text.delta", "delta": "{}"}, completed()])
    result = asyncio.run(account.generate("fixture-model", "instructions", "fixture-input", "high"))
    assert result["text"] == "{}"
    request = requests[0]
    assert str(request.url) == codex.BASE_URL + "/responses"
    body = json.loads(request.content)
    assert body["stream"] is True and body["store"] is False and body["reasoning"] == {"effort": "high"}
    assert "max_tokens" not in body and "max_output_tokens" not in body and "tools" not in body


def test_visual_inputs_use_responses_image_content_without_changing_auth_route(account, monkeypatch):
    requests = install_stream(monkeypatch, [completed()])
    content = [{"type": "text", "text": "original caption"},
               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,fixture"}}]
    asyncio.run(account.generate("fixture-model", "visual instructions", content, "medium"))
    body = json.loads(requests[0].content)
    assert body["input"][0]["content"] == [
        {"type": "input_text", "text": "original caption"},
        {"type": "input_image", "image_url": "data:image/jpeg;base64,fixture"}]


def test_visual_deadline_is_bounded_and_preserves_per_image_detail(account, monkeypatch):
    requests = install_stream(monkeypatch, [completed()])
    deadlines = []
    original_timeout = asyncio.timeout
    def timeout(seconds):
        deadlines.append(seconds)
        return original_timeout(seconds)
    monkeypatch.setattr(codex.asyncio, "timeout", timeout)
    content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,fixture", "detail": "low"}}]
    asyncio.run(account.generate("fixture", "instructions", content, "medium"))
    assert deadlines == [180]
    assert json.loads(requests[0].content)["input"][0]["content"][0]["detail"] == "low"


@pytest.mark.parametrize("events", [
    [{"type": "response.output_text.delta", "delta": "{}"}, "[DONE]"],
    [{"type": "response.failed"}], ["malformed-json"],
    [{"type": "response.completed", "response": {"status": "incomplete"}}],
    [{"type": "response.output_text.delta", "delta": "x" * 32769}],
    [completed("x" * 32769)], [completed("")],
])
def test_partial_invalid_and_excessive_output_is_rejected(account, monkeypatch, events):
    install_stream(monkeypatch, events)
    with pytest.raises(CodexError):
        asyncio.run(account.generate("fixture-model", "instructions", "input", "provider_default"))


def test_generator_reuses_evidence_retry_limit_and_records_usage(tmp_path, monkeypatch):
    generator = CodexInsightGenerator(tmp_path, "fixture-model")
    segments = [SimpleNamespace(segment_id=0, start_ms=0, end_ms=1000, text="test_fixture")]
    draft = {"summary": "测试摘要", "summary_segment_ids": [0], "primary_domain": "未分类", "secondary_topics": [],
             "content_format": "测试", "key_claims": [], "explicitly_stated_preferences": [], "discussed_entities": []}
    calls = []
    async def generate(*args):
        calls.append(args)
        return {"text": json.dumps({**draft, "summary_segment_ids": [999]} if len(calls) == 1 else draft),
                "usage": {"input_tokens": 10, "output_tokens": 5}}
    monkeypatch.setattr(generator.bridge, "generate", generate)
    assert asyncio.run(generator.generate(segments)) == {**draft, "visual_observations": [], "propagation": None}
    assert len(calls) == 2 and calls[0][2] == calls[1][2]
    assert generator.last_run["requests"] == 2 and generator.last_run["validation_retries"] == 1
    assert generator.last_run["prompt_tokens"] == 20 and generator.last_run["completion_tokens"] == 10
    assert generator.last_run["unreported_requests"] == 0
    async def denied(*args):
        raise CodexError("rate_limited")
    monkeypatch.setattr(generator.bridge, "generate", denied)
    with pytest.raises(CodexError):
        asyncio.run(generator.generate(segments))
    assert generator.last_run["requests"] == 1
    assert generator.last_run["unreported_requests"] == 1


def test_cancelled_generation_closes_http_stream(account, monkeypatch):
    original = httpx.AsyncClient
    closed = []
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"type":"response.created"}\n\n'
            await asyncio.sleep(60)
        async def aclose(self):
            closed.append(True)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowStream())), **kwargs))
    monkeypatch.setattr(account, "access", lambda: {"access_token": "fixture-token", "account_id": "fixture-account"})
    async def run():
        task = asyncio.create_task(account.generate("fixture-model", "instructions", "input", "provider_default"))
        await asyncio.sleep(.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert closed == [True]


def test_routes_require_desktop_token_and_do_not_start_network(client, auth, monkeypatch):
    for path in ("status", "models", "catalog"):
        assert client.get("/api/codex/" + path).status_code == 401
    for path in ("sign-in", "poll", "cancel", "disconnect", "open", "catalog"):
        assert client.post("/api/codex/" + path).status_code == 401
    def forbidden(*args, **kwargs):
        raise AssertionError("no network without account")
    monkeypatch.setattr(CodexClient, "_post", forbidden)
    monkeypatch.setattr(codex_catalog, "stable_version", forbidden)
    assert client.get("/api/codex/status", headers=auth).json() == {"status": "disconnected", "sharing": False}
    assert client.get("/api/codex/models", headers=auth).status_code == 502
    assert client.get("/api/codex/catalog", headers=auth).status_code == 502
    assert client.post("/api/codex/catalog", headers=auth).status_code == 502
    from app.models import TaskRecord
    with client.app.state.session_factory.begin() as session:
        session.add(TaskRecord(input_text="test_fixture", source_url="test_fixture", source_kind="local", max_videos=1, status="running"))
    assert client.post("/api/codex/sign-in", headers=auth).status_code == 409
    assert client.post("/api/codex/poll", headers=auth, json={"authorization_id": "test"}).status_code == 409
    assert client.post("/api/codex/disconnect", headers=auth).status_code == 409
