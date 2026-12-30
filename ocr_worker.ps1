$ErrorActionPreference = "Stop"

# Ensure UTF-8 (no BOM) over stdin/stdout so Korean text is never garbled by CP949
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

Add-Type -AssemblyName System.Runtime.WindowsRuntime

$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.FileAccessMode, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]

$script:AsTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT {
    param(
        [Parameter(Mandatory=$true)]$AsyncOp,
        [Parameter(Mandatory=$true)][Type]$ResultType
    )
    $asTask = $script:AsTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($AsyncOp))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

function Write-JsonLine {
    param([Parameter(Mandatory=$true)]$Object)
    $json = $Object | ConvertTo-Json -Compress -Depth 6
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
}

$langUsed = "default"
$engine = $null
try {
    $koLang = New-Object Windows.Globalization.Language("ko")
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($koLang)
    if ($null -ne $engine) {
        $langUsed = "ko"
    }
} catch {
    $engine = $null
}

if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -ne $engine) {
        $langUsed = $engine.RecognizerLanguage.LanguageTag
    }
}

if ($null -eq $engine) {
    Write-JsonLine @{ ready = $false; error = "No Windows OCR engine available" }
    exit 1
}

Write-JsonLine @{ ready = $true; lang = $langUsed }

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) {
        break
    }
    if ([string]::IsNullOrWhiteSpace($line)) {
        continue
    }

    $fs = $null
    $stream = $null
    $bitmap = $null
    try {
        $req = $line | ConvertFrom-Json
        if ($req.cmd -eq "quit") {
            break
        }
        $imgPath = [string]$req.path
        if (-not (Test-Path -LiteralPath $imgPath)) {
            Write-JsonLine @{ ok = $false; error = "File not found: $imgPath" }
            continue
        }

        $fs = [System.IO.File]::OpenRead($imgPath)
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)

        $decoderOp = [Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)
        $decoder = Await-WinRT -AsyncOp $decoderOp -ResultType ([Windows.Graphics.Imaging.BitmapDecoder])

        $bitmapOp = $decoder.GetSoftwareBitmapAsync()
        $bitmap = Await-WinRT -AsyncOp $bitmapOp -ResultType ([Windows.Graphics.Imaging.SoftwareBitmap])

        $ocrOp = $engine.RecognizeAsync($bitmap)
        $ocrResult = Await-WinRT -AsyncOp $ocrOp -ResultType ([Windows.Media.Ocr.OcrResult])

        $lines = @()
        foreach ($ocrLine in $ocrResult.Lines) {
            $minX = [double]::MaxValue
            $minY = [double]::MaxValue
            $maxX = 0.0
            $maxY = 0.0
            foreach ($word in $ocrLine.Words) {
                $r = $word.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
            }
            if ($minX -eq [double]::MaxValue) {
                continue
            }
            $lines += @{
                text = [string]$ocrLine.Text
                x = [int][Math]::Round($minX)
                y = [int][Math]::Round($minY)
                w = [int][Math]::Round([Math]::Max(1, $maxX - $minX))
                h = [int][Math]::Round([Math]::Max(1, $maxY - $minY))
            }
        }

        Write-JsonLine @{
            ok = $true
            width = [int]$bitmap.PixelWidth
            height = [int]$bitmap.PixelHeight
            lines = $lines
        }
    } catch {
        $errMsg = $_.Exception.Message
        if ($null -ne $_.Exception.InnerException) {
            $errMsg = "$errMsg | $($_.Exception.InnerException.Message)"
        }
        Write-JsonLine @{ ok = $false; error = $errMsg }
    } finally {
        if ($null -ne $bitmap -and ($bitmap -is [System.IDisposable])) {
            $bitmap.Dispose()
        }
        if ($null -ne $stream -and ($stream -is [System.IDisposable])) {
            $stream.Dispose()
        }
        if ($null -ne $fs -and ($fs -is [System.IDisposable])) {
            $fs.Dispose()
        }
    }
}
