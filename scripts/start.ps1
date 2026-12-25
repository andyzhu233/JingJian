#Requires -Version 5.1
param([int]$TimeoutSeconds = 120)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root 'data\runtime\pids.json'

if (Test-Path -LiteralPath $pidFile) {
    $previous = Get-Content -LiteralPath $pidFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $liveIds = @(Get-Process | Select-Object -ExpandProperty Id)
    foreach ($recordedId in @($previous.backend_pid, $previous.fashn_pid)) {
        if ($recordedId -in $liveIds) { throw "已记录的 PID $recordedId 仍在运行；请先检查或执行 stop.ps1。" }
    }
    Remove-Item -LiteralPath $pidFile
}

foreach ($line in Get-Content -LiteralPath (Join-Path $root '.env') -Encoding UTF8) {
    $line = $line.Trim()
    if ($line -match '^(ALIBABA_CLOUD_ACCESS_KEY_ID|ALIBABA_CLOUD_ACCESS_KEY_SECRET|ALIBABA_CLOUD_SECURITY_TOKEN|BSS_PRODUCT_CODE)\s*=') { continue }
    if ($line -eq '' -or $line.StartsWith('#')) { continue }
    $parts = $line.Split([char[]]'=', 2)
    $value = $parts[1].Trim()
    if (($value.StartsWith('"') -and $value.EndsWith('"')) -or
        ($value.StartsWith("'") -and $value.EndsWith("'"))) {
        $value = $value.Substring(1, $value.Length - 2)
    }
    [Environment]::SetEnvironmentVariable($parts[0].Trim(), $value, 'Process')
}
foreach ($name in @('APP_SECRET_KEY', 'INTERNAL_WORKER_TOKEN')) {
    if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) { throw ".env 未配置 $name。" }
}
$occupied = @([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -in @(8000, 8002) } | Select-Object -ExpandProperty Port -Unique)
if ($occupied.Count -gt 0) { throw "端口已被占用：$($occupied -join ', ')；不会自动结束占用进程。" }

New-Item -ItemType Directory -Force -Path (Join-Path $root 'data\runtime'), (Join-Path $root 'data\logs') | Out-Null
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:UVICORN_RELOAD = 'false'
# Windows Start-Process 不能将 stdout/stderr 重定向到同一文件。
# 此短命 Python 启动代码合并日志后退出；下面用 CIM 取得 venv 启动器的实际子进程。
$launch = @'
import json, subprocess, sys
from pathlib import Path
root = Path(sys.argv[1])
children = []
try:
    for name, directory, application, port in (
        ('backend', 'backend', 'app.main:app', '8000'),
        ('fashn', 'workers/fashn', 'server:app', '8002'),
    ):
        python = root / directory / '.venv/Scripts/python.exe'
        with (root / 'data/logs' / (name + '.log')).open('ab', buffering=0) as log:
            child = subprocess.Popen(
                [str(python), '-m', 'uvicorn', application, '--app-dir', str(root / directory),
                 '--host', '127.0.0.1', '--port', port, '--workers', '1'],
                cwd=str(root), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        children.append(child)
except Exception:
    for child in children:
        child.terminate()
        child.wait()
    raise
print(json.dumps([child.pid for child in children]))
'@

$processes = @()
try {
    $json = & (Join-Path $root 'backend\.venv\Scripts\python.exe') -c $launch $root
    if ($LASTEXITCODE -ne 0) { throw "启动子进程失败，退出码 $LASTEXITCODE；原始错误见上方。" }
    $launcherIds = $json | ConvertFrom-Json
    $launchers = @(Get-Process | Where-Object { $_.Id -in $launcherIds })
    $processes = $launchers
    $resolveDeadline = [DateTime]::UtcNow.AddSeconds(5)
    do {
        $children = @(Get-CimInstance Win32_Process -Filter (
            "ParentProcessId = $($launcherIds[0]) OR ParentProcessId = $($launcherIds[1])"
        ) | Where-Object { $_.Name -eq 'python.exe' })
        $actualIds = @($children | Select-Object -ExpandProperty ProcessId)
        $actual = @(Get-Process | Where-Object { $_.Id -in $actualIds })
        $processes = @($actual) + @($launchers)
        if ($actual.Count -eq 2) { break }
        foreach ($launcher in $launchers) {
            if ($launcher.HasExited) { throw 'Python 启动后立即退出，请检查 data/logs/ 下的日志。' }
        }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $resolveDeadline)
    if ($actual.Count -ne 2) { throw '无法取得两个实际 Python 进程，请检查 Windows CIM 和服务日志。' }
    $backendId = ($children | Where-Object { $_.ParentProcessId -eq $launcherIds[0] }).ProcessId
    $fashnId = ($children | Where-Object { $_.ParentProcessId -eq $launcherIds[1] }).ProcessId
    $backend = $actual | Where-Object { $_.Id -eq $backendId }
    $fashn = $actual | Where-Object { $_.Id -eq $fashnId }
    [ordered]@{
        backend_pid = $backend.Id
        fashn_pid = $fashn.Id
        started_at = [DateTime]::UtcNow.ToString('o')
        backend_start_ticks = $backend.StartTime.ToUniversalTime().Ticks.ToString()
        fashn_start_ticks = $fashn.StartTime.ToUniversalTime().Ticks.ToString()
    } | ConvertTo-Json | Set-Content -LiteralPath $pidFile -Encoding UTF8

    $targets = @(
        @{ Name = '主后端'; Url = 'http://127.0.0.1:8000/health/live'; Headers = @{}; Ready = $false; LastError = '' },
        @{ Name = 'GPU Worker'; Url = 'http://127.0.0.1:8002/internal/health'; Headers = @{ Authorization = "Bearer $env:INTERNAL_WORKER_TOKEN" }; Ready = $false; LastError = '' }
    )
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        foreach ($process in $processes) {
            if ($process.HasExited) { throw "PID $($process.Id) 已退出；请检查 data/logs/ 下的日志。" }
        }
        foreach ($target in $targets) {
            if ($target.Ready) { continue }
            try {
                $response = Invoke-WebRequest -Uri $target.Url -Headers $target.Headers -UseBasicParsing -TimeoutSec 2
                $target.Ready = $response.StatusCode -eq 200
                if ($target.Ready) { Write-Host "$($target.Name) 已就绪：$($target.Url)" }
            } catch {
                $message = $_.Exception.Message
                if ($message -ne $target.LastError) { Write-Host "$($target.Name) 等待就绪：$message" }
                $target.LastError = $message
            }
        }
        if ($targets[0].Ready -and $targets[1].Ready) { break }
        Start-Sleep -Seconds 1
    }
    if (-not ($targets[0].Ready -and $targets[1].Ready)) { throw '等待健康检查超时；两个进程将停止，详见 data/logs/。' }
    Write-Host "启动成功。PID：后端 $($backend.Id)，GPU Worker $($fashn.Id)。"
} catch {
    # 启动事务失败时清理本次创建的进程，随后原样抛出，不吞掉错误。
    foreach ($process in $processes) {
        if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
    }
    if (Test-Path -LiteralPath $pidFile) { Remove-Item -LiteralPath $pidFile }
    throw
}
