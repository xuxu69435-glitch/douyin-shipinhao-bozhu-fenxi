"""Build a time-aligned subtitle track without altering archived speech recognition."""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
import html
import os
import re
import subprocess
from typing import Iterable

from .live_progress import emit
from .media import media_executable, subprocess_options
from .screen_ocr import sample_lines

POLICY = "subtitle-first-v2" if os.name == "nt" else "subtitle-first-tesseract-v1"
TIMED = {"asr", "embedded", "ocr"}


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str
    source: str


def _clock(s):
    h,m,sec,ms=map(int,re.split("[:,.]",s))
    return ((h*60+m)*60+sec)*1000+ms


def parse_srt(text, duration):
    out=[]
    for block in re.split(r"\n\s*\n",text.replace("\r","").strip()):
        hit=re.search(r"(\d+:\d\d:\d\d[.,]\d{3})\s+-->\s+(\d+:\d\d:\d\d[.,]\d{3})[^\n]*\n(.+)",block,re.S)
        if not hit:
            continue
        a,b=_clock(hit[1]),min(duration,_clock(hit[2]))
        body=html.unescape(re.sub(r"<[^>]*>|\{\\[^}]*\}","",hit[3])).strip()
        if a<b and body:
            out.append(Cue(a,b,body,"embedded"))
    return out


def embedded(path,info,duration):
    streams=[s for s in info.get("streams",[]) if s.get("codec_type")=="subtitle"
             and s.get("codec_name") in {"mov_text","subrip","webvtt","ass","ssa","text","srt"}]
    def order(s):
        lang=s.get("tags",{}).get("language","").lower()
        flags=s.get("disposition",{})
        return (not lang.startswith(("zh","chi","cmn")),bool(flags.get("forced")),not flags.get("default"))
    for stream in sorted(streams,key=order)[:5]:
        try:
            output=subprocess.run([media_executable("ffmpeg"),"-v","error","-nostdin","-i",str(path),
                "-map","0:"+str(int(stream["index"])),"-f","srt","-fs","4000000","pipe:1"],
                capture_output=True,timeout=45,check=True,**subprocess_options())
            cues=parse_srt(output.stdout.decode("utf-8-sig"),duration)
            if cues:
                for cue in cues:
                    emit("embedded", cue.text, start_ms=cue.start_ms, end_ms=cue.end_ms)
                return cues
        except (OSError,UnicodeError,subprocess.SubprocessError):
            continue
    return []


def normalize(value):
    return "".join(c for c in value.casefold() if c.isalnum())


def similarity(a,b):
    return SequenceMatcher(None,normalize(a),normalize(b),autojunk=False).ratio()


def _candidates(lines):
    """Keep repeated centred text in a stable caption band. Ignore logo-like static lines."""
    samples=[]
    for frame,w,height,x,right,y,h,raw in lines:
        text=re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff，。？！、])","",raw.strip())
        if not (2<=len(normalize(text))<=48 and .39<=(x+right)/(2*w)<=.61 and
                (right-x)>=w*.09 and
                .12<y/height<.96 and 14<=h<=94 and re.search(r"[\u4e00-\u9fff]",text)):
            continue
        samples.append((frame,round((y+h/2)/height*35),text))
    return samples


def _band(samples):
    votes=Counter(y for _,y,_ in samples)
    return max(votes,key=lambda y:(votes[y]+votes[y-1]+votes[y+1],y),default=None)


