"""Local audio events only. No waveform uploads, playback, or track identification."""
import hashlib
import sys
import wave
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

POLICY = "yamnet-v1-screen-1"
SHA = "844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd"
HOP = 480


@lru_cache(maxsize=1)
def classifier():
    import onnxruntime as ort
    base = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2] / ".media"
    path = base / "yamnet" / "yamnet.onnx"
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("本机声音分类模型缺失或校验失败，请检查安装包。")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def detect(path):
    import numpy as np
    model = classifier()
    scores = []
    with wave.open(str(path), "rb") as f:
        if (f.getframerate(), f.getsampwidth(), f.getnchannels()) != (16000, 2, 1):
            raise ValueError("音轨须为 16 kHz 单声道 PCM16")
        length = f.getnframes()
        # 64 decisions per block, with 0.495 s lookahead for the last STFT.
        for offset in range(0, length, 64*7680):
            f.setpos(offset)
            audio = np.frombuffer(f.readframes(64*7680+7920), dtype="<i2").astype("float32") / 32768
            n = min(64, (len(audio)+7679)//7680)
            if not n:
                break
            padded = np.pad(audio, (0, max(0, n*7680+7920-len(audio))))
            values = model.run(["output_0"], {"waveform": padded})[0][:n]
            for row in values:
                scores.append((float(max(row[0],row[1],row[2],row[3],row[5])),
                               float(max(row[132],row[262],row[261])),
                               float(max(row[24],row[29],row[30],row[31],row[249])),
                               float(row[133])))
    return scores, round(length/16)


def classify(scores, duration, segments):
    """Integrate non-overlapping hop cells. Keep plausible speech over music."""
    spans, windows = [], []
    totals = dict(music_ms=0, speech_ms=0, mixed_ms=0, singing_ms=0, instrument_ms=0)
    for i, (s,m,v,instrument) in enumerate(scores):
        start, end = i*HOP, min(duration, (i+1)*HOP)
        if end <= start:
            break
        voice, singing = s >= .20, v >= .28
        music = m >= .35 or singing or instrument >= .38
        for key, present in zip(totals, (music, voice, music and voice, singing, instrument >= .38)):
            if present:
                totals[key] += end-start
        role = ("混合" if voice else "歌声" if singing else "音乐") if music else ("讲话" if voice else "其他")
        windows.append((start, end, music and not voice))
        if spans and spans[-1]["kind"] == role:
            spans[-1]["end_ms"] = end
        else:
            spans.append(dict(start_ms=start,end_ms=end,kind=role))

    def reject(a, b):
        if b <= a:
            return False
        cells = windows[max(0,a//HOP):max(0,b//HOP+1)]
        covered = sum(max(0,min(b,y)-max(a,x)) for x,y,blocked in cells if blocked)
        return covered >= .60 * (b-a)

    clean, exclusions = [], []
    for part in segments:
        words = getattr(part, "words", ())
        if not words:
            if reject(part.start_ms,part.end_ms):
                exclusions.append([part.start_ms,part.end_ms])
            else:
                clean.append(replace(part,segment_id=len(clean)))
            continue
        keep = []
        def flush():
            text = "".join(w[2] for w in keep).strip()
            if text and keep[-1][1] > keep[0][0]:
                clean.append(replace(part,segment_id=len(clean),start_ms=keep[0][0],end_ms=keep[-1][1],
                                     text=text,words=tuple(keep)))
            keep.clear()
        if not any(reject(a,b) for a,b,_ in words):
            clean.append(replace(part,segment_id=len(clean)))
            continue
        for a,b,w in words:
            if reject(a,b):
                flush()
                if exclusions and a <= exclusions[-1][1] + 60:
                    exclusions[-1][1] = max(b, exclusions[-1][1])
                else:
                    exclusions.append([a,b])
            else:
                keep.append((a,b,w))
        flush()
    return clean, dict(policy=POLICY, duration_ms=duration, **totals, spans=spans,
                       excluded=exclusions, raw_segments=len(segments), speech_segments=len(clean))


def analyze_track(path, segments):
    return classify(*detect(path), segments)
