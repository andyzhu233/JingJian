$ErrorActionPreference='Stop'
$path=Join-Path ([Environment]::GetFolderPath('Startup')) 'JingJian-Studio-8767.lnk'
$target=Join-Path $PSScriptRoot 'start-studio.ps1'
$shell=New-Object -ComObject WScript.Shell
$link=$shell.CreateShortcut($path)
if(Test-Path -LiteralPath $path){
 if(!$link.Arguments.Contains($target)){throw '已有同名快捷方式，请检查其来源。'}
 if((Read-Host '关闭镜间登录自启？输入 Y 确认') -eq 'Y'){
  Remove-Item -LiteralPath $path
  Write-Host '已关闭登录自启。'
 }
}else{
 if((Read-Host '允许登录 Windows 时后台启动镜间网站及本地试穿服务？输入 Y 确认') -eq 'Y'){
  $link.TargetPath="$PSHOME\powershell.exe"
  $link.Arguments="-NoProfile -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File ""$target"" -NoBrowser"
  $link.WorkingDirectory=Split-Path $PSScriptRoot -Parent
  $link.WindowStyle=7
  $link.Save()
  Write-Host '已开启。再次运行本工具可关闭。'
 }
}