def _refine(path, start, seconds, lines):
    """Read an established text band again, comparing two rotations for slanted fonts."""
    base=_candidates(lines)
    band=_band(base)
    if band is None or len({i for i,y,_ in base if abs(y-band)<=1})<6:
        return lines
    # The second pass is only a supplement. Keep the first pass if unavailable.
    try:
        variants=[[],[]]
        for n,w,height,x,r,y,h,raw in sample_lines(path,start,seconds,band=band/35):
            section=int(y>=height//2)
            if abs((y % (height//2) + h/2) - height/4)>height*.14:
                continue
            variants[section].append((n,w,700,x,r,round(700*band/35-h/2),h,raw))
    except (OSError,subprocess.SubprocessError):
        return lines

    def strength(rows):
        # Prefer styles recovering the most consistent text in adjacent frames.
        values=[(i,t) for i,y,t in _candidates(rows) if abs(y-band)<=1]
        return sum(len(normalize(t)) for (i,t),(j,u) in zip(values,values[1:]) if j==i+1 and t==u)
    best=max([lines,*variants],key=strength)
    if best is lines:
        return lines
    # Include captions that disappear in thresholding. Never count two styles
    # of one frame as two independent observations.
    seen={i for i,y,t in _candidates(best)}
    return sorted(best+[row for row in lines if row[0] not in seen])


def visible_lines(lines, duration):
    samples=_candidates(lines)
    band=_band(samples)
    if band is None:
        return []

    groups=[]
    for frame,y,text in samples:
        if abs(band-y)>1:
            continue
        if groups and frame<=groups[-1][-1][0]+2 and similarity(groups[-1][-1][1],text)>=.74:
            groups[-1].append((frame,text))
        else:
            groups.append([(frame,text)])
    out=[]
    for rows in groups:
        counts=Counter(t for _,t in rows)
        best,repeat=counts.most_common(1)[0]
        if (repeat<2 and len(rows)<3) or len({n for n,_ in rows})<2:
            continue
        start=round((rows[0][0]-1)*1000/3)
        end=min(duration,round(rows[-1][0]*1000/3))
        if end<=start or end-start>12500 or (duration>4000 and end-start>.84*duration):
            continue
        out.append(Cue(start,end,best,"ocr"))
    return out


def gaps(cues,duration):
    cursor=0
    for cue in sorted(cues,key=lambda c:c.start_ms):
        if cursor<cue.start_ms:
            yield cursor,min(cue.start_ms,duration)
        cursor=max(cursor,cue.end_ms)
    if cursor<duration:
        yield cursor,duration


def _read_chunk(path, start, stop, low_memory, previewed):
    """Preview repeated lines while the native reader is still running.

    These candidates never enter the evidence store directly. The original
    full-track band, duration and overlap checks below decide the final cues.
    """
    rows = []
    previous = {}
    for row in sample_lines(path, start/1000, (stop-start)/1000, low_memory=low_memory):
        rows.append(row)
        for frame, band, text in _candidates([row]):
            last, y, first = previous.get(text, (-10, -10, frame))
            if frame - last > 2 or abs(y - band) > 1:
                first = frame
            previous[text] = (frame, band, first)
            begin = start + round((first - 1) * 1000 / 3)
            end = min(stop, start + round(frame * 1000 / 3))
            if frame > first and end > begin and (begin, text) not in previewed:
                emit("ocr", text, start_ms=begin, end_ms=end)
                previewed.add((begin, text))
    return rows


async def screen(path, priority, duration, checkpoint, progress, *, low_memory=False):
    """Supplement embedded text with OCR independently of speech decoding."""
    if not duration or duration>1800000:
        return priority
    samples=[]
    previewed = set()
    chunk_ms = 30_000 if low_memory else 60_000
    missing = list(gaps(priority, duration))
    try:
        for start in range(0,duration,chunk_ms):
            if checkpoint:
                await checkpoint()
            stop=min(start+chunk_ms,duration)
            if not any(min(b,stop)-max(a,start)>=400 for a,b in missing):
                continue
            if progress:
                progress("subtitle_screen")
            emit("status", f"正在识别第 {start//1000} 至 {(stop+999)//1000} 秒的画面字幕")
            chunk = await asyncio.to_thread(_read_chunk, path, start, stop, low_memory, previewed)
            if not low_memory:
                if checkpoint:
                    await checkpoint()
                chunk=await asyncio.to_thread(_refine,path,start/1000,(stop-start)/1000,chunk)
            samples.extend((idx+start*3//1000,*row) for idx,*row in chunk)
    except (OSError,subprocess.SubprocessError):
        engine = "Windows 中文 OCR 语言包" if os.name == "nt" else "Tesseract 和 chi_sim 语言包"
        emit("status", f"画面字幕识别不可用，请检查 {engine}。将使用已提取的字幕和可用语音。")
    cues = visible_lines(samples,duration)
    for cue in cues:
        if (cue.start_ms, cue.text) not in previewed:
            emit("ocr", cue.text, start_ms=cue.start_ms, end_ms=cue.end_ms)
    return priority + cues


async def originals(path, info, duration, checkpoint, progress, *, low_memory=False):
    priority = await asyncio.to_thread(embedded, path, info, duration)
    return await screen(path, priority, duration, checkpoint, progress, low_memory=low_memory)


def preferred(cues: Iterable[Cue],duration):
    """Remove overlap, keeping the embedded text ahead of OCR at the same instant."""
    out=[]
    for source in ("embedded","ocr"):
        for item in sorted((x for x in cues if x.source==source), key=lambda c:c.start_ms):
            if not item.text.strip() or item.end_ms<=item.start_ms:
                continue
            left=max(0,item.start_ms)
            right=min(duration,item.end_ms)
            if source=="embedded":
                if out and out[-1].end_ms>left:
                    if out[-1].start_ms==left:
                        prior=out.pop()
                        body=prior.text if prior.text==item.text else prior.text+"\n"+item.text
                        out.append(Cue(left,max(right,prior.end_ms),body,source))
                        continue
                    out[-1]=replace(out[-1],end_ms=left)
            else:
                overlaps=[c for c in out if c.end_ms>left and c.start_ms<right]
                if any(c.source=="embedded" and (similarity(c.text,item.text)>.6 or
                        min(c.end_ms,right)-max(c.start_ms,left)>(right-left)/2) for c in overlaps):
                    continue
                intervals=[(max(a,left),min(b,right)) for a,b in gaps(overlaps,duration)]
                left,right=max(intervals,key=lambda p:p[1]-p[0],default=(0,0))
                if right-left<240:
                    continue
            if right>left:
                out.append(replace(item,start_ms=left,end_ms=right))
    return sorted(out,key=lambda x:x.start_ms)


def combine(cues,speech,duration):
    fixed=preferred(cues,duration)
    # OCR boundaries are sampled, so attach short ASR lead-ins/tails to a matching caption.
    for i,c in enumerate(fixed):
        if c.source!="ocr":
            continue
        nearby=[s for s in speech if c.start_ms<s.end_ms and c.end_ms>s.start_ms and similarity(s.text,c.text)>=.60]
        if nearby:
            s=max(nearby,key=lambda s:similarity(s.text,c.text))
            a,b=c.start_ms,c.end_ms
            if 0<a-s.start_ms<=420:
                a=max(s.start_ms,fixed[i-1].end_ms if i else 0)
            if 0<s.end_ms-b<=420:
                b=min(s.end_ms,fixed[i+1].start_ms if i+1<len(fixed) else duration)
            fixed[i]=replace(c,start_ms=a,end_ms=b)
    rows=list(fixed)
    for lo,hi in gaps(fixed,duration):
        cursor=lo
        for s in speech:
            start,end=max(cursor,s.start_ms),min(hi,s.end_ms)
            if start>=end:
                continue
            if start<=s.start_ms and s.end_ms<=end:
                body=s.text
            elif getattr(s,"words",()):
                words=[w for w in s.words if start*2<=w[0]+w[1]<end*2]
                if not words:
                    continue
                # Word alignment near frame boundaries can put a syllable on
                # both sides of one cut. Only trim whole, time-matched words.
                previous=next((c for c in fixed if c.end_ms==lo),None)
                following=next((c for c in fixed if c.start_ms==hi),None)
                if previous and len(words)>1 and words[0][0]<lo+160 and previous.text.endswith(words[0][2].strip()):
                    words=words[1:]
                if following and len(words)>1 and words[-1][1]>hi-160 and following.text.startswith(words[-1][2].strip()):
                    words=words[:-1]
                body="".join(w[2] for w in words)
                start=max(start,words[0][0])
                end=min(end,words[-1][1])
            else:
                # No word timings: never fabricate word boundaries or repeat a sentence in both gaps.
                if not start*2<=s.start_ms+s.end_ms<end*2 or (end-start)*2<s.end_ms-s.start_ms:
                    continue
                body=s.text
            if end<=start or not normalize(body):
                continue
            if end-start<360 and any(abs(c.end_ms-start)<140 or abs(c.start_ms-end)<140
                    for c in fixed if normalize(body) in normalize(c.text)):
                continue
            rows.append(Cue(start,end,body.strip(),"asr"))
            cursor=end
    return sorted(rows,key=lambda c:c.start_ms)
