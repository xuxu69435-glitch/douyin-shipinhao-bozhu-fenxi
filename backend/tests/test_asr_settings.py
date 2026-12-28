"""Offline settings checks. All secrets, endpoints and directory contents are test_fixture data."""

import json
import os
import stat
from types import SimpleNamespace

import pytest

from app import runtime_settings as runtime
from app.runtime_settings import RuntimeSettings, load_runtime_settings, save_runtime_settings


def _settings():
    return dict(OPENAI_BASE_URL="https://analysis.invalid/v1", OPENAI_MODEL="test_fixture-analysis",
                OPENAI_API_KEY="fixture-analysis-key", asr_mode="custom",
                ASR_BASE_URL="https://speech.invalid/v1/", ASR_API_KEY=" fixture-speech-key ",
                ASR_MODEL=" test_fixture-speech ")


def test_new_default_and_legacy_local_upgrade(client, auth, tmp_path, monkeypatch):
    monkeypatch.delenv("ASR_MODE", raising=False)
    assert RuntimeSettings().asr_mode == "follow"
    assert client.get("/api/settings", headers=auth).json()["asr_mode"] == "follow"
    old_file = tmp_path / "model-settings.json"
    old_file.write_text('{"whisper_model":"base","OPENAI_MODEL":"test_fixture"}', encoding="utf8")
    original = old_file.read_bytes()
    monkeypatch.setenv("ASR_MODE", "custom")
    monkeypatch.setenv("ASR_API_KEY", "test_fixture")
    assert load_runtime_settings(tmp_path).ASR_API_KEY is None
    assert client.get("/api/settings", headers=auth).json()["asr_mode"] == "local"
    assert old_file.read_bytes() == original
    # An older client saving an unrelated setting cannot turn on audio uploads.
    saved = client.post("/api/settings", headers=auth, json={"whisper_model": "tiny"}).json()
    assert saved["asr_mode"] == "local" and saved["OPENAI_MODEL"] == "test_fixture"
    assert client.post("/api/settings", headers=auth, json={"asr_mode": "follow"}).json()["asr_mode"] == "follow"


def test_asr_key_is_private_and_preserved_across_mode_changes(client, auth, tmp_path):
    body = _settings()
    response = client.post("/api/settings", headers=auth, json=body)
    assert response.status_code == 200
    for result in (response, client.get("/api/settings", headers=auth)):
        view = result.json()
        assert view["api_key_configured"] and view["asr_api_key_configured"]
        assert "ASR_API_KEY" not in view and "OPENAI_API_KEY" not in view
        assert "fixture-speech-key" not in result.text and "fixture-analysis-key" not in result.text
    path = tmp_path / "model-settings.json"
    original = json.loads(path.read_text(encoding="utf8"))
    if os.name == "nt":
        assert "fixture-speech-key" not in path.read_text(encoding="utf8")
        assert "ASR_API_KEY" not in original
        field = "protected_asr_api_key"
    else:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        field = "ASR_API_KEY"

    for mode in ("local", "follow", "custom"):
        result = client.post("/api/settings", headers=auth, json={"asr_mode": mode, "ASR_API_KEY": None})
        assert result.status_code == 200 and result.json()["asr_api_key_configured"]
        assert json.loads(path.read_text(encoding="utf8"))[field] == original[field]
        settings = load_runtime_settings(tmp_path)
        assert settings.ASR_BASE_URL == "https://speech.invalid/v1"
        assert settings.ASR_MODEL == "test_fixture-speech"
        assert settings.OPENAI_API_KEY.get_secret_value() == "fixture-analysis-key"
        if mode == "custom":
            assert settings.ASR_API_KEY.get_secret_value() == "fixture-speech-key"
        else:
            assert settings.ASR_API_KEY is None
        public = settings.public_view(tmp_path)
        assert "ASR_API_KEY" not in public and "OPENAI_API_KEY" not in public


