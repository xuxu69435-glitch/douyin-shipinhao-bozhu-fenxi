"""User-owned runtime settings, stored outside the application installation."""

import base64
import ctypes
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"
_KEY_FIELDS = {"OPENAI_API_KEY", "ASR_API_KEY"}


class ApiAddressChanged(ValueError):
    """The stored API key cannot be transferred to a different provider."""


class AsrAddressChanged(ApiAddressChanged):
    """The independent transcription credential is bound to its saved endpoint."""


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=(), hide_input_in_errors=True)
    OPENAI_BASE_URL: str = Field(default="", max_length=2048)
    OPENAI_MODEL: str = Field(default="", max_length=200)
    OPENAI_API_KEY: SecretStr | None = None
    model_provider: Literal["api", "chatgpt", "codex", "local"] = "api"
    LOCAL_BASE_URL: str = Field(default=DEFAULT_LOCAL_BASE_URL, max_length=2048)
    LOCAL_MODEL: str = Field(default="", max_length=200)
    LOCAL_VISION: bool = False
    CHATGPT_MODEL: str = Field(default="", max_length=200)
    CODEX_MODEL: str = Field(default="", max_length=200)
    CODEX_REASONING_EFFORT: Literal["provider_default", "minimal", "low", "medium", "high", "xhigh"] = "provider_default"
    enable_live: bool = False
    collector_provider: Literal["f2", "browser"] = "f2"
    browser_background: bool = True
    enable_wxchannels: bool = False
    wxchannels_provider: Literal["yuanbao", "service"] = "service"
    wxchannels_api_url: str = Field(default="http://127.0.0.1:2022", max_length=200)
    cookie_file: str = Field(default="", max_length=2048)
    whisper_model: str = Field(default="small", min_length=1, max_length=2048)
    performance_mode: Literal["auto", "standard", "low_memory"] = "auto"
    asr_mode: Literal["follow", "custom", "local"] = "follow"
    ASR_MODEL: str = Field(default="", max_length=200)
    ASR_BASE_URL: str = Field(default="", max_length=2048)
    ASR_API_KEY: SecretStr | None = None

    @field_validator("LOCAL_BASE_URL")
    @classmethod
    def validate_local_url(cls, value: str):
        value = value.strip().rstrip("/")
        # Restrict the whole authority, not a prefix. No userinfo, queries or fragments.
        if (not re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?(?:/[\w.~-]+)*",
                             value, flags=re.ASCII | re.IGNORECASE)
                or urlsplit(value).port == 0
                or value.endswith(("/models", "/chat/completions"))):
            raise ValueError("本地模型须填写本机服务的基础地址，如 http://127.0.0.1:11434/v1")
        return value

    @field_validator("wxchannels_api_url")
    @classmethod
    def validate_channels_url(cls, value: str):
        from .wxchannels_collector import validate_service_url
        return validate_service_url(value)

    @field_validator("OPENAI_BASE_URL", "ASR_BASE_URL")
    @classmethod
    def validate_base_url(cls, value: str, info):
        value = value.strip().rstrip("/")
        if not value:
            return value
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise ValueError("API 基础地址格式无效") from None
        if (not parsed.hostname or port == 0 or parsed.username is not None or parsed.password is not None
                or re.search(r"[\s\\?#\x00-\x1f\x7f]", value)
                or (parsed.scheme != "https" and not
                    (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}))):
            raise ValueError("API 地址须为 HTTPS 或本机 HTTP，不包含密钥、查询参数或片段")
        if info.field_name == "ASR_BASE_URL" and parsed.path.endswith(("/audio/transcriptions", "/models")):
            raise ValueError("请填写语音服务的基础地址，不含接口路径")
        if parsed.path.endswith("/chat/completions"):
            raise ValueError("请填写基础地址（通常以 /v1 结尾），不要包含 /chat/completions")
        return value

    @field_validator("OPENAI_MODEL", "CHATGPT_MODEL", "CODEX_MODEL", "LOCAL_MODEL", "ASR_MODEL",
                     "cookie_file", "whisper_model")
    @classmethod
    def strip_value(cls, value: str, info):
        value = value.strip()
        if not value and info.field_name == "whisper_model":
            raise ValueError("语音模型名称或目录不能为空")
        return value

    @field_validator("OPENAI_API_KEY", "ASR_API_KEY")
    @classmethod
    def strip_key(cls, value):
        return SecretStr(value.get_secret_value().strip()) if value is not None else None

    def public_view(self, data_dir: Path):
        from .resources import low_memory_enabled
        return {**self.model_dump(exclude=_KEY_FIELDS),
                "auto_low_memory": low_memory_enabled("auto"),
                "api_key_configured": bool(self.OPENAI_API_KEY and self.OPENAI_API_KEY.get_secret_value()),
                "asr_api_key_configured": bool(self.ASR_API_KEY and self.ASR_API_KEY.get_secret_value()),
                "data_dir": str(data_dir), "api_key_encrypted": os.name == "nt"}


def _crypt_key(value: bytes, decrypt=False) -> bytes:
    """Windows DPAPI binds the saved key to the current Windows account."""
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    destination = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination)):
        raise OSError("Windows 无法读取或保存本机 API 密钥")
    try:
        return ctypes.string_at(destination.data, destination.size)
    finally:
        kernel32.LocalFree(ctypes.cast(destination.data, ctypes.c_void_p))


