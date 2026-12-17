# Installs the local Ukrainian voice for the phone chat: Piper (CPU, ~100 MB with the voice) into C:\AI\piper.
# Voice: uk_UA-ukrainian_tts-medium (speakers lada, mykyta, tetiana; CC0 data, MIT code).
# The gateway (qwen-gateway.py) finds it on its own; Piper runs only between Qwen answers, never at the same time.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$AI = 'C:\AI'
$dir = "$AI\piper"
$voice = 'uk_UA-ukrainian_tts-medium'
if (-not (Test-Path "$dir\piper.exe")) {
    $zip = "$env:TEMP\piper_windows_amd64.zip"
    Invoke-WebRequest 'https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip' -OutFile $zip
    Expand-Archive $zip -DestinationPath $AI -Force   # the zip holds a "piper" folder
    Remove-Item $zip
}
$base = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/uk/uk_UA/ukrainian_tts/medium'
foreach ($f in "$voice.onnx", "$voice.onnx.json") {
    if (-not (Test-Path "$dir\$f")) { Invoke-WebRequest "$base/$f" -OutFile "$dir\$f" }
}
Write-Output "Озвучка готова: $dir"