def test_asr_address_change_is_atomic_and_keys_are_independent(client, auth, tmp_path):
    body = _settings()
    assert client.post("/api/settings", headers=auth, json=body).status_code == 200
    path = tmp_path / "model-settings.json"
    original = path.read_bytes()
    change = {"ASR_BASE_URL": "https://other.invalid/v1", "ASR_API_KEY": None}
    response = client.post("/api/settings", headers=auth, json={**change, "OPENAI_API_KEY": ""})
    assert response.status_code == 409 and "语音" in response.text
    assert path.read_bytes() == original
    replace = client.post("/api/settings", headers=auth, json={**change, "ASR_API_KEY": "fixture-new-key"})
    assert replace.status_code == 200 and "fixture-new-key" not in replace.text
    assert load_runtime_settings(tmp_path).ASR_API_KEY.get_secret_value() == "fixture-new-key"
    clear = client.post("/api/settings", headers=auth, json={"ASR_API_KEY": "", "ASR_BASE_URL": ""})
    assert clear.status_code == 200 and not clear.json()["asr_api_key_configured"]
    settings = load_runtime_settings(tmp_path)
    assert settings.ASR_API_KEY is None
    assert settings.OPENAI_API_KEY.get_secret_value() == "fixture-analysis-key"


def test_simulated_posix_persistence_requests_private_permissions(tmp_path, monkeypatch):
    permissions = []
    monkeypatch.setattr(runtime, "os", SimpleNamespace(
        name="posix", getenv=os.getenv, chmod=lambda path, mode: permissions.append(mode)))
    monkeypatch.setattr(runtime, "_crypt_key", lambda *a, **kw: pytest.fail("Unexpected DPAPI access"))
    save_runtime_settings(tmp_path, RuntimeSettings(**_settings()))
    assert permissions == [0o600]
    settings = load_runtime_settings(tmp_path, asr_only=True)
    assert settings.OPENAI_API_KEY is None and settings.ASR_API_KEY.get_secret_value() == "fixture-speech-key"
    public = runtime.public_runtime_settings(tmp_path)
    assert public["asr_api_key_configured"] and not public["api_key_encrypted"]
    assert "fixture-speech-key" not in json.dumps(public)


def test_discovery_and_collection_do_not_unlock_unrelated_credentials(client, auth, tmp_path, monkeypatch):
    save_runtime_settings(tmp_path, RuntimeSettings(**_settings()))
    model_only = load_runtime_settings(tmp_path, include_api_key=True)
    assert model_only.OPENAI_API_KEY and model_only.ASR_API_KEY is None
    speech_only = load_runtime_settings(tmp_path, asr_only=True)
    assert speech_only.OPENAI_API_KEY is None and speech_only.ASR_API_KEY
    monkeypatch.setattr(runtime, "_crypt_key", lambda *a, **kw: pytest.fail("Unexpected credential access"))
    assert client.get("/api/settings", headers=auth).json()["asr_api_key_configured"]
    probe = load_runtime_settings(tmp_path, include_api_key=False)
    assert probe.ASR_API_KEY is None and probe.OPENAI_API_KEY is None
    result = client.post("/api/settings", headers=auth, json={"asr_mode": "follow"})
    assert result.status_code == 200 and result.json()["asr_api_key_configured"]


