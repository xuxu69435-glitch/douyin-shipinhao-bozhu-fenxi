"""Resource policy shared by desktop, headless worker and CLI."""
import os
from pathlib import Path


def _physical_memory():
    if os.name == "nt":
        import ctypes
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("other", ctypes.c_uint64 * 6)]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.total
    else:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def _limit(file):
    try:
        return file.read_text(encoding="ascii").strip()
    except OSError:
        return ""


def _small_container(root):
    # Containerised Linux may report the *host* CPU count and memory.
    for name in ("memory.max", "memory/memory.limit_in_bytes"):
        value = _limit(root / name)
        if value.isdecimal() and 0 < int(value) <= 3 * 1024**3:
            return True
    fields = _limit(root / "cpu.max").split()
    if not fields:
        fields = [_limit(root / f"cpu/cpu.cfs_{part}_us") for part in ("quota", "period")]
    return (len(fields) == 2 and all(v.isdecimal() for v in fields)
            and 0 < int(fields[0]) <= 2 * int(fields[1]))


def low_memory_enabled(mode="auto"):
    if mode != "auto":
        return mode == "low_memory"
    if (os.cpu_count() or 1) <= 2:
        return True
    if os.name != "nt" and _small_container(Path("/sys/fs/cgroup")):
        return True
    try:
        if hasattr(os, "sched_getaffinity") and len(os.sched_getaffinity(0)) <= 2:
            return True
        memory = _physical_memory()
        return bool(memory and memory <= 3 * 1024**3)
    except (OSError, ValueError, AttributeError):
        return False


def configured_transcriber(settings):
    """Resolve the speech service once per task, never borrowing login tokens."""
    from urllib.parse import urlsplit
    from .api_transcription import ApiTranscriber
    from .transcription import FasterWhisperTranscriber
    from .worker import PrerequisiteMissing

    low = low_memory_enabled(getattr(settings, "performance_mode", "auto"))
    mode = getattr(settings, "asr_mode", "local")
    if mode == "local" or (mode == "follow" and settings.model_provider in {"chatgpt", "codex"}):
        return FasterWhisperTranscriber(settings.whisper_model, low_memory=low)

    if mode == "custom":
        url, model, secret = settings.ASR_BASE_URL, settings.ASR_MODEL, settings.ASR_API_KEY
    elif settings.model_provider == "local":
        url, model, secret = settings.LOCAL_BASE_URL, settings.ASR_MODEL or settings.LOCAL_MODEL, None
    else:
        url, model = settings.OPENAI_BASE_URL, settings.ASR_MODEL or settings.OPENAI_MODEL
        secret = settings.OPENAI_API_KEY
    key = secret.get_secret_value() if secret else ""
    if not url or not model:
        raise PrerequisiteMissing("ASR_NOT_CONFIGURED", "请在语音识别设置中检查 API 基础地址和转写模型。")
    if not key and urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise PrerequisiteMissing("ASR_NOT_CONFIGURED", "请填写语音识别服务对应的 API 密钥。")
    return ApiTranscriber(url, model, key, low_memory=low)
