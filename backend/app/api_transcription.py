"""Bounded speech recognition against a configured transcription API."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import logging
from pathlib import Path
from threading import get_ident
from time import monotonic
import wave

import httpx

from .live_progress import emit
from .transcription import AsrResult, AsrSegment, PCM_RATE


CHUNK_FRAMES = 300 * PCM_RATE
MAX_FRAMES = (30 * 60 + 5) * PCM_RATE  # Allow for a short audio tail on a 30 min video.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_SEGMENTS = 4096
MAX_WORDS = 16384
TIMESTAMP_HINT = (
    "语音接口须返回 verbose_json 的 segments 及起止时间戳。"
    "请在语音识别的高级设置中指定转写模型，或选择独立转写 API。"
)


class ApiTranscriptionError(RuntimeError):
    """Only user-safe messages cross the worker or settings boundary."""


@contextmanager
def _private_request():
    # HTTPX logs full request URLs at INFO. Suppress library wire logs only on
    # this synchronous request's thread, preserving unrelated clients' logging.
    thread_id = get_ident()

    def other_thread(record):
        return record.thread != thread_id

    loggers = [logging.getLogger(name) for name in ("httpx", "httpcore.connection", "httpcore.http11")]
    for logger in loggers:
        logger.addFilter(other_thread)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(other_thread)


def _wav(source, frames):
    """Build one standalone WAV without copying the original name or metadata."""
    data = BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((1, 2, PCM_RATE, frames, "NONE", "not compressed"))
        while frames:
            count = min(frames, PCM_RATE * 10)
            pcm = source.readframes(count) if source is not None else bytes(count * 2)
            if len(pcm) != count * 2:
                raise ApiTranscriptionError("语音识别音轨不完整，请重新提取音轨。")
            out.writeframesraw(pcm)
            frames -= count
    data.seek(0)
    return data


def _span(row, duration_ms):
    if not isinstance(row, dict):
        raise ApiTranscriptionError(TIMESTAMP_HINT)
    a, b = row.get("start"), row.get("end")
    # Comparisons also reject NaN and infinities. Booleans are not timestamps.
    if (type(a) not in (int, float) or type(b) not in (int, float)
            or not 0 <= a < b <= (duration_ms + 100) / 1000):
        raise ApiTranscriptionError(TIMESTAMP_HINT)
    # Some decoders round up to a frame boundary. Never let this overlap the
    # following request, nor accept grossly out-of-range clocks.
    start, end = round(a * 1000), min(duration_ms, round(b * 1000))
    if end <= start:
        raise ApiTranscriptionError(TIMESTAMP_HINT)
    return start, end


def _word_list(row):
    words = row.get("words")
    if words is None:
        return []
    if not isinstance(words, list):
        raise ApiTranscriptionError(TIMESTAMP_HINT)
    return words


def _parse(payload, duration_ms, offset_ms, first_id):
    """Require segment evidence. A plain text transcript has no usable time anchors."""
    rows = payload.get("segments")
    words = _word_list(payload)
    if not isinstance(rows, list) or (not rows and (words or str(payload.get("text") or "").strip())):
        raise ApiTranscriptionError(TIMESTAMP_HINT)
    if len(rows) > MAX_SEGMENTS or len(words) > MAX_WORDS:
        raise ApiTranscriptionError("语音接口返回的分段或词数超过上限。")

    segments = []
    nested = []
    word_count = len(words)
    for row in rows:
        start, end = _span(row, duration_ms)
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiTranscriptionError(TIMESTAMP_HINT)
        if segments and start < segments[-1].end_ms - offset_ms:
            raise ApiTranscriptionError("语音分段时间倒退或重叠，无法生成可靠的字幕证据。")
        segments.append(AsrSegment(first_id + len(segments), start + offset_ms, end + offset_ms, text.strip()))
        local_words = _word_list(row)
        word_count += len(local_words)
        if word_count > MAX_WORDS:
            raise ApiTranscriptionError("语音接口返回的词数超过上限。")
        nested.append(local_words)

    # Compatible servers may return top-level or nested word timings. A word
    # straddling adjacent segments belongs to the one containing its midpoint.
    aligned = [[] for _ in segments]
    index = 0
    previous = -1
    for row in words:
        start, end = _span(row, duration_ms)
        if start < previous:
            raise ApiTranscriptionError(TIMESTAMP_HINT)
        previous = start
        mid = offset_ms + (start + end) // 2
        while index < len(segments) and mid >= segments[index].end_ms:
            index += 1
        if index >= len(segments) or mid < segments[index].start_ms:
            raise ApiTranscriptionError("语音接口的词时间与分段不匹配。")
        aligned[index].append(row)

    for i, segment in enumerate(segments):
        stamps = []
        for word in nested[i] or aligned[i]:
            start, end = _span(word, duration_ms)
            text = word.get("word")
            mid = offset_ms + (start + end) // 2
            if (not isinstance(text, str) or not text.strip()
                    or not segment.start_ms <= mid < segment.end_ms
                    or (stamps and offset_ms + start < stamps[-1][0])):
                raise ApiTranscriptionError("语音接口的词时间与分段不匹配。")
            stamps.append((offset_ms + start, offset_ms + end, text))
        segments[i] = AsrSegment(segment.segment_id, segment.start_ms, segment.end_ms,
                                 segment.text, tuple(stamps))
    return segments


class ApiTranscriber:
    def __init__(self, base_url: str, model: str, api_key: str = "", *, low_memory=False):
        self.low_memory = low_memory
        self._base = base_url.strip().rstrip("/")
        self._model = model.strip()
        self._key = api_key.strip()
        if self._key and (not self._key.isascii() or not self._key.isprintable()):
            raise ApiTranscriptionError("语音接口密钥格式无效。")
        if not self._model.isprintable() or self._contains_config(self._model):
            raise ApiTranscriptionError("语音模型 ID 格式无效，请检查高级设置。")
        identity = sha256(self._base.encode()).hexdigest()[:24]
        self.model_version = f"api-asr-v1/{identity}/{self._model}"

    def _contains_config(self, value):
        return (self._base in value or (self._key and self._key == value)
                or (len(self._key) >= 8 and self._key in value))

    def _check_fields(self, row):
        for name in ("text", "word", "language"):
            value = row.get(name)
            if isinstance(value, str):
                if self._contains_config(value):
                    raise ApiTranscriptionError("语音接口返回了疑似配置内容，已停止处理。")
                value.encode("utf-8")  # Reject lone surrogates before preview or storage.
        return row

    def _request(self, audio, *, probe=False):
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        fields = {"model": self._model, "response_format": "verbose_json",
                  "timestamp_granularities[]": ["segment", "word"]}
        timeout = httpx.Timeout(12, connect=4, write=3) if probe else httpx.Timeout(180, connect=12, write=45)
        deadline = monotonic() + (18 if probe else 240)
        try:
            # No retries, ambient proxy settings, forwarded cookies or redirects.
            with _private_request(), httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                with client.stream("POST", self._base + "/audio/transcriptions", headers=headers,
                                   data=fields, files={"file": ("audio.wav", audio, "audio/wav")}) as response:
                    code = response.status_code
                    if code in (400, 422):
                        raise ApiTranscriptionError(f"语音请求被拒绝（HTTP {code}）。{TIMESTAMP_HINT}")
                    if not 200 <= code < 300:
                        hint = ("请检查语音接口密钥和权限。" if code in (401, 403) else
                                "请确认服务支持 /audio/transcriptions 和所选转写模型，或选择独立转写 API。" if code == 404 else
                                "请稍后再试。" if code == 429 else "请检查语音服务和基础地址。")
                        raise ApiTranscriptionError(f"语音接口请求失败（HTTP {code}）。{hint}")
                    body = bytearray()
                    for block in response.iter_bytes():
                        if monotonic() > deadline:
                            raise TimeoutError()
                        if len(body) + len(block) > MAX_RESPONSE_BYTES:
                            raise ApiTranscriptionError("语音接口响应超过每片 2 MiB 上限。")
                        body.extend(block)
            payload = json.loads(body, object_hook=self._check_fields)
            if not isinstance(payload, dict) or payload.get("error"):
                raise ApiTranscriptionError(TIMESTAMP_HINT)
            return payload
        except (httpx.TimeoutException, TimeoutError):
            raise ApiTranscriptionError("语音识别请求超时，请检查服务和网络。") from None
        except (httpx.HTTPError, httpx.InvalidURL, OSError):
            raise ApiTranscriptionError("无法连接语音接口，请检查服务地址和网络。") from None
        except (ValueError, RecursionError):
            raise ApiTranscriptionError("语音接口返回了无效的 JSON。") from None

    def test_connection(self) -> str:
        payload = self._request(_wav(None, PCM_RATE), probe=True)
        _parse(payload, 1000, 0, 0)
        return "语音接口连接成功。仅发送了 1 秒合成静音，未验证真实语音识别效果或时间戳能力。"

    def transcribe(self, audio_path: Path, *, checkpoint=None) -> AsrResult:
        segments = []
        language = None
        try:
            with wave.open(str(audio_path), "rb") as audio:
                if (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) != (PCM_RATE, 2, 1):
                    raise ApiTranscriptionError("语音接口需要 16 kHz 单声道 PCM16 音轨。")
                total = audio.getnframes()
                if not 0 < total <= MAX_FRAMES:
                    raise ApiTranscriptionError("语音接口支持非空且最长约 30 分钟的音轨，请检查或拆分视频。")
                count = (total + CHUNK_FRAMES - 1) // CHUNK_FRAMES
                for i in range(count):
                    if checkpoint:
                        checkpoint()
                    emit("status", f"正在请求语音识别，第 {i+1}/{count} 片")
                    # Adjacent PCM blocks never overlap or charge twice for context.
                    offset = audio.tell()
                    frames = min(CHUNK_FRAMES, total - offset)
                    payload = self._request(_wav(audio, frames))
                    batch = _parse(payload, round(frames * 1000 / PCM_RATE),
                                   round(offset * 1000 / PCM_RATE), len(segments))
                    if not language and isinstance(payload.get("language"), str):
                        language = payload["language"][:64]
                    for segment in batch:
                        emit("asr", segment.text, start_ms=segment.start_ms, end_ms=segment.end_ms)
                    segments.extend(batch)
        except (OSError, wave.Error, EOFError):
            raise ApiTranscriptionError("无法读取用于语音识别的音轨。") from None
        return AsrResult(self.model_version, tuple(segments), language)
