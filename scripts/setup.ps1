#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

$command = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($command) {
    $uv = $command.Source
} else {
    $uv = @(
        (Join-Path $env:USERPROFILE '.local\bin\uv.exe'),
        (Join-Path $root 'backend\.venv\Scripts\uv.exe'),
        (Join-Path $root 'workers\fashn\.venv\Scripts\uv.exe')
    ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $uv) { throw '未找到 uv。请安装 uv 并加入 PATH，或放到用户 .local\bin。' }

foreach ($project in @('backend', 'workers\fashn')) {
    Write-Host "同步锁定环境：$project"
    & $uv sync --project (Join-Path $root $project) --locked --python 3.11
    if ($LASTEXITCODE -ne 0) { throw "uv sync 失败：$project，退出码 $LASTEXITCODE" }
}

$manifest = Get-Content -LiteralPath (Join-Path $root 'models\manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$count = 0
foreach ($model in $manifest.weights) {
    foreach ($artifact in $model.artifacts) {
        $relative = Join-Path $model.local_directory $artifact.path
        $path = Join-Path $root $relative
        $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
        if ($actual -ne $artifact.sha256) { throw "权重 SHA-256 不匹配：$relative" }
        $count++
        Write-Host "权重通过：$relative"
    }
}
Write-Host "权重校验完成：$count 份。"

if (-not (Test-Path -LiteralPath (Join-Path $root '.env'))) {
    Write-Warning '尚无 .env。请从 .env.example 复制并填写真实密钥，再启动服务；本脚本不生成密钥。'
}

$alembicConfig = Join-Path $root 'backend\alembic.ini'
if (Test-Path -LiteralPath $alembicConfig) {
    Push-Location $root
    try {
        & (Join-Path $root 'backend\.venv\Scripts\alembic.exe') -c $alembicConfig upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Alembic 迁移失败，退出码 $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
} else {
    Write-Host '未发现 backend/alembic.ini，未执行数据库迁移。'
}
Write-Host '环境同步和权重核验完成。'
