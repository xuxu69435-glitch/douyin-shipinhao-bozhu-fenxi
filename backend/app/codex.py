"""Application-owned ChatGPT device login and bounded Codex Responses requests.

Protocol follows the locally reviewed LangBot adapter. No credentials are read
from Codex, LangBot, browsers, or the existing Sign in with ChatGPT store.
"""

import base64
import asyncio
import json
import math
import os
from pathlib import Path
import secrets
import threading
import time
from datetime import datetime, timezone

import httpx

from .chatgpt_plan import ChatGPTPlanError, ChatGPTPlanInsightGenerator
from .codex_catalog import CatalogVersions
from .runtime_settings import _crypt_key

ISSUER = "https://auth.openai.com"
VERIFICATION_URI = ISSUER + "/codex/device"
BASE_URL = "https://chatgpt.com/backend-api/codex"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
_store_lock = threading.RLock()

ERRORS = {
    "device_login_disabled": "无法开始设备码登录，请在 ChatGPT 安全设置或工作区权限中启用设备码登录。",
    "sign_in_required": "请先使用设备码登录 ChatGPT；授权失效时请重新登录。",
    "network_error": "无法连接 ChatGPT，请检查网络后重试。",
    "invalid_response": "ChatGPT 返回了无效数据，请重试。",
    "authorization_failed": "设备授权失败，请重新获取验证码。",
    "credential_storage_failed": "无法读取或保存本机加密授权，请重新登录或检查数据目录。",
    "rate_limited": "ChatGPT 请求受到用量或频率限制，请稍后重试或检查套餐。",
    "access_denied": "ChatGPT 拒绝了请求，请检查套餐与工作区权限。",
    "invalid_request": "ChatGPT 不支持所选模型或请求参数，请刷新模型列表并检查配置。",
    "incomplete_response": "ChatGPT 响应未完整完成，结果未保存，请重试。",
    "output_limit": "ChatGPT 输出超过本次接收上限，结果未保存。",
    "timeout": "ChatGPT 请求超时，请稍后重试。",
    "cancelled": "本次 ChatGPT 请求已取消。",
    "windows_encryption_required": "设备码登录需要 Windows 用户加密存储。",
}


class CodexError(ChatGPTPlanError):
    def __str__(self):
        return ERRORS.get(self.code, "ChatGPT 服务暂时不可用，请稍后重试。")


def _claims(token):
    # Routing/display metadata only; never used as a local authentication identity.
    try:
        part = token.split(".")[1]
        value = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return value if isinstance(value, dict) else {}
    except (ValueError, IndexError, TypeError, AttributeError):
        return {}


def _tokens(data, previous=None):
    previous = previous or {}
    access = data.get("access_token")
    refresh = data.get("refresh_token") or previous.get("refresh_token")
    claims = [_claims(data.get("id_token")), _claims(access)]
    account = previous.get("account_id")
    identity = previous.get("identity", {})
    for claim in claims:
        namespace = claim.get("https://api.openai.com/auth") or {}
        if isinstance(namespace, dict) and isinstance(namespace.get("chatgpt_account_id"), str):
            account = namespace["chatgpt_account_id"]
        email = claim.get("email")
        if isinstance(email, str):
            identity = {"email": email[:254]}
    try:
        expiry = time.time() + float(data["expires_in"]) if "expires_in" in data else float(_claims(access).get("exp", 0))
        if not math.isfinite(expiry) or expiry <= time.time():
            raise ValueError
    except (ValueError, TypeError):
        raise CodexError("invalid_response") from None
    if not all(isinstance(value, str) and value for value in (access, refresh, account)):
        raise CodexError("invalid_response")
    return {"access_token": access, "refresh_token": refresh, "account_id": account,
            "expires_at": expiry, "identity": identity}


