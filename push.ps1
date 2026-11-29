# 一键推送到 GitHub（走 SSH over 443，国内直连不需要代理）
# 用法：
#   .\push.ps1                         自动生成提交信息
#   .\push.ps1 "修复取词偏移问题"       使用指定提交信息

param([string]$Message = "")

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$git  = Join-Path $root "_tools\PortableGit\cmd\git.exe"
$ssh  = Join-Path $root "_tools\PortableGit\usr\bin\ssh.exe"
$keyPath = Join-Path $env:USERPROFILE ".ssh\glint"

if (-not (Test-Path $git)) {
    Write-Host "找不到 _tools\PortableGit，请先解压 PortableGit 到该项目目录。" -ForegroundColor Red
    exit 1
}

if ([string]::IsNullOrWhiteSpace($Message)) {
    $Message = "update " + (Get-Date -Format "yyyy-MM-dd HH:mm")
}

$env:GIT_SSH_COMMAND = "`"$($ssh -replace '\\','/')`" -i $($keyPath -replace '\\','/') -o StrictHostKeyChecking=accept-new"

Set-Location $root
& $git add -A
$staged = & $git diff --cached --name-only
if (-not $staged) {
    Write-Host "没有需要提交的改动。" -ForegroundColor Yellow
    exit 0
}

Write-Host "即将提交："
$staged | ForEach-Object { "  $_" }
& $git commit -m $Message
& $git push origin main
if ($LASTEXITCODE -ne 0) {
    Write-Host "推送失败，检查网络或密钥。" -ForegroundColor Red
    exit $LASTEXITCODE
}
Write-Host "已推送。" -ForegroundColor Green
