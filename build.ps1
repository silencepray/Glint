# 打包脚本：把 run.py 打成单文件 exe
# 用法：在 PowerShell 里执行  .\build.ps1
#      或指定 Python：.\build.ps1 -Python "C:\xxx\python.exe"

param(
    [string]$Python = "C:\Users\Lenovo\AppData\Local\Programs\Python\Python314\python.exe"
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

Write-Host "== 1/5 跑测试 =="
& $Python -m pytest -q
if ($LASTEXITCODE -ne 0) {
    Write-Host "测试没通过，停止打包（改完再跑一遍 .\build.ps1）" -ForegroundColor Red
    exit 1
}

Write-Host "== 2/5 生成图标 =="
& $Python make_icon.py

Write-Host "== 3/5 生成版本资源（exe 属性里的版本号 / 产品名）=="
& $Python make_versionfile.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "版本资源生成失败" -ForegroundColor Red
    exit 1
}
$verfile = Join-Path $PSScriptRoot "build\version_info.txt"
if (-not (Test-Path -LiteralPath $verfile)) {
    Write-Host "版本资源不存在：$verfile" -ForegroundColor Red
    exit 1
}

Write-Host "== 4/5 PyInstaller 打包（第一次约 1-3 分钟）=="
$icon = Join-Path $PSScriptRoot "assets\app.ico"
if (-not (Test-Path -LiteralPath $icon)) {
    Write-Host "图标不存在：$icon" -ForegroundColor Red
    exit 1
}

& $Python -m PyInstaller `
    --noconfirm --clean --onefile --windowed `
    --name "Glint" `
    --icon $icon `
    --version-file $verfile `
    --hidden-import "pystray._win32" `
    --hidden-import "pynput.keyboard._win32" `
    --hidden-import "pynput.mouse._win32" `
    --collect-submodules "comtypes" `
    --distpath "dist" `
    --workpath "build" `
    --specpath "build" `
    "run.py"

if ($LASTEXITCODE -ne 0) {
    Write-Host "打包失败" -ForegroundColor Red
    exit 1
}

Write-Host "== 5/5 完成 =="
$exe = Join-Path $PSScriptRoot "dist\Glint.exe"
if (Test-Path -LiteralPath $exe) {
    $size = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1)
    Write-Host "产物：$exe  ($size MB)" -ForegroundColor Green
    $vi = (Get-Item -LiteralPath $exe).VersionInfo
    Write-Host "版本资源：$($vi.FileVersion) · $($vi.ProductName) · $($vi.FileDescription)" -ForegroundColor Green
} else {
    Write-Host "未找到产物，检查上面的输出" -ForegroundColor Yellow
}
