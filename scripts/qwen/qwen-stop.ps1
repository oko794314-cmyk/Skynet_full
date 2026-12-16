# Stops what the Qwen scripts started from C:\AI: llama-server, the idle watcher, the gateway and the tunnel.
# -ModelOnly stops just the model (the idle watcher uses it; the phone gateway then starts it again on demand).
param([switch]$ModelOnly)
$AI = 'C:\AI'
$n = 0
Get-CimInstance Win32_Process | Where-Object {
    ($_.ExecutablePath -like "$AI\*" -and $_.Name -eq 'llama-server.exe') -or
    (-not $ModelOnly -and (($_.ExecutablePath -like "$AI\*" -and $_.Name -eq 'cloudflared.exe') -or
        ($_.CommandLine -like '*qwen-idle.py*') -or ($_.CommandLine -like '*qwen-gateway.py*')))
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $n++ }
if (-not $ModelOnly) { Remove-Item "$AI\tunnel-url.txt" -ErrorAction SilentlyContinue }
Write-Output "Qwen зупинено (процесів: $n). Пам'ять і відеокарта вільні."