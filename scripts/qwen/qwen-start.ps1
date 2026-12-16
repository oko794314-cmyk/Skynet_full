# Starts the local Qwen4-35B-A3B (llama.cpp llama-server) hidden in the background and waits until it answers.
# Listens only on 127.0.0.1:8080. Run qwen-stop.bat to free the RAM and VRAM again (for games).
param([int]$IdleMinutes = 30)

$AI = 'C:\AI'
$Server = "$AI\llama.cpp\llama-server.exe"
$Model = "$AI\models\qwen4-35b\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
$KeyFile = "$AI\llama-key.txt"
$Logs = "$AI\logs"
$Health = 'http://127.0.0.1:8080/health'

function Test-Up { try { (Invoke-RestMethod $Health -TimeoutSec 2).status -eq 'ok' } catch { $false } }

if (Test-Up) { Write-Output 'Qwen вже працює: http://127.0.0.1:8080'; exit 0 }
foreach ($f in $Server, $Model) { if (-not (Test-Path $f)) { Write-Output "Немає файлу: $f"; exit 1 } }
New-Item -ItemType Directory -Force $Logs | Out-Null
if (-not (Test-Path $KeyFile)) {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    # Just the key and LF: this llama-server build rejects keys from a file with a comment line or CRLF.
    $key = 'sk-local-' + [Convert]::ToBase64String($bytes).Replace('+', 'a').Replace('/', 'b').TrimEnd('=')
    [IO.File]::WriteAllText($KeyFile, "$key`n")
}

# Measured on this laptop (Ryzen 7 4800H, RTX 3050 Ti 4 GB, 32 GB RAM): experts of the first 38 layers stay
# in RAM, the rest of the model goes to VRAM (~3.9 GB). 16K context; q8 KV cache and 32K were slower here.
# Thinking is off by default; a request can still send chat_template_kwargs {"enable_thinking": true}.
# One slot: the whole 16K and the prompt cache belong to one conversation (4 slots shared it and lost the cache).
# Sampling = Qwen4 card, non-thinking mode (presence_penalty 1.5 stops repeating loops).
# Vision: the projector (mmproj) runs on the CPU, there is no VRAM left for it.
$env:LLAMA_ARG_CHAT_TEMPLATE_KWARGS = '{"enable_thinking":false}'
$Mmproj = "$AI\models\qwen4-35b\mmproj-F16.gguf"
$sargs = @(
    '-m', $Model, '-a', 'qwen4-35b',
    '--host', '127.0.0.1', '--port', '8080',
    '--jinja', '-ngl', '99', '--n-cpu-moe', '38', '-c', '16384', '-t', '8', '--fit', 'off',
    '-np', '1', '--cache-reuse', '256',
    '--temp', '0.7', '--top-p', '0.8', '--top-k', '20', '--min-p', '0', '--presence-penalty', '1.5',
    '--api-key-file', $KeyFile, '--metrics', '--log-file', "$Logs\llama-server.log"
)
if (Test-Path $Mmproj) { $sargs += @('--mmproj', $Mmproj, '--no-mmproj-offload', '--image-max-tokens', '1024') }
$proc = Start-Process $Server -ArgumentList $sargs -WindowStyle Hidden -PassThru -RedirectStandardOutput "$Logs\server-out.log" -RedirectStandardError "$Logs\server-err.log"
# Laptop care: below-normal priority keeps the mouse, the browser and Skynet's window smooth while Qwen works,
# and costs nothing when the PC is otherwise idle.
try { $proc.PriorityClass = 'BelowNormal' } catch { }

for ($i = 0; $i -lt 90; $i++) {
    Start-Sleep 2
    if (Test-Up) { break }
    if (-not (Get-Process llama-server -ErrorAction SilentlyContinue)) {
        Write-Output "llama-server впав. Дивись $Logs\server-err.log"; exit 1
    }
}
if (-not (Test-Up)) { Write-Output 'Qwen не встиг запуститися за 3 хв'; exit 1 }

# Idle auto-unload: stops the server after $IdleMinutes without requests (0 = never).
if ($IdleMinutes -gt 0 -and (Test-Path "$AI\qwen-idle.py")) {
    $running = Get-CimInstance Win32_Process -Filter "Name like 'py%.exe'" | Where-Object { $_.CommandLine -like '*qwen-idle.py*' }
    if (-not $running) {
        $pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
        if (-not $pyw) { $pyw = (Get-Command pyw.exe -ErrorAction SilentlyContinue).Source }
        if ($pyw) { Start-Process $pyw -ArgumentList "-I `"$AI\qwen-idle.py`" --minutes $IdleMinutes" -WindowStyle Hidden }
    }
}
Write-Output 'Qwen працює: http://127.0.0.1:8080 (модель qwen4-35b)'
