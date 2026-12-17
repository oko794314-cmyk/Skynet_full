# Phone access: starts the model, the auth gateway (127.0.0.1:8090) and a Cloudflare quick tunnel to it.
# Prints the tunnel address and the token to type once into the phone chat. The address changes on every start.
$AI = 'C:\AI'
& "$AI\qwen-start.ps1"
if (-not (Test-Path "$AI\cloudflared.exe")) { Write-Output "Немає $AI\cloudflared.exe"; exit 1 }
$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*qwen-gateway.py*' })) {
    Start-Process $pyw -ArgumentList "-I `"$AI\qwen-gateway.py`"" -WindowStyle Hidden -RedirectStandardError "$AI\logs\gateway.log"
    Start-Sleep 2
}
$log = "$AI\logs\cloudflared.log"
# A running tunnel keeps its address: a new quick tunnel can take 5-15 minutes to appear in DNS.
$tunnel = Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "$AI\*" -and $_.Name -eq 'cloudflared.exe' }
if ($tunnel -and (Test-Path "$AI\tunnel-url.txt")) {
    $url = (Get-Content "$AI\tunnel-url.txt" -Raw).Trim()
    $token = (Get-Content "$AI\gateway-token.txt" -Raw).Trim()
    Write-Output "Тунель уже працює: $url"
    Write-Output "Токен:    $token"
    exit 0
}
$tunnel | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Remove-Item $log -ErrorAction SilentlyContinue
Start-Process "$AI\cloudflared.exe" -ArgumentList 'tunnel', '--no-autoupdate', '--url', 'http://127.0.0.1:8090', '--logfile', $log -WindowStyle Hidden
$url = $null
for ($i = 0; $i -lt 40 -and -not $url; $i++) {
    Start-Sleep 1
    if (Test-Path $log) { $m = Select-String -Path $log -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -First 1; if ($m) { $url = $m.Matches[0].Value } }
}
if (-not $url) { Write-Output "Тунель не піднявся, дивись $log"; exit 1 }
Set-Content "$AI\tunnel-url.txt" $url -Encoding ascii
$token = (Get-Content "$AI\gateway-token.txt" -Raw).Trim()
Write-Output ''
Write-Output '=== Чат з телефона ==='
Write-Output 'Сторінка: https://oko794314-cmyk.github.io/Skynet_full/phone-chat/'
Write-Output "Адреса:   $url"
Write-Output "Токен:    $token"
Write-Output 'Нова адреса з''являється в DNS через 5-15 хв. Ноут має бути увімкнений і не спати. Вимкнути: qwen-remote-off.bat'