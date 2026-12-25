#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$issues = @()

Write-Host '=== 镜间 Windows 运行诊断 ==='
foreach ($name in @('backend', 'workers\fashn')) {
    $python = Join-Path $root "$name\.venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $python -PathType Leaf) {
        Write-Host "[通过] 虚拟环境：$name"
    } else {
        $issues += "缺少虚拟环境：$name"
        Write-Host "[失败] 缺少虚拟环境：$name" -ForegroundColor Red
    }
}

$nvidia = Get-Command nvidia-smi -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($nvidia) {
    $gpu = & $nvidia.Source --query-gpu=name,driver_version,memory.total --format=csv,noheader
    if ($LASTEXITCODE -eq 0) {
        Write-Host '[通过] GPU（型号、驱动、总显存）：'
        $gpu | ForEach-Object { Write-Host "  $_" }
    } else {
        $issues += "nvidia-smi 退出码 $LASTEXITCODE"
        Write-Host "[失败] nvidia-smi 退出码 $LASTEXITCODE" -ForegroundColor Red
    }
} else {
    $issues += '未找到 nvidia-smi'
    Write-Host '[失败] 未找到 nvidia-smi。' -ForegroundColor Red
}

$manifest = Get-Content -LiteralPath (Join-Path $root 'models\manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$checked = 0
$matched = 0
foreach ($model in $manifest.weights) {
    foreach ($artifact in $model.artifacts) {
        $checked++
        $relative = Join-Path $model.local_directory $artifact.path
        $path = Join-Path $root $relative
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            $issues += "缺少权重：$relative"
            Write-Host "[失败] 缺少权重：$relative" -ForegroundColor Red
            continue
        }
        $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
        if ($actual -ne $artifact.sha256) {
            $issues += "权重哈希不匹配：$relative"
            Write-Host "[失败] 权重哈希不匹配：$relative" -ForegroundColor Red
        } else {
            $matched++
            Write-Host "[通过] 权重：$relative"
        }
    }
}
Write-Host "权重摘要：$matched / $checked 份 SHA-256 匹配。"

$config = @{}
$envFile = Join-Path $root '.env'
if (Test-Path -LiteralPath $envFile) {
    foreach ($line in Get-Content -LiteralPath $envFile -Encoding UTF8) {
        $line = $line.Trim()
        if ($line -eq '' -or $line.StartsWith('#')) { continue }
        $parts = $line.Split([char[]]'=', 2)
        $value = $parts[1].Trim()
        if (($value.StartsWith('"') -and $value.EndsWith('"')) -or
            ($value.StartsWith("'") -and $value.EndsWith("'"))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $config[$parts[0].Trim()] = $value
    }
} else {
    $issues += '缺少 .env'
    Write-Host '[失败] 缺少 .env，请复制 .env.example 并填写真实配置。' -ForegroundColor Red
}
foreach ($name in @('APP_SECRET_KEY', 'DATA_DIR', 'GPU_WORKER_URL', 'INTERNAL_WORKER_TOKEN', 'API_DAILY_BUDGET_MICROYUAN', 'API_JOB_BUDGET_MICROYUAN')) {
    if ([string]::IsNullOrWhiteSpace($config[$name])) {
        $issues += "未配置 $name"
        Write-Host "[失败] 配置未填写：$name" -ForegroundColor Red
    } else {
        Write-Host "[通过] 配置已填写：$name（值不显示）"
    }
}
foreach ($name in @('DASHSCOPE_API_KEY', 'DASHSCOPE_API_HOST', 'PORTRAIT_MODEL')) {
    if ([string]::IsNullOrWhiteSpace($config[$name])) {
        Write-Host "[提示] 云写真配置未填写：$name；云写真不可用，不影响离线功能。" -ForegroundColor Yellow
    } else {
        Write-Host "[通过] 云写真配置已填写：$name（值不显示）"
    }
}

$targets = @(
    @{ Name = '主后端'; Url = 'http://127.0.0.1:8000/health/live'; Headers = @{} },
    @{ Name = 'GPU Worker'; Url = 'http://127.0.0.1:8002/internal/health'; Headers = @{ Authorization = "Bearer $($config['INTERNAL_WORKER_TOKEN'])" } }
)
foreach ($target in $targets) {
    try {
        $response = Invoke-WebRequest -Uri $target.Url -Headers $target.Headers -UseBasicParsing -TimeoutSec 3
        if ($response.StatusCode -eq 200) {
            Write-Host "[通过] $($target.Name) 健康检查 HTTP 200。"
        } else {
            $issues += "$($target.Name) HTTP $($response.StatusCode)"
            Write-Host "[失败] $($target.Name) HTTP $($response.StatusCode)" -ForegroundColor Red
        }
    } catch {
        $issues += "$($target.Name) 健康检查失败"
        Write-Host "[失败] $($target.Name) 健康检查：$($_.Exception.Message)" -ForegroundColor Red
    }
}
if ($issues.Count -gt 0) {
    Write-Host "诊断结束：$($issues.Count) 项异常；未启动或停止任何服务。" -ForegroundColor Red
    exit 1
}
Write-Host '诊断通过：环境、GPU、权重、配置和两个健康端点均正常。' -ForegroundColor Green
