param([switch]$NoBrowser)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path $PSScriptRoot -Parent)
$root=$pwd.Path
if (!(Test-Path .env)) {throw 'Missing project .env'}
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
$env:HF_HUB_OFFLINE='1'
$env:TRANSFORMERS_OFFLINE='1'
$env:TORCH_HOME="$pwd\data\test-runtime\torch"
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONUTF8='1'
$env:PYTORCH_CUDA_ALLOC_CONF='expandable_segments:True'

if(Test-Path data\test-runtime\python\.temp){
 $env:TEMP="$root\data\test-runtime\python\.temp"
 $env:TMP=$env:TEMP
}
$logs="$root\data\launcher-logs"
New-Item -ItemType Directory -Path $logs -Force | Out-Null
function Start-StudioServer($port,$exe,$arguments,$name){
 if(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue){return}
 if(!(Test-Path -LiteralPath $exe)){throw "Missing $exe"}
 $log=Join-Path $logs "$name-$(Get-Date -Format yyyyMMddHHmmssfff)"
 Start-Process -WindowStyle Hidden -FilePath $exe -ArgumentList $arguments -WorkingDirectory $root -RedirectStandardError "$log.err" -RedirectStandardOutput "$log.log"
}
$localGPU=$env:GPU_WORKER_URL -match '^http://(127\.0\.0\.1|localhost):8002/?$'
if($localGPU){
 Start-StudioServer 8002 "$root\workers\fashn\.venv\Scripts\python.exe" '-B -m workers.fashn.server' 'gpu'
}
$python="$root\data\test-runtime\backend-venv\Scripts\python.exe"
if(!(Test-Path $python)){$python="$root\backend\.venv\Scripts\python.exe"}
Start-StudioServer 8767 $python '-B -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8767' 'web'
$url='http://127.0.0.1:8767/'
foreach($attempt in 1..45){
 try{
  $ready=(Invoke-RestMethod "$($url)health/live" -TimeoutSec 2).status -eq 'ok'
  if($ready -and (Invoke-RestMethod "$($url)api/v1/auth/session" -TimeoutSec 2).csrf_token){
   if($localGPU -and !(Get-NetTCPConnection -LocalPort 8002 -State Listen -ErrorAction SilentlyContinue)){throw 'GPU starting'}
   Write-Host $url
   if(!$NoBrowser){Start-Process $url}
   return
  }
 }catch{}
 Start-Sleep 1
}
throw "Startup timeout. Check ports 8767/8002 and $logs"
