"""Timestamp-preserving, optional local ASR; no network in unit tests.

A production model can download weights the first time it runs. Callers must
report the model identity and whether segments represent a real ASR inference.
"""

from dataclasses import dataclass
from threading import Lock
from pathlib import Path
from typing import Protocol
from importlib.metadata import version, PackageNotFoundError
import wave

from .live_progress import emit

# Public model revision used in the Windows real-speech acceptance test.
SMALL_MODEL_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
PCM_RATE = 16_000
CHUNK_SECONDS = 60


@dataclass(frozen=True)
class AsrSegment:
    segment_id: int
    start_ms: int
    end_ms: int
    text: str
    words: tuple[tuple[int, int, str], ...] = ()


@dataclass(frozen=True)
class AsrResult:
    model_version: str
    segments: tuple[AsrSegment, ...]
    language: str | None = None


class Transcriber(Protocol):
    def transcribe(self, audio_path: Path) -> AsrResult: ...


def normalize_asr_segments(items, model_version: str, language: str | None = None) -> AsrResult:
    """Normalize Whisper seconds to nonempty, stable millisecond spans."""
    segments: list[AsrSegment] = []
    _append_segments(segments, items)
    return AsrResult(model_version=model_version, segments=tuple(segments), language=language)


def _append_segments(segments, items, offset_ms=0):
    """Consume the lazy decoder one segment at a time, retaining original media time."""
    for item in items:
        text = str(getattr(item, "text", "")).strip()
        if not text:
            continue
        start = round(float(item.start) * 1000)
        end = round(float(item.end) * 1000)
        if start < 0 or end <= start:
            raise ValueError(f"ASR returned invalid time span: {start}..{end}")
        if segments and start + offset_ms < segments[-1].start_ms:
            raise ValueError("ASR segments are not ordered")
        words = tuple((offset_ms + round(w.start * 1000), offset_ms + round(w.end * 1000), w.word)
                      for w in (getattr(item,"words",None) or ()) if w.end > w.start)
        segments.append(AsrSegment(len(segments), offset_ms + start, offset_ms + end, text, words))
        emit("asr", text, start_ms=offset_ms + start, end_ms=offset_ms + end)


class FasterWhisperTranscriber:
    """Real faster-whisper engine, loaded lazily to avoid startup/model downloads."""

    def __init__(self, model_name: str = "small", device: str = "cpu", compute_type: str = "int8",
                 *, low_memory: bool = False):
        if not model_name.strip():
            raise ValueError("model_name must not be blank")
        self.low_memory = low_memory
        if low_memory:
            model_name, device, compute_type = "tiny", "cpu", "int8"
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.revision = SMALL_MODEL_REVISION if model_name == "small" else None
        self._model = None
        self._lock = Lock()

    @property
    def model_version(self) -> str:
        try:
            engine_version = version("faster-whisper")
        except PackageNotFoundError:
            engine_version = "not-installed"
        model_identity = self.model_name + ("@" + self.revision if self.revision else "")
        policy = f"beam1:best1:chunk{CHUNK_SECONDS}" if self.low_memory else "beam5"
        return f"faster-whisper/{engine_version}:{model_identity}:{self.device}:{self.compute_type}:vad1:{policy}:words1"

    def transcribe(self, audio_path: Path) -> AsrResult:
        with self._lock:
            return self._transcribe(audio_path)

    def _transcribe(self, audio_path: Path) -> AsrResult:
        if not audio_path.is_file():
            raise FileNotFoundError(audio_path)
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError("faster-whisper未安装；请安装 backend[asr]") from exc
            limits = {"cpu_threads": 1, "num_workers": 1} if self.low_memory else {}
            emit("status", "正在加载轻量语音模型 tiny" if self.low_memory else "正在加载本地语音模型")
            self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type,
                                       revision=self.revision, use_auth_token=False, **limits)
        if self.low_memory:
            return self._transcribe_pcm(audio_path)
        items, info = self._model.transcribe(
            str(audio_path), vad_filter=True, beam_size=5, word_timestamps=True, condition_on_previous_text=False,
        )
        return normalize_asr_segments(items, self.model_version, getattr(info, "language", None))

    def _transcribe_pcm(self, path: Path) -> AsrResult:
        # The normal decoder allocates features for the entire input before
        # yielding its first segment. Bound that allocation on small hosts.
        import numpy as np

        segments: list[AsrSegment] = []
        language = None
        with wave.open(str(path), "rb") as audio:
            if (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) != (PCM_RATE, 2, 1):
                raise ValueError("轻量语音识别需要 16 kHz 单声道 PCM16 音轨")
            while audio.tell() < audio.getnframes():
                offset_ms = round(audio.tell() * 1000 / PCM_RATE)
                block = audio.readframes(PCM_RATE * CHUNK_SECONDS)
                if not block:
                    raise ValueError("语音识别音轨不完整")
                samples = np.frombuffer(block, dtype="<i2").astype("float32") / 32768
                items, info = self._model.transcribe(
                    samples, vad_filter=True, beam_size=1, best_of=1, word_timestamps=True,
                    condition_on_previous_text=False,
                )
                _append_segments(segments, items, offset_ms)
                if segments and not language:
                    language = getattr(info, "language", None)
        return AsrResult(self.model_version, tuple(segments), language)
