#Requires -Version 5.1
param([switch]$Start)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$started = [Diagnostics.Stopwatch]::StartNew()
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:UV_CACHE_DIR = Join-Path $root 'workers\fashn\.uv-cache'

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
if (-not $uv) {
    Write-Host 'Installing uv using the official Windows installer.'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-Expression (Invoke-RestMethod 'https://astral.sh/uv/install.ps1')
    $uv = Join-Path $env:USERPROFILE '.local\bin\uv.exe'
}

$nvidia = Get-Command nvidia-smi -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $nvidia) { throw 'NVIDIA GPU/driver not found. GPU-free Mock: docs/development.md' }
$gpuInfo = & $nvidia.Source
if ($LASTEXITCODE -ne 0) { throw 'nvidia-smi failed. GPU-free Mock: docs/development.md' }
$match = [regex]::Match(($gpuInfo -join "`n"), 'CUDA Version:\s*(\d+\.\d+)')
if (-not $match.Success) { throw 'No usable NVIDIA CUDA driver. GPU-free Mock: docs/development.md' }
$cuda = [version]$match.Groups[1].Value
if ($cuda -lt [version]'11.8') { throw 'CUDA driver capability is below 11.8. GPU-free Mock: docs/development.md' }
Write-Host "Driver-supported CUDA: $cuda (driver capability, NOT installed CUDA Toolkit)."

Write-Host 'Syncing locked CPU environment (Python 3.11).'
& $uv sync --project (Join-Path $root 'backend') --locked --python 3.11
if ($LASTEXITCODE -ne 0) { throw "CPU uv sync failed: $LASTEXITCODE" }
$backendPython = Join-Path $root 'backend\.venv\Scripts\python.exe'
$gpuPython = Join-Path $root 'workers\fashn\.venv\Scripts\python.exe'
if ($cuda -ge [version]'12.6') {
    $profile = 'cu126'
    Write-Host 'Syncing locked GPU environment: Torch 2.7.1+cu126 / ORT 1.22.0.'
    & $uv sync --project (Join-Path $root 'workers\fashn') --locked --python 3.11
    if ($LASTEXITCODE -ne 0) { throw "GPU uv sync failed: $LASTEXITCODE" }
} else {
    if ($cuda -ge [version]'12.4') {
        $profile = 'cu124'; $torch = '2.6.0+cu124'; $vision = '0.21.0+cu124'
    } elseif ($cuda -ge [version]'12.1') {
        $profile = 'cu121'; $torch = '2.5.1+cu121'; $vision = '0.20.1+cu121'
    } else {
        $profile = 'cu118'; $torch = '2.7.1+cu118'; $vision = '0.22.1+cu118'
    }
    Write-Warning "Driver supports less than CUDA 12.6: installing $profile Torch wheels; repository uv.lock stays unchanged."
    if ($profile -eq 'cu118') {
        Write-Warning 'cu118 Torch does not supply the CUDA 12 runtime required by locked ORT 1.22.0. The real CUDA session check must pass; otherwise upgrade the NVIDIA driver.'
    }
    & $uv sync --project (Join-Path $root 'workers\fashn') --locked --python 3.11 --no-install-package torch --no-install-package torchvision
    if ($LASTEXITCODE -ne 0) { throw "GPU non-Torch sync failed: $LASTEXITCODE" }
    & $uv pip install --python $gpuPython --index-url "https://download.pytorch.org/whl/$profile" "torch==$torch" "torchvision==$vision"
    if ($LASTEXITCODE -ne 0) { throw "GPU $profile wheel installation failed: $LASTEXITCODE" }
}

& $backendPython -B (Join-Path $root 'scripts\download_models.py')
if ($LASTEXITCODE -ne 0) { throw "Model preparation failed: $LASTEXITCODE" }

$envFile = Join-Path $root '.env'
if (-not (Test-Path -LiteralPath $envFile)) {
    $initialize = @'
from pathlib import Path
import secrets, sys
root = Path(sys.argv[1])
values = {'APP_SECRET_KEY': secrets.token_urlsafe(48), 'INTERNAL_WORKER_TOKEN': secrets.token_urlsafe(48),
          'DASHSCOPE_API_KEY': '', 'DASHSCOPE_API_HOST': '',
          'API_DAILY_BUDGET_MICROYUAN': '0', 'API_JOB_BUDGET_MICROYUAN': '0'}
lines = (root / '.env.example').read_text(encoding='utf-8-sig').splitlines()
for i, line in enumerate(lines):
    key = line.split('=', 1)[0]
    if key in values:
        lines[i] = key + '=' + values[key]
with (root / '.env').open('x', encoding='utf-8') as output:
    output.write('\n'.join(lines) + '\n')
print('Created .env with independent random secrets; cloud key empty and budgets zero. Secret values are not displayed.')
'@
    & $backendPython -B -c $initialize $root
    if ($LASTEXITCODE -ne 0) { throw "First-run .env creation failed: $LASTEXITCODE" }
} else {
    Write-Host 'Existing .env preserved without editing or displaying its contents.'
}

Push-Location $root
try {
    & (Join-Path $root 'backend\.venv\Scripts\alembic.exe') -c (Join-Path $root 'backend\alembic.ini') upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed: $LASTEXITCODE" }
} finally {
    Pop-Location
}

$cpuCheck = @'
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / 'models/hivision/source'))
from hivision import IDCreator
print('CPU Hivision import: OK (patched local source, no Gradio)')
'@
& $backendPython -B -c $cpuCheck $root
if ($LASTEXITCODE -ne 0) { throw "CPU Hivision import check failed: $LASTEXITCODE" }

$gpuCheck = @'
from pathlib import Path
import sys
import numpy as np
import torch
import onnxruntime as ort
if not torch.cuda.is_available():
    raise RuntimeError('torch.cuda.is_available() is false; check NVIDIA driver')
if not torch.cuda.is_bf16_supported():
    raise RuntimeError('GPU does not support the required BF16 execution')
torch.from_numpy(np.zeros(1, dtype=np.float32)).to(device='cuda', dtype=torch.bfloat16)
ort.preload_dlls()
session = ort.InferenceSession(str(Path(sys.argv[1]) / 'models/fashn-vton/dwpose/yolox_l.onnx'), providers=['CUDAExecutionProvider'])
if session.get_providers()[0] != 'CUDAExecutionProvider':
    raise RuntimeError('DWPose CUDA session failed. Locked ORT 1.22 requires CUDA 12/cuDNN 9 runtime; cu118-only drivers require upgrading. No CPU fallback is accepted.')
torch.cuda.synchronize()
print(f'GPU self-check: Torch {torch.__version__}, runtime CUDA {torch.version.cuda}, ORT {ort.__version__}, CUDA=True, BF16=True, providers={session.get_providers()}')
'@
& $gpuPython -B -c $gpuCheck $root
if ($LASTEXITCODE -ne 0) { throw "GPU CUDA/BF16/ORT check failed: $LASTEXITCODE" }
Write-Host ("Setup passed: profile {0}, elapsed {1:N2}s; uv.lock unchanged." -f $profile, $started.Elapsed.TotalSeconds)

if ($Start) {
    try {
        & (Join-Path $PSScriptRoot 'start.ps1')
        & (Join-Path $PSScriptRoot 'doctor.ps1')
        if ($LASTEXITCODE -ne 0) { throw "doctor.ps1 failed: $LASTEXITCODE" }
    } catch {
        & (Join-Path $PSScriptRoot 'stop.ps1')
        throw
    }
}
