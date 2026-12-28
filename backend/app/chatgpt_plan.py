"""Official local DevKit bridge; never reads another application's login state."""

import asyncio
import base64
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
import webbrowser

from .media import subprocess_options
from .live_progress import emit
from .model_stream import DraftPreview
from .runtime_settings import _crypt_key


class ChatGPTPlanError(RuntimeError):
    def __init__(self, code, retryable=False):
        self.code = code
        self.retryable = retryable
        super().__init__(f"ChatGPT 套餐连接未完成（{code}），请检查登录、授权和套餐用量")


def bridge_files():
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS) / "chatgpt-bridge"
        return str(root / "node.exe"), root / "bridge.mjs"
    root = Path(__file__).resolve().parents[2] / "auth-helper"
    return shutil.which("node") or "node", root / "dist" / "bridge.mjs"


def private_environment():
    # No inherited API keys, Node preload/debug hooks, or account/project overrides.
    allowed = {"systemroot", "windir", "path", "pathext", "temp", "tmp", "userprofile",
               "localappdata", "appdata", "programfiles", "programfiles(x86)", "systemdrive"}
    return {key: value for key, value in os.environ.items() if key.lower() in allowed}


class ChatGPTPlanBridge:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self._thread = None
        self._cancel = threading.Event()
        self._error = None
        self._lock = threading.Lock()

    @property
    def connecting(self):
        return self._thread is not None and self._thread.is_alive()

    def call(self, op, args=None, timeout=35):
        node, script = bridge_files()
        if not script.is_file():
            raise ChatGPTPlanError("bridge_not_built")
        if os.name != "nt":
            raise ChatGPTPlanError("windows_encryption_required")
        try:
            process = subprocess.Popen([node, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=private_environment(), **subprocess_options())
        except OSError as exc:
            raise ChatGPTPlanError("bridge_runtime_unavailable") from exc
        messages = queue.Queue()
        preview = DraftPreview()

        def read():
            try:
                while line := process.stdout.readline(1_000_001):
                    if len(line) > 1_000_000:
                        break
                    messages.put(json.loads(line))
            except (ValueError, OSError):
                pass
            finally:
                messages.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()

        def send(value):
            process.stdin.write((json.dumps(value, ensure_ascii=True) + "\n").encode("utf8"))
            process.stdin.flush()

        try:
            send({"op": op, "args": args or {}, "storageDir": str((self.data_dir / "chatgpt").resolve())})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if op in {"sign-in", "generate"} and self._cancel.is_set():
                    raise ChatGPTPlanError("cancelled")
                try:
                    message = messages.get(timeout=min(0.2, max(0.01, deadline - time.monotonic())))
                except queue.Empty:
                    continue
                if message is None:
                    raise ChatGPTPlanError("bridge_interrupted")
                kind = message.get("type")
                if kind == "output_delta" and op == "generate" and isinstance(message.get("value"), str):
                    preview.feed(message["value"])
                    continue
                if kind == "result":
                    return message.get("value")
                if kind == "error":
                    code = message.get("code", "bridge_operation_failed")
                    if not isinstance(code, str) or not code.replace("_", "").isalnum() or len(code) > 100:
                        code = "bridge_operation_failed"
                    raise ChatGPTPlanError(code, message.get("retryable") is True)
                if kind in {"encrypt", "decrypt"}:
                    try:
                        value = base64.b64decode(message["value"], validate=True)
                        reply = base64.b64encode(_crypt_key(value, decrypt=kind == "decrypt")).decode("ascii")
                        send({"id": message["id"], "value": reply})
                    except (OSError, ValueError):
                        send({"id": message["id"], "error": True})
                elif kind == "browser" and op == "sign-in":
                    url = message.get("value", "")
                    parsed = urlsplit(url)
                    if (parsed.scheme != "https" or parsed.hostname != "auth.openai.com"
                            or parsed.username or parsed.password or parsed.port not in (None, 443)):
                        raise ChatGPTPlanError("invalid_authorization_url")
                    if not webbrowser.open(url):
                        raise ChatGPTPlanError("browser_open_failed")
                    send({"id": message["id"], "value": True})
                else:
                    raise ChatGPTPlanError("invalid_bridge_message")
            raise ChatGPTPlanError("timeout", True)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            reader.join(timeout=1)

    def status(self):
        if self.connecting:
            return {"status": "connecting", "sharing": False}
        state = self.call("status", timeout=10)
        if self._error:
            state["error"] = {"code": self._error.code, "message": str(self._error)}
        return state

    def sign_in(self):
        with self._lock:
            if self.connecting:
                return {"status": "connecting", "sharing": False}
            self._cancel.clear()
            self._error = None

            def run():
                try:
                    self.call("sign-in", timeout=245)
                except ChatGPTPlanError as exc:
                    self._error = exc

            self._thread = threading.Thread(target=run, daemon=True)
            self._thread.start()
        return {"status": "connecting", "sharing": False}

    def cancel(self):
        self._cancel.set()
        if self._thread:
            self._thread.join(timeout=2)


def make_generator(configuration, data_dir):
    from .insights import LocalInsightGenerator, OpenAICompatibleInsightGenerator
    from .worker import PrerequisiteMissing
    if configuration.model_provider == "local":
        if not configuration.LOCAL_MODEL:
            raise PrerequisiteMissing("LLM_NOT_CONFIGURED", "请先启动本地模型服务，并在模型与数据设置中选择本地模型")
        return LocalInsightGenerator(configuration.LOCAL_BASE_URL, configuration.LOCAL_MODEL,
                                     vision=configuration.LOCAL_VISION)
    if configuration.model_provider == "codex":
        from .codex import CodexInsightGenerator
        if not configuration.CODEX_MODEL:
            raise PrerequisiteMissing("CHATGPT_NOT_CONFIGURED", "请使用设备码登录 ChatGPT，并选择账户可用模型")
        return CodexInsightGenerator(data_dir, configuration.CODEX_MODEL, configuration.CODEX_REASONING_EFFORT)
    if configuration.model_provider == "chatgpt":
        if not configuration.CHATGPT_MODEL:
            raise PrerequisiteMissing("CHATGPT_NOT_CONFIGURED", "请使用 ChatGPT 登录，并选择账户可用的模型")
        return ChatGPTPlanInsightGenerator(data_dir, configuration.CHATGPT_MODEL)
    key = configuration.OPENAI_API_KEY.get_secret_value() if configuration.OPENAI_API_KEY else ""
    if not all((configuration.OPENAI_BASE_URL, key, configuration.OPENAI_MODEL)):
        raise PrerequisiteMissing("LLM_NOT_CONFIGURED", "请配置模型服务，或选择使用 ChatGPT 套餐并登录")
    return OpenAICompatibleInsightGenerator(configuration.OPENAI_BASE_URL, key, configuration.OPENAI_MODEL)


def make_review_generator(configuration, data_dir):
    generator = make_generator(configuration, data_dir)
    generator.require_propagation = True
    generator.require_grounding = True
    return generator


from .insights import OpenAICompatibleInsightGenerator, SYSTEM_PROMPT, validate_model_insight, output_correction


class ChatGPTPlanInsightGenerator(OpenAICompatibleInsightGenerator):
    """Reuse chunking/evidence harness while delegating OAuth and Responses to DevKit."""
    supports_visual = False

    def __init__(self, data_dir, model):
        self.bridge = ChatGPTPlanBridge(data_dir)
        self.model = model
        self.cache_identity = "chatgpt-plan-responses-v1|" + model
        self.last_run = {}

    async def _send(self, instructions, content):
        self.last_run["provider"] = "chatgpt_plan"
        try:
            return await asyncio.to_thread(self.bridge.call, "generate", {
                "model": self.model, "content": content, "instructions": instructions}, 95)
        except asyncio.CancelledError:
            self.bridge.cancel()
            raise

    async def _request(self, client, content, allowed_ids):
        self.last_run.update(max_output_tokens=None, max_output_characters=32_768)
        instructions = self.instructions(content)
        for attempt in range(2):
            self._begin_request()
            if attempt:
                emit("status", "正在重试本段分析，前一版草稿作废")
            result = await self._send(instructions, content)
            self._usage(result.get("usage"), "input_tokens", "output_tokens")
            try:
                return self.validate_response(result["text"], allowed_ids)
            except (ValueError, KeyError, TypeError) as exc:
                if attempt:
                    raise
                self.last_run["validation_retries"] += 1
                instructions = self.instructions(content) + "\n" + output_correction(exc)
