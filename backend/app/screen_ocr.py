"""Offline Chinese OCR via Windows Runtime or a local Tesseract installation."""
from __future__ import annotations

import base64
import hashlib
from itertools import groupby
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Timer

from .media import media_executable, subprocess_options


_READER = r"""$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$async=([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
 $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1)
function Read-OcrOperation($request,$resultType) {
 $t=$async.MakeGenericMethod($resultType).Invoke($null,@($request))
 if (!$t.Wait(10000)){throw 'timeout'}
 $t.Result
}
$lang=[Windows.Globalization.Language]::new('zh-Hans-CN')
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if (!$engine){exit 3}
while ($name=[Console]::ReadLine()) {
 $entry=Get-Item -LiteralPath $name
 $file=Read-OcrOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($entry.FullName)) ([Windows.Storage.StorageFile])
 $stream=Read-OcrOperation ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
 try {
  $decoder=Read-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bmp=Read-OcrOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  try {
   $result=Read-OcrOperation ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
   foreach($line in $result.Lines) {
    $words=@(foreach($word in $line.Words){$word.BoundingRect})
    if (!$words.Length){continue}
    $a=$words[0]
    $b=$words[-1]
    if($a.Height -lt 10 -or $line.Text.Length -gt 150){continue}
    [Console]::WriteLine(("{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}" -f $entry.BaseName,$bmp.PixelWidth,$bmp.PixelHeight,[int]$a.X,[int]($b.X+$b.Width),[int]$a.Y,[int]$a.Height,$line.Text))
   }
  } finally { $bmp.Dispose() }
 } finally { $stream.Dispose() }
}"""


def _output(args, directory, frames, *, env=None):
    """Read results as the OCR process produces them, with a hard batch timeout."""
    # At most 180 generated names (0001.png through 0180.png), no source paths.
    names = "".join(f"{frame:04d}.png\n" for frame in frames)
    with subprocess.Popen(args, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env, **subprocess_options()) as proc:
        timeout = Timer(110, proc.kill)
        timeout.daemon = True
        timeout.start()
        try:
            with proc.stdin:
                proc.stdin.write(names.encode("ascii"))
            for line in proc.stdout:
                yield line.decode("utf-8", "replace").rstrip("\r\n")
            if proc.wait():
                raise OSError("本机中文画面识别不可用")
        finally:
            timeout.cancel()
            if proc.poll() is None:
                proc.kill()


def _windows_lines(directory, frames):
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = base64.b64encode(_READER.encode("utf-16le")).decode("ascii")
    args = [str(executable), "-NoLogo", "-NonInteractive", "-NoProfile", "-EncodedCommand", command]
    for raw in _output(args, directory, frames):
        fields = raw.split("|", 7)
        if len(fields)==8 and all(f.isdecimal() for f in fields[:7]):
            yield (*map(int, fields[:7]), fields[-1])


def _tesseract_lines(directory, frames):
    # One process for the batch. Restrict OpenMP only in this child process.
    args = ["tesseract", "-", "-", "-l", "chi_sim", "--psm", "6", "-c", "stream_filelist=true", "tsv"]
    lines = _output(args, directory, frames, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    page = 0
    width = height = 0
    box = None
    words = []
    for row in lines:
        fields = row.split("\t", 11)
        if len(fields) < 11 or not fields[0].isdecimal():
            continue
        # TSV levels 1/4/5 are the page, line bounds and the constituent words.
        if fields[0] == "5":
            if box and len(fields) == 12 and fields[11].strip():
                words.append(fields[11].strip())
            continue
        if box and words:
            yield (*box, " ".join(words))
        words = []
        box = None
        if not all(v.isdecimal() for v in fields[6:10]):
            continue
        x, y, w, h = map(int, fields[6:10])
        if fields[0] == "1":
            page += 1
            if fields[1] != str(page) or page > len(frames):
                raise OSError("本机 OCR 画面时间索引不连续")
            width, height = w, h
        elif fields[0] == "4" and 0 < page <= len(frames) and width and height:
            box = (frames[page-1], width, height, x, x+w, y, h)
    if page != len(frames):
        raise OSError("本机 OCR 缺少画面时间索引")
    if box and words:
        yield (*box, " ".join(words))


def read_lines(directory, *, debug=False):
    # Consecutive identical crops need only one recognition. Replay every
    # original sample position so timing and the repeated-frame rule survive.
    copies = {}
    previous = None
    aliases = []
    for path in sorted(Path(directory).glob("[0-9][0-9][0-9][0-9].png")):
        with path.open("rb") as fp:
            digest = hashlib.file_digest(fp, "sha256").digest()
        frame = int(path.stem)
        if digest != previous:
            copies[frame] = aliases = []
            previous = digest
        aliases.append(frame)
    if not copies:
        return
    if debug:
        print(f"OCR 样本 {sum(map(len, copies.values()))} 张，去重后 {len(copies)} 张")
    reader = _windows_lines if os.name == "nt" else _tesseract_lines
    for frame, rows in groupby(reader(directory, list(copies)), key=lambda row: row[0]):
        lines = list(rows)
        for index in copies[frame]:
            for row in lines:
                yield (index, *row[1:])


def sample_lines(path, start, seconds, *, debug=False, band=None, low_memory=False):
    if os.name != "nt" and not shutil.which("tesseract"):
        raise OSError("缺少 Tesseract")
    with TemporaryDirectory(prefix="analyst-subs-") as tmp:
        vf="fps=3,crop=iw:ih*0.51:0:ih*0.41,scale=900:-2,format=gray"
        if band is not None:
            # A second, narrow pass separates light captions from moving backgrounds.
            # Compare upright with de-skewed text without applying a global font assumption.
            y = min(.88, max(.0, .41 + .51 * band - .06))
            vf = (f"fps=3,crop=iw:ih*0.12:0:ih*{y:.5f},scale=720:-2,format=gray,split=2[a][b];"
                  "[a]lut=y='if(gt(val,182),0,255)',pad=iw:ih+32:0:16:white[up];"
                  "[b]shear=shx=-0.2:fillcolor=black,lut=y='if(gt(val,182),0,255)',"
                  "pad=iw:ih+32:0:16:white[lean];[up][lean]vstack=inputs=2")
        threads = "1" if low_memory else "2"
        args=[media_executable("ffmpeg"), "-v","error","-nostdin","-ss",str(start),"-t",str(seconds),
              "-threads",threads,"-i",str(path),"-an","-filter_threads",threads,"-vf",vf,
              "-frames:v","180","-threads",threads, str(Path(tmp)/"%04d.png")]
        subprocess.run(args,timeout=75,check=True,capture_output=True,**subprocess_options())
        yield from read_lines(tmp, debug=debug)
