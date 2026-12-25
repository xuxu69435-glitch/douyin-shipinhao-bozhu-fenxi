"""test_fixture: made-up cues, no model or website access."""
from app.subtitle_track import Cue, combine, parse_srt, visible_lines, preferred
from app.transcription import AsrSegment


def test_subtitles_preserve_only_missing_words_on_both_sides():
    transcription=AsrSegment(4,0,4000,"开头中间结尾",
        ((0,800,"开头"),(1000,2300,"中间"),(3010,4000,"结尾")))
    out=combine([Cue(900,3000,"原片文字","embedded")],[transcription],4000)
    assert [(r.text,r.source) for r in out]==[("开头","asr"),("原片文字","embedded"),("结尾","asr")]
    assert all(a.end_ms<=b.start_ms for a,b in zip(out,out[1:]))
    assert transcription.text=="开头中间结尾"


def test_priority_and_mixed_coverage():
    source=parse_srt("1\r\n00:00:00,000 --> 00:00:02,000\r\n<i>开头</i>\r\n\r\n"
                     "2\r\n00:00:04,000 --> 00:00:06,000\r\n结尾",5200)
    source.extend([Cue(10,1980,"错误识别","ocr"),Cue(3000,4000,"屏幕文字","ocr")])
    speech=[AsrSegment(0,0,1900,"语音一"),AsrSegment(1,2010,2890,"补充"),AsrSegment(2,3000,3900,"语音二")]
    out=combine(source,speech,5200)
    assert [(r.source,r.text) for r in out]==[("embedded","开头"),("asr","补充"),("ocr","屏幕文字"),("embedded","结尾")]
    assert out[-1].end_ms==5200
    assert combine(source,[],5200)==preferred(source,5200)
    assert combine([],[],5200)==[]
    assert [r.text for r in combine([],speech,5200)]==[r.text for r in speech]


def test_ocr_needs_repeated_centered_line_and_no_duplicate_fragment():
    frames=[(i,900,820,348,540,573,38,"膜 撕 不 撕 ？") for i in [2,3,4]]
    frames.extend([(3,900,820,0,131,610,22,"水印"),(5,900,820,350,540,573,36,"不稳定")])
    cues=visible_lines(frames,4200)
    out=combine(cues,[AsrSegment(0,0,1300,"门撕不撕")],4200)
    assert out==[Cue(0,1333,"膜撕不撕？","ocr")]


def test_caption_only_timeline_export_and_source_identity():
    from app.evidence import subtitles_text
    from app.models import TranscriptSegment
    rows=[TranscriptSegment(text="原片字幕",start_ms=0,end_ms=1234,model_version="embedded-v1"),
          TranscriptSegment(text="画面字幕",start_ms=1250,end_ms=2000,model_version="screen-ocr-v1")]
    assert [r.source_kind for r in rows]==["embedded","ocr"]
    assert "00:00:01,250" in subtitles_text(rows,"srt")
    assert "00:00:01.250" in subtitles_text(rows,"vtt")


def test_real_mp4_text_track_with_a_silent_gap(tmp_path):
    """test_fixture: mux actual Chinese text over a black, audio-free video."""
    import subprocess
    from app.media import probe_media, media_executable
    from app.subtitle_track import embedded
    sub = tmp_path / "source.srt"
    sub.write_text("1\n00:00:00,100 --> 00:00:01,100\n原片第一句\n\n"
                   "2\n00:00:02,200 --> 00:00:03,200\n原片最后一句\n", encoding="utf8")
    movie = tmp_path / "example.mp4"
    subprocess.run([media_executable("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=160x90:d=4", "-i", str(sub), "-c:v", "mpeg4", "-c:s", "mov_text",
                    "-metadata:s:s:0", "language=zho", str(movie)], check=True, timeout=20)
    original = embedded(movie, probe_media(movie), 4000)
    assert original == [Cue(100, 1100, "原片第一句", "embedded"), Cue(2200, 3200, "原片最后一句", "embedded")]
    assert combine(original, [AsrSegment(0, 1100, 2190, "只补这一句")], 4000) == [
        original[0], Cue(1100, 2190, "只补这一句", "asr"), original[1]]


def test_small_off_centre_noise_is_not_a_subtitle():
    rows=[(n,900,818,532,588,154,23,"和 0") for n in range(2,8)]
    assert visible_lines(rows,6000)==[]


def test_fill_does_not_duplicate_first_word_of_the_next_caption():
    raw=AsrSegment(0,0,2300,"置于上盖真就是",
        ((0,800,"置于"),(800,1190,"上盖"),(1190,1320,"真"),(1320,2300,"就是")))
    rows=combine([Cue(1320,2300,"真就是","embedded")],[raw],2300)
    assert [r.text for r in rows]==["置于上盖","真就是"]
