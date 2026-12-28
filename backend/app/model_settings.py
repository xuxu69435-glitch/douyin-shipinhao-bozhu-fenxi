"""Authenticated model discovery and device-login routes."""

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .api_catalog import CatalogError, read_api_models
from .codex import CodexClient, CodexError, VERIFICATION_URI
from .runtime_settings import RuntimeSettings, load_runtime_settings


class DeviceAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authorization_id: str = Field(min_length=1, max_length=128)


def register_model_routes(api, data_dir, any_running):
    codex = CodexClient(data_dir)

    def idle():
        if any_running():
            raise HTTPException(409, "请先暂停或完成正在执行的任务，再修改模型账户")

    def call(action, *args):
        try:
            return action(*args)
        except CodexError as exc:
            raise HTTPException(502, str(exc)) from None

    @api.get("/codex/status")
    def status():
        return call(codex.status)

    @api.post("/codex/sign-in")
    def start():
        idle()
        return call(codex.start)

    @api.post("/codex/poll")
    def poll(body: DeviceAttempt):
        idle()
        return call(codex.poll, body.authorization_id)

    @api.post("/codex/cancel")
    def cancel(body: DeviceAttempt):
        codex.cancel(body.authorization_id)
        return call(codex.status)

    @api.post("/codex/disconnect")
    def disconnect():
        idle()
        return call(codex.disconnect)

    @api.post("/codex/open")
    def open_authorization():
        import webbrowser
        return {"opened": webbrowser.open(VERIFICATION_URI)}

    @api.get("/codex/models")
    def models():
        return call(codex.models)

    @api.get("/codex/catalog")
    def catalog():
        return call(codex.catalog)

    @api.post("/codex/catalog")
    def refresh_catalog():
        return call(codex.catalog, True)

    @api.post("/settings/asr-test")
    def asr_test():
        """Probe only the saved speech endpoint, never a file chosen by the caller."""
        from .api_transcription import ApiTranscriber, ApiTranscriptionError
        from .resources import configured_transcriber
        from .worker import PrerequisiteMissing
        idle()
        try:
            transcriber = configured_transcriber(load_runtime_settings(data_dir, asr_only=True))
            if not isinstance(transcriber, ApiTranscriber):
                raise HTTPException(400, "当前使用本地 Whisper，无需测试转写 API。")
            return {"ok": True, "message": transcriber.test_connection()}
        except (ApiTranscriptionError, PrerequisiteMissing) as exc:
            raise HTTPException(400, str(exc)) from None
        except (ValueError, OSError):
            raise HTTPException(400, "无法读取语音识别配置，请检查设置后重新保存。") from None

    @api.post("/settings/models")
    async def api_models(body: RuntimeSettings):
        if body.model_provider == "local":
            try:
                return await read_api_models(body.LOCAL_BASE_URL, None)
            except CatalogError as exc:
                raise HTTPException(502, str(exc)) from None
        if not body.OPENAI_BASE_URL:
            raise HTTPException(422, "请先填写 API 基础地址")
        key = body.OPENAI_API_KEY
        if key is None:
            try:
                stored = load_runtime_settings(data_dir, include_api_key=False)
                if stored.OPENAI_BASE_URL != body.OPENAI_BASE_URL:
                    raise HTTPException(409, "API 地址已更改，请填写该地址对应的密钥")
                stored = load_runtime_settings(data_dir, include_api_key=True)
                if stored.OPENAI_BASE_URL != body.OPENAI_BASE_URL:
                    raise HTTPException(409, "配置已更改，请重新打开设置")
                key = stored.OPENAI_API_KEY
            except (OSError, ValueError):
                raise HTTPException(409, "无法读取已保存的 API 密钥，请重新填写") from None
        if not key or not key.get_secret_value():
            raise HTTPException(422, "请先填写 API 密钥")
        try:
            return await read_api_models(body.OPENAI_BASE_URL, key.get_secret_value())
        except CatalogError as exc:
            raise HTTPException(502, str(exc)) from None

    return codex
