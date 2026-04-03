param(
    [string]$Version = "8.1",
    [string]$Url = "https://github.com/GyanD/codexffmpeg/releases/download/8.1/ffmpeg-8.1-full_build.zip"
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$targetBin = Join-Path $projectRoot "backend\tools\ffmpeg\bin"
$tmpDir = Join-Path $projectRoot ".tmp\ffmpeg"
$zipPath = Join-Path $tmpDir "ffmpeg-$Version.zip"
$extractDir = Join-Path $tmpDir "extract"

New-Item -ItemType Directory -Path $targetBin -Force | Out-Null
New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null

Write-Host "Downloading FFmpeg archive..."
Invoke-WebRequest -Uri $Url -OutFile $zipPath

if (Test-Path $extractDir) {
    Remove-Item $extractDir -Recurse -Force
}
New-Item -ItemType Directory -Path $extractDir -Force | Out-Null

Write-Host "Extracting archive..."
Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

$ffmpeg = Get-ChildItem -Path $extractDir -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
$ffprobe = Get-ChildItem -Path $extractDir -Recurse -Filter "ffprobe.exe" | Select-Object -First 1

if (-not $ffmpeg -or -not $ffprobe) {
    throw "Archive does not contain ffmpeg.exe and ffprobe.exe."
}

Copy-Item $ffmpeg.FullName (Join-Path $targetBin "ffmpeg.exe") -Force
Copy-Item $ffprobe.FullName (Join-Path $targetBin "ffprobe.exe") -Force

Write-Host "FFmpeg installed to: $targetBin"
Write-Host "Done."
