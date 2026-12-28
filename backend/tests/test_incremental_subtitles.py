"""test_fixture: synthetic PCM, timed captions and offline OCR/decoder doubles."""
import sys
from types import SimpleNamespace
import wave

import pytest

from app import screen_ocr, subtitle_track, transcription
from app.live_progress import TaskProgress
from app.subtitle_track import Cue


def test_low_memory_streams_wave_chunks_and_keeps_absolute_word_times(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    events = []
    monkeypatch.setattr(transcription, "emit", lambda kind, text, **kw: events.append((kind, text, kw)))
    calls = []

    class Model:
        def __init__(self, name, **options):
            assert name == "tiny"
            assert options["compute_type"] == "int8" and options["device"] == "cpu"
            assert options["cpu_threads"] == options["num_workers"] == 1
            assert options["use_auth_token"] is False

        def transcribe(self, block, **options):
            assert options["beam_size"] == options["best_of"] == 1 and options["word_timestamps"]
            assert block.dtype.name == "float32" and block.ndim == 1
            calls.append(len(block))
            word = SimpleNamespace(start=0.12, end=0.76, word="语音")

            def segments():
                yield SimpleNamespace(start=0.1, end=0.9, text="语音", words=[word])
                # The emitter must run before requesting the next item.
                assert events[-1][:2] == ("asr", "语音")
                assert sum(kind == "asr" for kind, *_ in events) == len(calls)

            return segments(), SimpleNamespace(language="zh")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    path = tmp_path / "test_fixture.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * (62 * 16000))
    decoder = transcription.FasterWhisperTranscriber("small", low_memory=True)
    result = decoder.transcribe(path)
    assert result.model_version == decoder.model_version != transcription.FasterWhisperTranscriber("tiny").model_version
    assert calls == [60 * 16000, 2 * 16000]
    assert result.language == "zh"
    assert [(s.segment_id, s.start_ms, s.end_ms) for s in result.segments] == [(0, 100, 900), (1, 60100, 60900)]
    assert result.segments[1].words == ((60120, 60760, "语音"),)
    assert events[-1][2] == {"start_ms": 60100, "end_ms": 60900}


@pytest.mark.asyncio
async def test_embedded_cues_stream_before_complete_coverage_skips_ocr(monkeypatch):
    srt = "1\n00:00:00,000 --> 00:00:01,000\n开头\n\n2\n00:00:01,000 --> 00:00:02,000\n结尾"
    monkeypatch.setattr(subtitle_track.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=srt.encode()))
    monkeypatch.setattr(subtitle_track, "sample_lines", lambda *a, **k: pytest.fail("unneeded OCR"))
    info = dict(streams=[dict(index=2, codec_name="subrip", codec_type="subtitle")])
    updates = TaskProgress()
    with updates.run("test_fixture"):
        cues = await subtitle_track.originals("movie", info, 2000, None, None)
    events = (await updates.read("test_fixture", 0, 0))["events"]
    assert [(ev["text"], ev["start_ms"]) for ev in events if ev["kind"] == "embedded"] == [
        ("开头", 0), ("结尾", 1000)]
    assert cues == [Cue(0, 1000, "开头", "embedded"), Cue(1000, 2000, "结尾", "embedded")]


@pytest.mark.asyncio
async def test_ocr_streams_repeats_and_retains_track_checks(monkeypatch):
    emitted = []
    monkeypatch.setattr(subtitle_track, "emit", lambda kind, text, **kw: emitted.append((kind, text, kw)))

    def frames(path, start, seconds, *, low_memory):
        assert low_memory and seconds <= 30
        assert start == 30  # the first chunk is fully covered by the embedded track
        for frame in (1, 2):
            yield (frame, 900, 820, 348, 540, 573, 38, "画 面 字 幕")
        assert emitted[-1] == ("ocr", "画面字幕", {"start_ms": 30000, "end_ms": 30667})
        yield (3, 900, 820, 348, 540, 573, 38, "画 面 字 幕")
        yield (5, 900, 820, 348, 540, 573, 38, "孤立噪声")

    monkeypatch.setattr(subtitle_track, "sample_lines", frames)
    priority = [Cue(0, 30000, "优先", "embedded")]
    cues = await subtitle_track.screen("movie", priority, 35000, None, None, low_memory=True)
    assert cues == priority + [Cue(30000, 31000, "画面字幕", "ocr")]
    assert [text for kind, text, _ in emitted if kind == "ocr"] == ["画面字幕"]


@pytest.mark.asyncio
async def test_missing_ocr_keeps_embedded_cues_and_announces_fallback(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("test_fixture")

    monkeypatch.setattr(subtitle_track, "sample_lines", unavailable)
    priority = [Cue(1000, 2000, "保留", "embedded")]
    updates = TaskProgress()
    with updates.run("test_fixture"):
        assert await subtitle_track.screen("movie", priority, 4000, None, None) == priority
    events = (await updates.read("test_fixture", 0, 0))["events"]
    assert any("不可用" in ev["text"] and "语音" in ev["text"] for ev in events if ev["kind"] == "status")


def test_tesseract_tsv_preserves_line_bounds_and_frame_identity(monkeypatch, tmp_path):
    def output(args, directory, frames, *, env):
        assert args[0] == "tesseract" and "chi_sim" in args and "tsv" in args
        assert env["OMP_THREAD_LIMIT"] == "1"
        for i in (1, 2):
            yield f"1\t{i}\t0\t0\t0\t0\t0\t0\t900\t820\t-1\t"
            yield f"4\t{i}\t1\t1\t1\t0\t348\t573\t192\t38\t-1\t"
            yield f"5\t{i}\t1\t1\t1\t1\t348\t573\t96\t38\t96\t画面"
            yield f"5\t{i}\t1\t1\t1\t2\t444\t573\t96\t38\t97\t文字"

    monkeypatch.setattr(screen_ocr, "_output", output)
    rows = list(screen_ocr._tesseract_lines(tmp_path, [2, 3]))
    assert rows == [(i, 900, 820, 348, 540, 573, 38, "画面 文字") for i in [2, 3]]
    assert subtitle_track.visible_lines(rows, 4000) == [Cue(333, 1000, "画面文字", "ocr")]
    with pytest.raises(OSError):
        list(screen_ocr._tesseract_lines(tmp_path, [2, 3, 4]))


def test_identical_consecutive_crops_are_read_once_and_keep_sample_positions(monkeypatch, tmp_path):
    for i, token in enumerate([b"A", b"A", b"B", b"A"], 1):
        (tmp_path / f"{i:04d}.png").write_bytes(token)

    def reader(directory, frames):
        assert frames == [1, 3, 4]
        for frame in frames:
            yield (frame, 900, 820, 348, 540, 573, 38, f"画面文字{frame}")

    monkeypatch.setattr(screen_ocr, "_windows_lines", reader)
    monkeypatch.setattr(screen_ocr, "_tesseract_lines", reader)
    rows = list(screen_ocr.read_lines(tmp_path))
    assert [(row[0], row[-1]) for row in rows] == [
        (1, "画面文字1"), (2, "画面文字1"), (3, "画面文字3"), (4, "画面文字4")]
