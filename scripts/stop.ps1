#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root 'data\runtime\pids.json'
if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Host '没有 PID 记录，无需停止。'
    exit 0
}

$state = Get-Content -LiteralPath $pidFile -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($name in @('backend', 'fashn')) {
    $recordedId = $state."${name}_pid"
    $process = Get-Process | Where-Object { $_.Id -eq $recordedId }
    if (-not $process) {
        Write-Host "$name 的 PID $recordedId 已退出。"
        continue
    }
    $expectedTicks = $state."${name}_start_ticks"
    if ($process.StartTime.ToUniversalTime().Ticks.ToString() -ne $expectedTicks) {
        throw "PID $recordedId 已被复用；未停止该进程，保留记录供人工核对。"
    }
    Stop-Process -Id $recordedId
    if (-not $process.WaitForExit(10000)) { throw "PID $recordedId 未在 10 秒内退出，保留 PID 记录。" }
    Write-Host "已停止 $name，PID $recordedId。"
}
Remove-Item -LiteralPath $pidFile
Write-Host '两个记录进程均已退出，PID 记录已清理。'
