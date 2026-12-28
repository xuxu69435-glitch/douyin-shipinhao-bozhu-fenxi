"""User-owned runtime settings, stored outside the application installation."""

import base64
import ctypes
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"


class ApiAddressChanged(ValueError):
    """The stored API key cannot be transferred to a different provider."""


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())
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

    @field_validator("OPENAI_BASE_URL")
    @classmethod
    def validate_base_url(cls, value: str):
        value = value.strip().rstrip("/")
        if not value:
            return value
        parsed = urlsplit(value)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or (parsed.scheme != "https" and not
                    (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}))):
            raise ValueError("API 地址须为 HTTPS 或本机 HTTP，不包含密钥、查询参数或片段")
        if parsed.path.endswith("/chat/completions"):
            raise ValueError("请填写基础地址（通常以 /v1 结尾），不要包含 /chat/completions")
        return value

    @field_validator("OPENAI_MODEL", "CHATGPT_MODEL", "CODEX_MODEL", "LOCAL_MODEL", "cookie_file", "whisper_model")
    @classmethod
    def strip_value(cls, value: str, info):
        value = value.strip()
        if not value and info.field_name == "whisper_model":
            raise ValueError("语音模型名称或目录不能为空")
        return value

    @field_validator("OPENAI_API_KEY")
    @classmethod
    def strip_key(cls, value):
        return SecretStr(value.get_secret_value().strip()) if value is not None else None

    def public_view(self, data_dir: Path):
        from .resources import low_memory_enabled
        return {**self.model_dump(exclude={"OPENAI_API_KEY"}),
                "auto_low_memory": low_memory_enabled("auto"),
                "api_key_configured": bool(self.OPENAI_API_KEY and self.OPENAI_API_KEY.get_secret_value()),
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


def load_runtime_settings(data_dir: Path, *, include_api_key: bool | None = None) -> RuntimeSettings:
    values = {
        "enable_live": os.getenv("ANALYST_ENABLE_LIVE") == "1",
        "cookie_file": os.getenv("ANALYST_DOUYIN_COOKIE_FILE", ""),
    }
    path = data_dir / "model-settings.json"
    encrypted = None
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf8"))
        saved.pop("api_key_present", None)
        encrypted = saved.pop("protected_api_key", None)
        values.update(saved)
    else:
        values.update(
            model_provider=os.getenv("ANALYST_MODEL_PROVIDER", "api"),
            performance_mode=os.getenv("ANALYST_PERFORMANCE_MODE", "auto"),
            whisper_model=os.getenv("WHISPER_MODEL", "small"),
        )
        if values["model_provider"] == "local":
            values.update(LOCAL_BASE_URL=os.getenv("LOCAL_BASE_URL", DEFAULT_LOCAL_BASE_URL),
                          LOCAL_MODEL=os.getenv("LOCAL_MODEL", ""), LOCAL_VISION=os.getenv("LOCAL_VISION", "0"))
        elif values["model_provider"] == "api":
            values.update(OPENAI_BASE_URL=os.getenv("OPENAI_BASE_URL", ""), OPENAI_MODEL=os.getenv("OPENAI_MODEL", ""))
            if include_api_key is not False:
                values["OPENAI_API_KEY"] = os.getenv("OPENAI_API_KEY", "")
    use_key = include_api_key if include_api_key is not None else values.get("model_provider", "api") == "api"
    if not use_key:
        values["OPENAI_API_KEY"] = None
    elif encrypted is not None:
        if os.name != "nt":
            raise ValueError("此配置中的密钥绑定于 Windows 用户，请重新配置")
        values["OPENAI_API_KEY"] = _crypt_key(base64.b64decode(encrypted), decrypt=True).decode("utf8")
    return RuntimeSettings.model_validate(values)


def save_runtime_settings(data_dir: Path, settings: RuntimeSettings, *, preserve_key=False):
    data_dir.mkdir(parents=True, exist_ok=True)
    values = settings.model_dump(exclude={"OPENAI_API_KEY"})
    key = settings.OPENAI_API_KEY.get_secret_value() if settings.OPENAI_API_KEY else ""
    path = data_dir / "model-settings.json"
    if preserve_key and path.exists():
        saved = json.loads(path.read_text(encoding="utf8"))
        present = saved.get("api_key_present", bool(saved.get("protected_api_key") or saved.get("OPENAI_API_KEY")))
        if present and settings.OPENAI_BASE_URL != saved.get("OPENAI_BASE_URL", "").strip().rstrip("/"):
            raise ApiAddressChanged
        for field in ("protected_api_key", "OPENAI_API_KEY"):
            if field in saved:
                values[field] = saved[field]
        values["api_key_present"] = present
    elif os.name == "nt":
        values["protected_api_key"] = base64.b64encode(_crypt_key(key.encode("utf8"))).decode("ascii")
    else:
        values["OPENAI_API_KEY"] = key
    if not preserve_key or not path.exists():
        values["api_key_present"] = bool(key)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf8") as stream:
        os.chmod(temporary, 0o600)
        json.dump(values, stream, ensure_ascii=False, indent=2)
    temporary.replace(path)
