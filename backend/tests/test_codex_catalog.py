"""Synthetic catalog traffic only. Never read a live account."""
import httpx
import pytest

from app import codex_catalog as metadata
from app.codex import BASE_URL, CodexClient, CodexError


@pytest.fixture
def source(tmp_path, monkeypatch):
    original = httpx.Client
    calls = []
    settings = {"latest": "0.200.0", "models": [{"slug": "new-model"}]}
    client = CodexClient(tmp_path)
    token = dict(account_id="fixture-account", access_token="fixture-value")
    monkeypatch.setattr(client, "access", lambda: token)

    def handle(request):
        if str(request.url) == metadata.DIST_TAGS:
            calls.append("public")
            for key in ("Authorization", "ChatGPT-Account-ID", "Cookie"):
                assert key not in request.headers
            if settings.get("offline"):
                raise httpx.ConnectTimeout("test_fixture")
            if settings.get("redirect"):
                return httpx.Response(302, headers={"location": "https://example.invalid"})
            return httpx.Response(200, json={"latest":settings["latest"], "alpha":"9.999.0-alpha.1"},
                                  headers={"set-cookie": "fixture=untrusted"})
        assert str(request.url).split("?")[0] == BASE_URL + "/models"
        assert "Cookie" not in request.headers
        assert request.headers["Authorization"] == "Bearer fixture-value"
        assert request.headers["ChatGPT-Account-ID"] == token["account_id"]
        version = request.url.params["client_version"]
        calls.append((token["account_id"],version))
        if settings.get("timeouts", 0) > 0:
            settings["timeouts"] -= 1
            raise httpx.ConnectTimeout("test_fixture")
        if settings.get("disconnect"):
            client.disconnect()
        if version == settings["latest"] and settings.get("fail"):
            return httpx.Response(settings["fail"], json={"models":[]})
        return httpx.Response(200, json={"models":settings["models"]})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    return client, settings, calls, token


def test_refresh_updates_schema_reuses_only_version_and_isolates_accounts(source, tmp_path):
    client, settings, calls, token = source
    assert client.catalog()["version"] == "0.200.0"
    assert client._versions.file.read_text() == "0.200.0"
    token["account_id"] = "fixture-other"
    settings.update(latest="0.201.0",models=[{"slug":"other-model"}])
    assert client.models()[0]["slug"] == "other-model"
    assert calls == ["public",("fixture-account","0.200.0"),("fixture-other","0.200.0")]
    assert client.catalog(force=True)["version"] == "0.201.0"
    settings["offline"] = True
    restarted = CodexClient(tmp_path)
    restarted.access = client.access
    result = restarted.catalog()
    assert result["version"] == "0.201.0" and result["update"] == "unavailable"
    assert "fixture" not in str(result)


@pytest.mark.parametrize("bad", ["999.999.999-dev", "v0.200.0", "https://example.invalid", None, [1], "1.2.3\n"])
def test_only_stable_versions_are_used(source, bad):
    client, settings, calls, _ = source
    settings["latest"] = bad
    assert client.catalog()["version"] == metadata.BASELINE
    assert not client._versions.file.exists()


@pytest.mark.parametrize("failure", [200, 400])
def test_empty_or_rejected_schema_falls_back_only_once(source, failure):
    client, settings, calls, _ = source
    settings["fail"] = failure
    result = client.catalog()
    assert result["update"] == "fallback" and result["version"] == metadata.BASELINE
    assert result["models"][0]["slug"] == "new-model"
    assert calls == ["public", ("fixture-account","0.200.0"), ("fixture-account",metadata.BASELINE)]
    assert not client._versions.file.exists()
    client.catalog()
    assert calls[-1] == ("fixture-account", metadata.BASELINE) and len(calls) == 4


@pytest.mark.parametrize("status", [401,403,429,500])
def test_never_retries_account_errors_as_a_schema_problem(source, status):
    client, settings, calls, _ = source
    settings["fail"] = status
    with pytest.raises(CodexError):
        client.catalog()
    assert len(calls) == 2
    assert not client._versions.file.exists()


def test_skips_redirects_and_refreshes_when_cache_expires(source):
    client, settings, calls, _ = source
    settings["redirect"] = True
    assert client.catalog()["update"] == "unavailable"
    settings["redirect"] = False
    client._versions.next_check = 0
    assert client.catalog()["version"] == "0.200.0"
    assert calls.count("public") == 2


def test_no_late_result_after_disconnect(source):
    client, settings, calls, _ = source
    settings["disconnect"] = True
    with pytest.raises(CodexError) as exc:
        client.catalog()
    assert exc.value.code == "cancelled" and not client._versions.file.exists()


def test_transport_retry_uses_same_version_and_is_bounded(source):
    client, settings, calls, _ = source
    settings["timeouts"] = 1
    assert client.catalog()["update"] == "checked"
    assert len(calls) == 3 and calls[1] == calls[2]
    settings["timeouts"] = 3
    with pytest.raises(CodexError) as exc:
        client.catalog()
    assert exc.value.code == "network_error" and len(calls) == 5


def test_authenticated_automatic_and_forced_refresh(client, auth, monkeypatch):
    def catalog(self, force=False):
        return dict(version="0.200.0",models=[],forced=force)
    monkeypatch.setattr(CodexClient, "catalog", catalog)
    assert not client.get("/api/codex/catalog",headers=auth).json()["forced"]
    assert client.post("/api/codex/catalog",headers=auth).json()["forced"]