def test_connection_probes_ignore_corrupt_unrelated_secrets(client, auth, tmp_path, monkeypatch):
    from app.api_transcription import ApiTranscriber
    from app.insights import OpenAICompatibleInsightGenerator

    save_runtime_settings(tmp_path, RuntimeSettings(**_settings()))
    path = tmp_path / "model-settings.json"
    original = json.loads(path.read_text(encoding="utf8"))

    def test_speech(self):
        assert self._key == "fixture-speech-key"
        return "test_fixture"

    async def test_model(self, segments):
        assert self.api_key == "fixture-analysis-key"
        return {"summary": "test_fixture", "summary_segment_ids": [0], "primary_domain": "测试",
                "secondary_topics": [], "content_format": "测试", "key_claims": [],
                "explicitly_stated_preferences": []}

    monkeypatch.setattr(ApiTranscriber, "test_connection", test_speech)
    monkeypatch.setattr(OpenAICompatibleInsightGenerator, "generate", test_model)
    path.write_text(json.dumps({**original, "protected_api_key": "invalid!"}), encoding="utf8")
    result = client.post("/api/settings/asr-test", headers=auth)
    assert result.status_code == 200 and result.json()["message"] == "test_fixture"
    assert load_runtime_settings(tmp_path, asr_only=True).OPENAI_API_KEY is None
    path.write_text(json.dumps({**original, "protected_asr_api_key": "invalid!"}), encoding="utf8")
    assert client.post("/api/settings/test", headers=auth).status_code == 200
    for mode in ("follow", "local"):
        path.write_text(json.dumps({**original, "asr_mode": mode, "protected_asr_api_key": "invalid!"}),
                        encoding="utf8")
        settings = load_runtime_settings(tmp_path, asr_only=True)
        assert settings.ASR_API_KEY is None
        assert bool(settings.OPENAI_API_KEY) == (mode == "follow")


def test_asr_environment_keys_are_scoped(tmp_path, monkeypatch):
    for name, value in _settings().items():
        monkeypatch.setenv(name.upper(), value)
    monkeypatch.setenv("ANALYST_MODEL_PROVIDER", "api")
    settings = load_runtime_settings(tmp_path)
    assert settings.ASR_API_KEY.get_secret_value() == "fixture-speech-key"
    assert settings.ASR_BASE_URL == "https://speech.invalid/v1" and settings.ASR_MODEL == "test_fixture-speech"
    assert settings.OPENAI_API_KEY.get_secret_value() == "fixture-analysis-key"
    assert load_runtime_settings(tmp_path, asr_only=True).OPENAI_API_KEY is None
    assert load_runtime_settings(tmp_path, include_asr_key=False).ASR_API_KEY is None
    original = os.getenv

    def guarded_getenv(name, *args):
        assert name != "ASR_API_KEY"
        return original(name, *args)

    monkeypatch.setattr(runtime.os, "getenv", guarded_getenv)
    assert load_runtime_settings(tmp_path, include_api_key=False).ASR_API_KEY is None
    for mode in ("follow", "local"):
        monkeypatch.setenv("ASR_MODE", mode)
        settings = load_runtime_settings(tmp_path, asr_only=True)
        assert settings.ASR_API_KEY is None
        assert bool(settings.OPENAI_API_KEY) == (mode == "follow")
        assert settings.ASR_MODEL == "test_fixture-speech"


@pytest.mark.parametrize("base", [
    "http://external.invalid/v1", "http://localhost.invalid/v1", "http://localhost:0/v1",
    "https://test_fixture@external.invalid/v1", "https://external.invalid/v1?key=test_fixture",
    "http://127.0.0.1:1234/v1#test_fixture", "https://external.invalid/v1/audio/transcriptions",
    "https://external.invalid:99999/v1", "https://external.invalid/v1/chat/completions",
])
def test_asr_endpoint_validation_does_not_echo_request(client, auth, base):
    body = dict(_settings(), ASR_BASE_URL=base)
    result = client.post("/api/settings", headers=auth, json=body)
    assert result.status_code == 422
    assert "test_fixture" not in result.text and "fixture-speech-key" not in result.text


@pytest.mark.parametrize("base", [
    "http://localhost:8000/v1", "http://127.0.0.1:1234/v1", "http://[::1]:8900/v1",
    "https://server.invalid/v1",
])
def test_asr_allowed_addresses(base):
    assert RuntimeSettings(ASR_BASE_URL=f" {base}/ ").ASR_BASE_URL == base
