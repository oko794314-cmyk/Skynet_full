# Copies the Qwen scripts to C:\AI and puts "Qwen ON" / "Qwen OFF" shortcuts on the desktop.
$src = $PSScriptRoot
$AI = 'C:\AI'
New-Item -ItemType Directory -Force $AI | Out-Null
Get-ChildItem $src -File | Where-Object { $_.Name -notin 'install.ps1', 'install-voice.ps1', 'README.md' } | Copy-Item -Destination $AI -Force
$desk = [Environment]::GetFolderPath('Desktop')
$sh = New-Object -ComObject WScript.Shell
foreach ($p in @(@('Qwen ON', 'qwen-start.bat'), @('Qwen OFF', 'qwen-stop.bat'))) {
    $l = $sh.CreateShortcut("$desk\$($p[0]).lnk")
    $l.TargetPath = "$AI\$($p[1])"
    $l.WorkingDirectory = $AI
    $l.WindowStyle = 7
    $l.Save()
}
Write-Output "Скрипти скопійовано в $AI, ярлики Qwen ON / Qwen OFF на робочому столі."