class CodexClient:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "codex" / "credentials.dpapi"
        self._pending = None
        self._phase = "disconnected"
        self._poll_lock = threading.Lock()
        self._catalog_lock = threading.Lock()
        self._versions = CatalogVersions(self.path.parent)
        self._session_revision = 0
        self._cancel = threading.Event()

    def _read(self):
        try:
            if not self.path.exists():
                return None
            data = json.loads(_crypt_key(self.path.read_bytes(), decrypt=True).decode("utf8"))
            if (not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k]
                    for k in ("access_token", "refresh_token", "account_id"))
                    or not isinstance(data.get("expires_at"), (int, float)) or not math.isfinite(data["expires_at"])):
                raise ValueError
            return data
        except (OSError, ValueError, KeyError, TypeError):
            raise CodexError("credential_storage_failed") from None

    def _write(self, tokens):
        if os.name != "nt":
            raise CodexError("windows_encryption_required")
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            protected = _crypt_key(json.dumps(tokens).encode("utf8"))
            temporary.write_bytes(protected)
            os.chmod(temporary, 0o600)
            temporary.replace(self.path)
        except (OSError, ValueError):
            raise CodexError("credential_storage_failed") from None
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _post(path, **kwargs):
        try:
            with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
                return client.post(ISSUER + path, headers={"Accept": "application/json"}, **kwargs)
        except httpx.HTTPError:
            raise CodexError("network_error", True) from None

    @staticmethod
    def _json(response):
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError:
            raise CodexError("invalid_response") from None

    def status(self):
        with _store_lock:
            if self._pending and self._pending["expires_at"] <= time.time():
                self._pending = None
                self._phase = "expired"
            error = None
            try:
                tokens = self._read()
            except CodexError as exc:
                tokens = None
                error = {"code": exc.code, "message": str(exc)}
            state = {"status": "connected" if tokens else self._phase, "sharing": bool(tokens)}
            if error:
                state["error"] = error
            if tokens:
                state["identity"] = tokens.get("identity", {})
            if self._pending and "user_code" in self._pending:
                state.update(status="pending", device={key: value for key, value in self._pending.items()
                                                       if key not in {"device_auth_id", "next_poll_at"}})
            return state

    def start(self):
        if os.name != "nt":
            raise CodexError("windows_encryption_required")
        # Fence an older in-flight exchange before creating a replacement code.
        with _store_lock:
            marker = secrets.token_urlsafe(24)
            self._pending = {"authorization_id": marker, "expires_at": time.time() + 900}
        try:
            response = self._post("/api/accounts/deviceauth/usercode", json={"client_id": CLIENT_ID})
            if response.status_code != 200:
                raise CodexError("device_login_disabled")
            data = self._json(response)
            code, device_id = data.get("user_code") or data.get("usercode"), data.get("device_auth_id")
            if not all(isinstance(value, str) and 0 < len(value) <= 256 for value in (code, device_id)):
                raise CodexError("invalid_response")
            try:
                interval = max(5, min(60, int(data.get("interval") or 5)))
                expiry = data.get("expires_at")
                if expiry is None:
                    expiry = time.time() + float(data.get("expires_in", 900))
                try:
                    expiry = float(expiry)
                except ValueError:
                    parsed = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                    expiry = parsed.replace(tzinfo=timezone.utc).timestamp() if parsed.tzinfo is None else parsed.timestamp()
                if not math.isfinite(expiry) or expiry <= time.time():
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                raise CodexError("invalid_response") from None
            with _store_lock:
                if not self._pending or self._pending["authorization_id"] != marker:
                    raise CodexError("cancelled")
                self._pending = {"authorization_id": marker, "device_auth_id": device_id, "user_code": code,
                                 "verification_uri": VERIFICATION_URI, "interval": interval,
                                 "expires_at": min(expiry, time.time() + 900), "next_poll_at": time.time() + interval}
                self._phase = "disconnected"
                return self.status()
        except CodexError:
            self.cancel(marker)
            raise

    def cancel(self, authorization_id=None):
        with _store_lock:
            if authorization_id is None or (self._pending and self._pending["authorization_id"] == authorization_id):
                self._pending = None
                self._phase = "disconnected"

    def poll(self, authorization_id):
        if not self._poll_lock.acquire(blocking=False):
            return self.status()
        try:
            with _store_lock:
                self.status()
                pending = self._pending
                if not pending or pending["authorization_id"] != authorization_id:
                    return self.status()
                if pending.get("next_poll_at", math.inf) > time.time():
                    return self.status()
                pending["next_poll_at"] = time.time() + pending["interval"]
            response = self._post("/api/accounts/deviceauth/token", json={
                "device_auth_id": pending["device_auth_id"], "user_code": pending["user_code"]})
            if response.status_code in {403, 404, 429}:
                with _store_lock:
                    if self._pending is pending and response.status_code == 429:
                        pending["interval"] = min(60, pending["interval"] + 5)
                        pending["next_poll_at"] = time.time() + pending["interval"]
                return self.status()
            if response.status_code != 200:
                raise CodexError("authorization_failed")
            data = self._json(response)
            if not all(isinstance(data.get(key), str) and data[key] for key in ("authorization_code", "code_verifier")):
                raise CodexError("invalid_response")
            # Never exchange the same authorization code twice, even after network failure.
            with _store_lock:
                if self._pending is not pending or pending["expires_at"] <= time.time():
                    return self.status()
                pending["next_poll_at"] = math.inf
            response = self._post("/oauth/token", data={
                "grant_type": "authorization_code", "client_id": CLIENT_ID,
                "code": data["authorization_code"], "code_verifier": data["code_verifier"],
                "redirect_uri": ISSUER + "/deviceauth/callback"})
            if response.status_code != 200:
                raise CodexError("authorization_failed")
            tokens = _tokens(self._json(response))
            with _store_lock:
                if self._pending is pending and pending["expires_at"] > time.time():
                    self._write(tokens)
                    self._session_revision += 1
                    self._pending = None
                return self.status()
        except CodexError as exc:
            if not exc.retryable or (self._pending and self._pending.get("next_poll_at") == math.inf):
                self.cancel(authorization_id)
            raise
        finally:
            self._poll_lock.release()

    def disconnect(self):
        with _store_lock:
            self.cancel()
            try:
                self.path.unlink(missing_ok=True)
                self._session_revision += 1
            except OSError:
                raise CodexError("credential_storage_failed") from None
            return self.status()

    def access(self):
        # Single backend process: serialize refresh across API and worker clients.
        with _store_lock:
            tokens = self._read()
            if not tokens:
                raise CodexError("sign_in_required")
            if tokens["expires_at"] > time.time() + 120:
                return tokens
            response = self._post("/oauth/token", data={"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                                        "refresh_token": tokens["refresh_token"]})
            error = self._json(response).get("error") if response.status_code in {400, 401, 403} else None
            error = error.get("code") if isinstance(error, dict) else error
            if error in {"invalid_grant", "refresh_token_reused", "refresh_token_expired", "refresh_token_revoked"}:
                self.disconnect()
                raise CodexError("sign_in_required")
            if response.status_code != 200:
                raise CodexError("network_error", True)
            refreshed = _tokens(self._json(response), tokens)
            self._write(refreshed)
            return refreshed

    @staticmethod
    def _headers(tokens):
        return {"Authorization": "Bearer " + tokens["access_token"], "ChatGPT-Account-ID": tokens["account_id"],
                "User-Agent": "DouyinAnalyst/0.1.28", "originator": "douyin-analyst", "OpenAI-Beta": "responses=experimental"}

    @staticmethod
    def _check(response):
        if response.status_code != 200:
            code = {401: "sign_in_required", 403: "access_denied", 429: "rate_limited", 400: "invalid_request"}.get(
                response.status_code, "upstream_error")
            raise CodexError(code)

    def models(self):
        return self.catalog()["models"]

    def catalog(self, force=False):
        with self._catalog_lock:
            with _store_lock:
                tokens = self.access()
                revision = self._session_revision
            versions = self._versions.candidates(force)
            version = versions[0]
            # At most two account reads, including either a network retry or a schema fallback.
            for attempt in range(2):
                if revision != self._session_revision:
                    raise CodexError("cancelled")
                try:
                    rows = self._models_for_version(tokens, version)
                except CodexError as exc:
                    if not attempt and exc.code == "network_error":
                        continue
                    if not attempt and len(versions) > 1 and exc.code in {"invalid_request", "invalid_response"}:
                        version = versions[1]
                        continue
                    raise
                if not rows and not attempt and len(versions) > 1:
                    version = versions[1]
                    continue
                with _store_lock:
                    if revision != self._session_revision:
                        raise CodexError("cancelled")
                    if rows:
                        self._versions.confirm(version, fallback=version != versions[0])
                    return {"models": rows, "version": version, "update": self._versions.status}

    def _models_for_version(self, tokens, version):
        try:
            with httpx.Client(timeout=14, follow_redirects=False, trust_env=False) as client:
                response = client.get(BASE_URL + "/models", params={"client_version": version}, headers=self._headers(tokens))
            self._check(response)
            data = self._json(response)
            if not isinstance(data.get("models"), list):
                raise CodexError("invalid_response")
            result = {}
            for item in data["models"]:
                if not isinstance(item, dict) or item.get("visibility") in ("hide", "hidden"):
                    continue
                slug = item.get("slug") or item.get("id")
                modalities = item.get("input_modalities") or ["text"]
                if (not isinstance(slug, str) or not slug.strip() or len(slug) > 200
                        or not isinstance(modalities, list) or "text" not in modalities):
                    continue
                levels = item.get("supported_reasoning_levels") or []
                if not isinstance(levels, list):
                    levels = []
                levels = [level.get("effort") if isinstance(level, dict) else level for level in levels]
                display_name = item.get("display_name")
                result[slug] = {"slug": slug, "displayName": display_name if isinstance(display_name, str) and display_name else slug,
                                "reasoning_levels": list(dict.fromkeys(level for level in levels
                                    if level in ("minimal", "low", "medium", "high", "xhigh")))}
            return list(result.values())
        except httpx.HTTPError:
            raise CodexError("network_error", True) from None

    async def generate(self, model, instructions, content, effort):
        tokens = await asyncio.to_thread(self.access)
        request_timeout = 180 if isinstance(content, list) or content.startswith("多模态分段结果：") else 90
        if isinstance(content, list):
            content = [{"type": "input_text", "text": part["text"]} if part["type"] == "text" else
                       {"type": "input_image", "image_url": part["image_url"]["url"],
                        **({"detail": part["image_url"]["detail"]} if "detail" in part["image_url"] else {})} for part in content]
        body = {"model": model, "instructions": instructions, "input": [{"role": "user", "content": content}],
                "store": False, "stream": True}
        if effort != "provider_default":
            body["reasoning"] = {"effort": effort}
        deadline = time.monotonic() + request_timeout
        try:
            async with asyncio.timeout(request_timeout), httpx.AsyncClient(timeout=httpx.Timeout(request_timeout, connect=15), follow_redirects=False, trust_env=False) as client:
                async with client.stream("POST", BASE_URL + "/responses", json=body, headers={**self._headers(tokens), "Accept": "text/event-stream"}) as response:
                    self._check(response)
                    from .model_stream import DraftPreview
                    preview = DraftPreview()
                    text, record, received = "", [], 0
                    async for line in response.aiter_lines():
                        if self._cancel.is_set():
                            raise CodexError("cancelled")
                        if time.monotonic() > deadline:
                            raise CodexError("timeout", True)
                        received += len(line)
                        if received > 2_000_000:
                            raise CodexError("output_limit")
                        if line.startswith("data:"):
                            record.append(line[5:].lstrip(" "))
                        elif not line and record:
                            value, record = "\n".join(record), []
                            if value == "[DONE]":
                                break
                            try:
                                event = json.loads(value)
                                if not isinstance(event, dict):
                                    raise ValueError
                            except ValueError:
                                raise CodexError("invalid_response") from None
                            kind = event.get("type")
                            if kind in {"error", "response.failed", "response.incomplete"}:
                                raise CodexError("incomplete_response")
                            if kind == "response.output_text.delta":
                                delta = event.get("delta")
                                if not isinstance(delta, str):
                                    raise CodexError("invalid_response")
                                text += delta
                                preview.feed(delta)
                            if len(text) > 32_768:
                                raise CodexError("output_limit")
                            if kind == "response.completed":
                                result = event.get("response") or {}
                                if result.get("status") != "completed":
                                    raise CodexError("incomplete_response")
                                if not text:
                                    text = "".join(part.get("text", "") for item in result.get("output", [])
                                                   if item.get("type") == "message" for part in item.get("content", [])
                                                   if part.get("type") == "output_text")
                                if not text or len(text) > 32_768:
                                    raise CodexError("output_limit" if text else "incomplete_response")
                                usage = result.get("usage") or {}
                                if not isinstance(usage, dict):
                                    raise CodexError("invalid_response")
                                return {"text": text, "usage": usage}
            raise CodexError("incomplete_response")
        except httpx.HTTPError:
            raise CodexError("network_error", True) from None
        except TimeoutError:
            raise CodexError("timeout", True) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise CodexError("invalid_response") from None


class CodexInsightGenerator(ChatGPTPlanInsightGenerator):
    supports_visual = True
    def __init__(self, data_dir, model, effort="provider_default"):
        self.bridge = CodexClient(data_dir)
        self.model = model
        self.effort = effort
        self.cache_identity = "chatgpt-codex-responses-v1|" + model + "|" + effort
        self.last_run = {}

    async def _send(self, instructions, content):
        self.last_run.update(provider="chatgpt_codex", reasoning_effort=self.effort,
                             request_timeout_seconds=180 if getattr(self, "_visual_materials", None) else 90)
        try:
            return await self.bridge.generate(self.model, instructions, content, self.effort)
        except asyncio.CancelledError:
            self.bridge._cancel.set()
            raise