class _Credential(NamedTuple):
    field: str
    address: str
    protected: str
    present: str
    changed: type[ApiAddressChanged]

    def configured(self, saved):
        if self.present in saved:
            return bool(saved[self.present])
        return bool(saved.get(self.protected) or saved.get(self.field))

    def restore(self, values, enabled):
        present = enabled and self.configured(values)
        values.pop(self.present, None)
        encrypted = values.pop(self.protected, None)
        if not present:
            values.pop(self.field, None)
        elif encrypted is not None:
            if os.name != "nt":
                raise ValueError("此配置中的密钥绑定于 Windows 用户，请重新配置")
            values[self.field] = _crypt_key(base64.b64decode(encrypted, validate=True), decrypt=True).decode("utf8")

    def store(self, values, saved, secret, preserve):
        if preserve:
            present = self.configured(saved)
            if present and values[self.address] != saved.get(self.address, "").strip().rstrip("/"):
                raise self.changed
            if present:
                for field in (self.protected, self.field):
                    if field in saved:
                        values[field] = saved[field]
            values[self.present] = present
            return
        key = secret.get_secret_value() if secret else ""
        values[self.present] = bool(key)
        if key:
            if os.name == "nt":
                values[self.protected] = base64.b64encode(_crypt_key(key.encode("utf8"))).decode("ascii")
            else:
                values[self.field] = key


_MODEL_KEY = _Credential("OPENAI_API_KEY", "OPENAI_BASE_URL", "protected_api_key", "api_key_present", ApiAddressChanged)
_ASR_KEY = _Credential("ASR_API_KEY", "ASR_BASE_URL", "protected_asr_api_key", "asr_api_key_present", AsrAddressChanged)


def load_runtime_settings(data_dir: Path, *, include_api_key: bool | None = None,
                          include_asr_key: bool = True, asr_only: bool = False) -> RuntimeSettings:
    """By default load the selected credentials. Explicit False skips both, True is for API discovery."""
    values = {
        "enable_live": os.getenv("ANALYST_ENABLE_LIVE") == "1",
        "cookie_file": os.getenv("ANALYST_DOUYIN_COOKIE_FILE", ""),
    }
    path = data_dir / "model-settings.json"
    from_file = path.exists()
    if from_file:
        values.update(json.loads(path.read_text(encoding="utf8")))
        # Never opt an existing installation into transmitting audio after an upgrade.
        values.setdefault("asr_mode", "local")
    else:
        values.update(
            model_provider=os.getenv("ANALYST_MODEL_PROVIDER", "api"),
            performance_mode=os.getenv("ANALYST_PERFORMANCE_MODE", "auto"),
            whisper_model=os.getenv("WHISPER_MODEL", "small"),
            asr_mode=os.getenv("ASR_MODE", "follow"),
            ASR_MODEL=os.getenv("ASR_MODEL", ""),
        )
        if values["asr_mode"] == "custom":
            values["ASR_BASE_URL"] = os.getenv("ASR_BASE_URL", "")
        if values["model_provider"] == "local":
            values.update(LOCAL_BASE_URL=os.getenv("LOCAL_BASE_URL", DEFAULT_LOCAL_BASE_URL),
                          LOCAL_MODEL=os.getenv("LOCAL_MODEL", ""), LOCAL_VISION=os.getenv("LOCAL_VISION", "0"))
        elif values["model_provider"] == "api":
            values.update(OPENAI_BASE_URL=os.getenv("OPENAI_BASE_URL", ""), OPENAI_MODEL=os.getenv("OPENAI_MODEL", ""))
    use_key = values.get("model_provider", "api") == "api" and (not asr_only or values["asr_mode"] == "follow")
    use_asr_key = values["asr_mode"] == "custom" and include_asr_key
    if include_api_key is not None:
        use_key, use_asr_key = include_api_key, False
    if from_file:
        _MODEL_KEY.restore(values, use_key)
        _ASR_KEY.restore(values, use_asr_key)
    else:
        if use_key and values["model_provider"] == "api":
            values["OPENAI_API_KEY"] = os.getenv("OPENAI_API_KEY")
        if use_asr_key:
            values["ASR_API_KEY"] = os.getenv("ASR_API_KEY")
    return RuntimeSettings.model_validate(values)


def public_runtime_settings(data_dir: Path):
    view = load_runtime_settings(data_dir, include_api_key=False).public_view(data_dir)
    path = data_dir / "model-settings.json"
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf8"))
        view["api_key_configured"] = _MODEL_KEY.configured(saved)
        view["asr_api_key_configured"] = _ASR_KEY.configured(saved)
    return view


def save_runtime_settings(data_dir: Path, settings: RuntimeSettings, *, preserve_key=False, preserve_asr_key=None):
    data_dir.mkdir(parents=True, exist_ok=True)
    values = settings.model_dump(exclude=_KEY_FIELDS)
    path = data_dir / "model-settings.json"
    saved = {}
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf8"))
        saved.setdefault("asr_mode", "local")
        # Old clients omit the speech settings. Preserve them and any other omitted fields.
        for field in values.keys() - settings.model_fields_set:
            if field in saved:
                values[field] = saved[field]
        values = RuntimeSettings.model_validate(values).model_dump(exclude=_KEY_FIELDS)
    if preserve_asr_key is None:
        preserve_asr_key = settings.ASR_API_KEY is None
    if settings.ASR_API_KEY and not values["ASR_BASE_URL"]:
        raise ValueError("请先填写语音服务地址")
    _MODEL_KEY.store(values, saved, settings.OPENAI_API_KEY, preserve_key)
    _ASR_KEY.store(values, saved, settings.ASR_API_KEY, preserve_asr_key)
    # Create a private file before writing any secret. Replace only after both address checks.
    temporary = NamedTemporaryFile(mode="w", dir=data_dir, prefix=".settings-", suffix=".tmp",
                                  encoding="utf8", delete=False)
    try:
        with temporary:
            if os.name != "nt":
                os.chmod(temporary.name, 0o600)
            json.dump(values, temporary, ensure_ascii=False, indent=2)
        Path(temporary.name).replace(path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
