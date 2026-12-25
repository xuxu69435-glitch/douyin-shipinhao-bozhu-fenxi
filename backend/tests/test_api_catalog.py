"""Local, ephemeral test_fixture provider. No external API calls."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest

from app.api_catalog import CatalogError, read_api_models


@pytest.fixture
def provider():
    state = {"ids": [uuid4().hex, uuid4().hex], "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append(self.path)
            if self.headers.get("Authorization") != "Bearer test-fixture":
                self.send_error(401)
                return
            if self.path == "/v1/models":
                body = {"data": [{"id": state["ids"][0]}], "last_id": "first", "has_more": True}
            elif self.path == "/v1/models?after=first":
                body = {"data": [{"id": item} for item in state["ids"]], "has_more": False}
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", state
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_live_loopback_additions_removals_and_pagination_without_config_changes(client, auth, tmp_path, provider):
    url, server = provider
    body = {"OPENAI_BASE_URL": url, "OPENAI_API_KEY": "test-fixture", "OPENAI_MODEL": server["ids"][0]}
    assert client.post("/api/settings", headers=auth, json=body).status_code == 200
    file = tmp_path / "model-settings.json"
    original = file.read_bytes()

    def check():
        response = client.post("/api/settings/models", headers=auth, json={"OPENAI_BASE_URL":url+"/"})
        assert response.status_code == 200
        assert set(server["ids"]) == {item["slug"] for item in response.json()}
        assert len(response.json()) == len(server["ids"])
        assert file.read_bytes() == original

    check()
    server["ids"] = server["ids"][1:] + [uuid4().hex, uuid4().hex]
    check()
    assert server["requests"] == ["/v1/models", "/v1/models?after=first"] * 2


def test_saved_key_cannot_move_between_urls_via_query_or_save(client, auth, tmp_path, provider):
    url, server = provider
    body = {"OPENAI_BASE_URL":url, "OPENAI_API_KEY":"test-fixture"}
    assert client.post("/api/settings", headers=auth, json=body).status_code == 200
    file = tmp_path / "model-settings.json"
    original = file.read_bytes()
    for endpoint in ("/api/settings/models", "/api/settings"):
        for base in (url+"/other", "https://example.invalid/v1"):
            response = client.post(endpoint, headers=auth, json={"OPENAI_BASE_URL":base})
            assert response.status_code == 409
            assert "test-fixture" not in response.text and file.read_bytes() == original
    assert not server["requests"]
    clear = {"OPENAI_BASE_URL":url+"/other", "OPENAI_API_KEY":""}
    assert not client.post("/api/settings", headers=auth, json=clear).json()["api_key_configured"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"models": [{"slug":"future-id","display_name":"New name"}]},
    [{"model":"future-id","name":"New name"}],
    {"data": [{"id":"future-id","displayName":"New name"},{"id":"future-id"}]},
])
async def test_multiple_compatible_response_shapes(monkeypatch, body):
    old = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: old(**kw,transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=body))))
    assert await read_api_models("https://example.invalid", "test-fixture") == [
        {"slug":"future-id","displayName":"New name"}]


@pytest.mark.asyncio
async def test_redirects_and_loops_cannot_forward_credentials_or_yield_partial_results(monkeypatch):
    old = httpx.AsyncClient
    calls = []
    def handle(request):
        calls.append(str(request.url))
        if len(calls)==1:
            return httpx.Response(302, headers={"location":"https://elsewhere.invalid/models"})
        return httpx.Response(200, json={"data":["new-model"], "next_cursor":"same",
                                         "next":"https://elsewhere.invalid/models"})
    monkeypatch.setattr(httpx,"AsyncClient",lambda **kw:old(**kw,transport=httpx.MockTransport(handle)))
    with pytest.raises(CatalogError, match="302"):
        await read_api_models("https://example.invalid","test-fixture")
    with pytest.raises(CatalogError, match="分页"):
        await read_api_models("https://example.invalid","test-fixture")
    assert calls == ["https://example.invalid/models"]*2 + ["https://example.invalid/models?cursor=same"]
