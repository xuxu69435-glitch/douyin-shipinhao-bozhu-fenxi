"""Offline OCR through the Chinese OCR language pack, with no online fallback."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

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
$dir=[Console]::ReadLine()
foreach ($entry in (Get-ChildItem -LiteralPath $dir -Filter '*.png' -File | Sort-Object Name)) {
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


def read_lines(directory, *, debug=False):
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = base64.b64encode(_READER.encode("utf-16le")).decode("ascii")
    result = subprocess.run([str(executable), "-NoLogo", "-NonInteractive", "-NoProfile",
        "-EncodedCommand", command], input=(str(Path(directory).absolute())+"\n").encode("utf-8"),
        capture_output=True, timeout=110, **subprocess_options())
    if result.returncode:
        if debug:
            print(result.stderr.decode("utf8", "replace")[-1030:])
        raise OSError("本机中文画面识别不可用")
    for raw in result.stdout.decode("utf-8", "replace").splitlines():
        fields = raw.split("|", 7)
        if len(fields)==8 and all(f.isdecimal() for f in fields[:7]):
            yield (*map(int, fields[:7]), fields[-1])


def sample_lines(path, start, seconds, *, debug=False, band=None):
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
        args=[media_executable("ffmpeg"), "-v","error","-nostdin","-ss",str(start),"-t",str(seconds),
              "-i",str(path),"-an","-vf",vf,"-frames:v","180","-threads","2", str(Path(tmp)/"%04d.png")]
        subprocess.run(args,timeout=75,check=True,capture_output=True,**subprocess_options())
        yield from read_lines(tmp,debug=debug)
