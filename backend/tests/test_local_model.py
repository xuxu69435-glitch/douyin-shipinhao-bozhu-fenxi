"""test_fixture local model service. No real model, media or network required."""
import json
import os

import httpx
import pytest

from app.chatgpt_plan import make_generator, make_review_generator
from app.runtime_settings import RuntimeSettings, load_runtime_settings, save_runtime_settings
from app.worker import PrerequisiteMissing


def test_diagnostics_reports_backend_platform(client, auth):
    result = client.get("/api/diagnostics", headers=auth)
    assert result.json()["platform"] == ("windows" if os.name == "nt" else "linux")


def test_environment_for_headless_server_does_not_inherit_cloud_settings(tmp_path, monkeypatch):
    for name, value in {
        "ANALYST_MODEL_PROVIDER": "local", "LOCAL_BASE_URL": "http://[::1]:8080/v1/",
        "LOCAL_MODEL": " test_fixture ", "LOCAL_VISION": "1", "ANALYST_PERFORMANCE_MODE": "low_memory",
        "WHISPER_MODEL": "base", "OPENAI_API_KEY": "test_fixture", "OPENAI_BASE_URL": "invalid",
    }.items():
        monkeypatch.setenv(name, value)
    settings = load_runtime_settings(tmp_path)
    assert settings.model_provider == "local"
    assert settings.LOCAL_BASE_URL == "http://[::1]:8080/v1"
    assert settings.LOCAL_MODEL == "test_fixture" and settings.LOCAL_VISION
    assert settings.OPENAI_API_KEY is None and not settings.OPENAI_BASE_URL
    assert settings.performance_mode == "low_memory" and settings.whisper_model == "base"

    # Existing settings take precedence, including the defaults of older files.
    (tmp_path / "model-settings.json").write_text('{"model_provider":"codex"}', encoding="utf8")
    old = load_runtime_settings(tmp_path)
    assert old.model_provider == "codex" and old.performance_mode == "auto"
    assert old.LOCAL_BASE_URL == "http://127.0.0.1:11434/v1" and not old.LOCAL_VISION
    assert not old.LOCAL_MODEL and old.whisper_model == "small"


def test_local_modes_have_distinct_cache_and_no_cloud_fallback(tmp_path):
    settings = RuntimeSettings(model_provider="local", OPENAI_MODEL="test_fixture",
                               OPENAI_BASE_URL="http://127.0.0.1:11434/v1", OPENAI_API_KEY="test_fixture")
    with pytest.raises(PrerequisiteMissing):
        make_generator(settings, tmp_path)
    settings.LOCAL_MODEL = settings.OPENAI_MODEL
    text = make_review_generator(settings, tmp_path)
    settings.LOCAL_VISION = True
    vision = make_review_generator(settings, tmp_path)
    settings.model_provider = "api"
    conventional = make_review_generator(settings, tmp_path)
    assert not text.supports_visual and vision.supports_visual
    assert text.require_grounding and vision.require_propagation
    assert len({g.cache_identity for g in (text, vision, conventional)}) == 3
    assert text.request_headers == vision.request_headers == {}
    assert conventional.request_headers["Authorization"] == "Bearer test_fixture"


@pytest.mark.parametrize("value", [
    "http://127.0.0.1.example.invalid/v1", "https://external.invalid/v1", "file:///tmp/test_fixture",
    "http://test_fixture@localhost/v1", "http://localhost:11434/v1?key=test_fixture",
    "http://[::1]:99999/v1", "http://localhost:0/v1", "http://localhost/v1/chat/completions",
    "http://localhost/v1/models", "http://localhost:11434/v1#test_fixture",
])
def test_local_base_validation_does_not_echo_input(client, auth, value):
    for path in ("/api/settings", "/api/settings/models"):
        response = client.post(path, headers=auth, json={"model_provider": "local", "LOCAL_BASE_URL": value})
        assert response.status_code == 422 and "test_fixture" not in response.text


def test_local_discovery_and_model_probe_use_only_selected_server(tmp_path, client, auth, monkeypatch):
    base = "http://localhost:1234/v1"
    original = RuntimeSettings(OPENAI_BASE_URL="https://example.invalid/v1", OPENAI_MODEL="other",
                               OPENAI_API_KEY="test_fixture_private")
    save_runtime_settings(tmp_path, original)
    config = original.model_dump(exclude={"OPENAI_API_KEY"})
    config.update(model_provider="local", LOCAL_BASE_URL=base, LOCAL_MODEL="test_fixture",
                  performance_mode="low_memory")
    saved = client.post("/api/settings", headers=auth, json=config)
    assert saved.status_code == 200 and saved.json()["api_key_configured"]
    assert "test_fixture_private" not in saved.text and isinstance(saved.json()["auto_low_memory"], bool)
    assert load_runtime_settings(tmp_path).OPENAI_API_KEY is None
    assert load_runtime_settings(tmp_path, include_api_key=True).OPENAI_API_KEY == original.OPENAI_API_KEY
    assert client.get("/api/settings", headers=auth).json()["performance_mode"] == "low_memory"
    calls = []
    original_client = httpx.AsyncClient

    def handle(request):
        calls.append(str(request.url))
        assert "Authorization" not in request.headers and "Cookie" not in request.headers
        if request.method == "GET":
            if request.url.query:
                return httpx.Response(200, json={"data": ["test_fixture"]})
            return httpx.Response(200, json={"data": ["another"], "next_cursor": "2"})
        assert json.loads(request.content)["model"] == "test_fixture"
        assert b"test_fixture_private" not in request.content
        answer = {"summary": "test_fixture", "summary_segment_ids": [0], "primary_domain": "测试",
                  "secondary_topics": [], "content_format": "测试", "key_claims": [],
                  "explicitly_stated_preferences": []}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    def build_client(**options):
        assert options["trust_env"] is False and options["follow_redirects"] is False
        return original_client(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(httpx, "AsyncClient", build_client)
    result = client.post("/api/settings/models", headers=auth, json=config)
    assert [item["slug"] for item in result.json()] == ["another", "test_fixture"]
    assert client.post("/api/settings/test", headers=auth).status_code == 200
    assert calls == [base + "/models", base + "/models?cursor=2", base + "/chat/completions"]
    assert client.get("/api/videos", headers=auth).json() == []
