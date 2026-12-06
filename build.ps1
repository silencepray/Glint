# 打包脚本：把 run.py 打成 exe
# 用法：.\build.ps1                 两种产物都打（默认）
#      .\build.ps1 -Mode onefile   只打单文件 dist\Glint.exe
#      .\build.ps1 -Mode onedir    只打目录版 dist\Glint\ + zip
#      .\build.ps1 -Python "C:\xxx\python.exe"
#
# 为什么要两种：
#   onefile 每次启动都要把整个包解到 %TEMP%\_MEIxxxx，冷启动 3~5 秒；
#   onedir 直接读磁盘上的文件，启动 1 秒内，代价是分发得打成一个 zip。
#   两种都保留——很多人就图单个 exe 的方便。

param(
    [string]$Python = "C:\Users\Lenovo\AppData\Local\Programs\Python\Python314\python.exe",
    [ValidateSet("all", "onefile", "onedir")]
    [string]$Mode = "all"
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

function Fail($msg) {
    Write-Host $msg -ForegroundColor Red
    exit 1
}

# 版本号只在 version.py 里维护一份，这里读出来给 zip 命名、写校验文件
$versionPy = Join-Path $PSScriptRoot "version.py"
$version = (& $Python -c "import version; print(version.__version__)").Trim()
if (-not $version) { Fail "读不到 version.py 里的版本号" }

$doOnefile = $Mode -ne "onedir"
$doOnedir = $Mode -ne "onefile"
$steps = 4 + [int]$doOnefile + [int]$doOnedir
$step = 0

function Step($msg) {
    $script:step += 1
    Write-Host ("== {0}/{1} {2} ==" -f $script:step, $script:steps, $msg)
}

Step "跑测试"
& $Python -m pytest -q
if ($LASTEXITCODE -ne 0) {
    Fail "测试没通过，停止打包（改完再跑一遍 .\build.ps1）"
}

Step "生成图标"
& $Python make_icon.py

Step "生成版本资源（exe 属性里的版本号 / 产品名）"
& $Python make_versionfile.py
if ($LASTEXITCODE -ne 0) { Fail "版本资源生成失败" }
$verfile = Join-Path $PSScriptRoot "build\version_info.txt"
if (-not (Test-Path -LiteralPath $verfile)) { Fail "版本资源不存在：$verfile" }

$icon = Join-Path $PSScriptRoot "assets\app.ico"
if (-not (Test-Path -LiteralPath $icon)) { Fail "图标不存在：$icon" }

$commonArgs = @(
    "--noconfirm", "--clean", "--windowed",
    "--name", "Glint",
    "--icon", $icon,
    "--version-file", $verfile,
    "--hidden-import", "pystray._win32",
    "--hidden-import", "pynput.keyboard._win32",
    "--hidden-import", "pynput.mouse._win32",
    # 整窗翻译侧栏在 _ensure_reader() 里延迟导入；uiautomation 只在 selftest 里点过，
    # 两个都显式带上，缺了分别是"侧栏点了没反应"和"整窗翻译不可用"
    "--hidden-import", "reader_window",
    "--hidden-import", "uiautomation",
    "--collect-submodules", "comtypes",
    # OCR 用的是 winrt（pywinrt）：模块在函数里延迟导入，打包器不一定能追到，
    # 这里显式点出来，缺了会出现"截图翻译点了没反应"
    "--hidden-import", "winrt.windows.media.ocr",
    "--hidden-import", "winrt.windows.graphics.imaging",
    "--hidden-import", "winrt.windows.storage.streams",
    "--hidden-import", "winrt.windows.globalization",
    # winrt 带了自己的 PyInstaller hook（winrt/__pyinstaller），collect-all 才会把
    # _winrt.pyd 和各语言绑定一起搬进去
    "--collect-all", "winrt"
)

$results = @()

if ($doOnefile) {
    Step "PyInstaller 单文件（第一次约 1-3 分钟）"
    & $Python -m PyInstaller @commonArgs `
        --onefile `
        --distpath "dist" `
        --workpath "build\onefile" `
        --specpath "build\onefile" `
        "run.py"
    if ($LASTEXITCODE -ne 0) { Fail "单文件打包失败" }

    $exe = Join-Path $PSScriptRoot "dist\Glint.exe"
    if (-not (Test-Path -LiteralPath $exe)) { Fail "没找到产物：$exe" }
    $results += [pscustomobject]@{ Name = "Glint.exe（单文件）"; Path = $exe }
}

if ($doOnedir) {
    Step "PyInstaller 目录版（启动快）"
    & $Python -m PyInstaller @commonArgs `
        --onedir `
        --distpath "dist" `
        --workpath "build\onedir" `
        --specpath "build\onedir" `
        "run.py"
    if ($LASTEXITCODE -ne 0) { Fail "目录版打包失败" }

    $dir = Join-Path $PSScriptRoot "dist\Glint"
    $dirExe = Join-Path $dir "Glint.exe"
    if (-not (Test-Path -LiteralPath $dirExe)) { Fail "没找到产物：$dirExe" }

    $zip = Join-Path $PSScriptRoot "dist\Glint-$version-onedir.zip"
    if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
    Compress-Archive -Path $dir -DestinationPath $zip -CompressionLevel Optimal
    $results += [pscustomobject]@{ Name = "Glint-$version-onedir.zip（目录版）"; Path = $zip }
}

Step "完成"
foreach ($r in $results) {
    $size = [math]::Round((Get-Item -LiteralPath $r.Path).Length / 1MB, 1)
    Write-Host "产物：$($r.Path)  ($size MB)" -ForegroundColor Green
}

$exeForVersion = if ($doOnefile) { Join-Path $PSScriptRoot "dist\Glint.exe" } else { Join-Path $PSScriptRoot "dist\Glint\Glint.exe" }
$vi = (Get-Item -LiteralPath $exeForVersion).VersionInfo
Write-Host "版本资源：$($vi.FileVersion) · $($vi.ProductName) · $($vi.InternalName).exe" -ForegroundColor Green

# 校验文件：发到网盘/群里，对方下完能核对是不是同一个包
$sums = Join-Path $PSScriptRoot "dist\SHA256SUMS.txt"
$lines = foreach ($r in $results) {
    $hash = (Get-FileHash -LiteralPath $r.Path -Algorithm SHA256).Hash.ToLower()
    "$hash  $(Split-Path -Leaf $r.Path)"
}
$lines | Set-Content -LiteralPath $sums -Encoding utf8
Write-Host "校验文件：$sums" -ForegroundColor Green
$lines | ForEach-Object { Write-Host "  $_" }