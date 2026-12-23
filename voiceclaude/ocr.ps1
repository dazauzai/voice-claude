# ocr.ps1 PATH [-pages "3,4,7"] [-out FOLDER] [-only_pictures]
# The words Windows itself recognises in a picture, or in pages of a PDF: one line each, "page <tab> line <tab> x <tab> y <tab> width <tab> height <tab> word".
# -out: the pages as pictures too (page-3.png). Needs nothing installed; the language comes with Windows.
param([Parameter(Mandatory)][string]$path, [string]$pages = "", [string]$out = "", [switch]$only_pictures)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 }
$withResult = @($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$without = @($methods | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq "IAsyncAction" })[0]
function Get-Awaited($op, $type) { $t = $withResult.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(); $t.Result }

$languages = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
$tag = @("zh-Hans-CN", "zh-Hans", "zh-CN", "zh-Hant-TW", "zh-Hant-HK") | Where-Object { $languages -contains $_ } | Select-Object -First 1
$engine = if ($tag) { [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language $tag)) } else { [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
if (-not $engine -and -not $only_pictures) { "NO-LANGUAGE"; exit 3 }
"LANGUAGE`t" + $(if ($engine) { $engine.RecognizerLanguage.LanguageTag })
$largest = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension

function Write-Words($stream, [int]$page) {
  $dec = Get-Awaited ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $w = $dec.PixelWidth; $h = $dec.PixelHeight
  $scale = 1.0  # small print is read better when it is larger
  if ([Math]::Max($w, $h) -lt 2400) { $scale = [Math]::Min(3.0, 2400 / [Math]::Max($w, $h)) }
  if ([Math]::Max($w, $h) * $scale -gt $largest) { $scale = $largest / [Math]::Max($w, $h) }
  $t = New-Object Windows.Graphics.Imaging.BitmapTransform
  $t.ScaledWidth = [uint32][Math]::Max(1, [Math]::Floor($w * $scale)); $t.ScaledHeight = [uint32][Math]::Max(1, [Math]::Floor($h * $scale))
  $t.InterpolationMode = [Windows.Graphics.Imaging.BitmapInterpolationMode]::Fant
  $bmp = Get-Awaited ($dec.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied, $t,
    [Windows.Graphics.Imaging.ExifOrientationMode]::RespectExifOrientation, [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $r = Get-Awaited ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
  $n = 0
  foreach ($line in $r.Lines) {
    foreach ($word in $line.Words) { $b = $word.BoundingRect; "{0}`t{1}`t{2:0}`t{3:0}`t{4:0}`t{5:0}`t{6}" -f $page, $n, $b.X, $b.Y, $b.Width, $b.Height, $word.Text }
    $n++
  }
  "DONE`t$page"
}

$file = Get-Awaited ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
if ($pages) {
  $pdf = Get-Awaited ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
  foreach ($i in ($pages -split ",")) {
    $p = $pdf.GetPage([uint32]([int]$i - 1))
    $o = New-Object Windows.Data.Pdf.PdfPageRenderOptions
    $size = $p.Size; $long = [Math]::Max($size.Width, $size.Height)
    $o.DestinationWidth = [uint32]($size.Width * 2400 / $long); $o.DestinationHeight = [uint32]($size.Height * 2400 / $long)
    $s = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    $null = $without.Invoke($null, @($p.RenderToStreamAsync($s, $o))).Wait()
    if ($out) {
      $s.Seek(0); $from = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($s); $to = [IO.File]::Create((Join-Path $out "page-$i.png"))
      $from.CopyTo($to); $to.Close()
    }
    if (-not $only_pictures) { $s.Seek(0); Write-Words $s ([int]$i) }
    $p.Dispose()
  }
} else {
  $s = Get-Awaited ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  Write-Words $s 1
}
