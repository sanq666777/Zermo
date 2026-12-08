<#
  Zermo 一键配置：在一台新的 Windows 电脑上，从源码装好整个应用。

  用法（两步）：
    git clone https://github.com/sanq666777/zermo.git D:\Zermo\app
    powershell -ExecutionPolicy Bypass -File D:\Zermo\app\zermo\setup.ps1

  它会：
    1. 检查 Git、Python 3.12+、VS 2022 生成工具（C++）。缺的用 winget 自动装（会弹系统授权）。
    2. 从当前源码构建自带 Python 后端的桌面应用（第一次 30-40 分钟，之后快很多）。
    3. 把应用放进  <根目录>\release ，把种子模板放进  <根目录>\data\seed 。
       第一次打开应用时，会从种子自动建好 data\home（Zero 和 Hermes 的灵魂、技能、配方）。
    4. 在桌面和开始菜单放 Zermo 快捷方式。
    5. 注册 Hermes 安装给 magpie 自动发现（%LOCALAPPDATA%\hermes），不改系统 PATH，也不建额外快捷方式。

  根目录 = app 的上一级（上面的例子里是 D:\Zermo）。已有的 data\home 不会被覆盖。
  不需要任何密钥；模型和账号在第一次打开应用时自己填。
#>
[CmdletBinding()]
param(
  [switch]$SkipBuild,
  [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$App = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Root = Split-Path -Parent $App
$Release = Join-Path $Root 'release'
$Data = Join-Path $Root 'data'

function Step([string]$Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }
function Fail([string]$Text) { Write-Host "失败：$Text" -ForegroundColor Red; if (-not $NoPause) { Read-Host '按回车退出' }; exit 1 }
function Have([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Winget-Install([string]$Id, [string]$Extra = '') {
  if (-not (Have 'winget')) { Fail "缺少 $Id，且这台电脑没有 winget。请手动安装后重新运行。" }
  Write-Host "正在安装 $Id ..."
  $args = @('install', '--id', $Id, '-e', '--accept-package-agreements', '--accept-source-agreements')
  if ($Extra) { $args += @('--override', $Extra) }
  & winget @args
  $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

Step "根目录：$Root"

# ── 1. 前置工具 ───────────────────────────────────────────────────────────────
Step '检查 Git'
if (-not (Have 'git')) { Winget-Install 'Git.Git' }
if (-not (Have 'git')) { Fail 'Git 安装后仍找不到，请重开 PowerShell 再运行。' }

Step '检查 Python 3.12+'
$python = $null
foreach ($candidate in @($env:HERMES_PYTHON, 'py', 'python')) {
  if (-not $candidate) { continue }
  $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
  if (-not $cmd -or $cmd.Source -like '*\WindowsApps\*') { continue }
  $flag = if ($candidate -eq 'py') { @('-3') } else { @() }
  $v = & $cmd.Source @flag -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
  if ($v -and [version]$v -ge [version]'3.12') { $python = @($cmd.Source) + $flag; break }
}
if (-not $python) {
  Winget-Install 'Python.Python.3.12'
  $cmd = Get-Command 'py' -ErrorAction SilentlyContinue
  if ($cmd) { $python = @($cmd.Source, '-3') } else { Fail 'Python 安装后仍找不到，请重开 PowerShell 再运行。' }
}
Write-Host "Python：$($python -join ' ')"

Step '检查 VS 2022 生成工具（C++）'
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vsPath = $null
if (Test-Path $vswhere) {
  $vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
}
if (-not $vsPath) {
  Winget-Install 'Microsoft.VisualStudio.2022.BuildTools' '--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended'
  if (Test-Path $vswhere) {
    $vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
  }
  if (-not $vsPath) { Fail 'VS 生成工具没装好。请手动安装“使用 C++ 的桌面开发”后重新运行。' }
}
$vcvars = Join-Path $vsPath 'VC\Auxiliary\Build\vcvars64.bat'
Write-Host "VS：$vsPath"

# ── 2. 构建 ──────────────────────────────────────────────────────────────────
$built = Join-Path $App 'apps\desktop\release\win-unpacked'
if (-not $SkipBuild) {
  Step '构建应用（第一次 30-40 分钟）'
  $status = git -C $App status --porcelain --untracked-files=no
  if ($status) { Fail "源码有未提交的修改，构建只打包已提交的版本：`n$status" }
  $commit = (git -C $App rev-parse HEAD).Trim()
  $pyCmd = ($python | ForEach-Object { if ($_ -match ' ') { "`"$_`"" } else { $_ } }) -join ' '
  $bat = Join-Path $env:TEMP 'zermo-build.bat'
  @"
@echo off
call "$vcvars" >nul 2>&1
set DISTUTILS_USE_SDK=1
set MSSdk=1
set VSLANG=1033
set HERMES_DESKTOP_DIR_ONLY=1
set HERMES_ZERO_PORTABLE_IDENTITY=1
$pyCmd "$App\scripts\bundles\desktop.py" --repo "$App" --commit $commit --variant bundled --work "$App\.build\desktop-job" --cache "$App\.cache\desktop-inputs"
exit /b %ERRORLEVEL%
"@ | Set-Content -LiteralPath $bat -Encoding ASCII
  & cmd /c "`"$bat`""
  if ($LASTEXITCODE -ne 0) { Fail "构建失败（退出码 $LASTEXITCODE），上面有原因。" }
}
if (-not (Test-Path (Join-Path $built 'Zermo.exe'))) { Fail "没找到构建结果：$built\Zermo.exe" }

# ── 3. 放进 release，种子放进 data\seed ───────────────────────────────────────
Step '安装到 release'
# Everything running out of release (Zermo and its bundled Python backend) holds files open.
Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path -like "$Release\*" } |
  Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
if (Test-Path $Release) { Remove-Item -LiteralPath $Release -Recurse -Force }
robocopy $built $Release /E /R:1 /W:1 /NFL /NDL /NP /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "复制到 release 失败（$LASTEXITCODE）" }
foreach ($dir in @($Release, (Join-Path $Release 'resources'), (Join-Path $Release 'resources\app'))) {
  if (Test-Path $dir) {
    [IO.File]::WriteAllText((Join-Path $dir '.zero-fork'), "Zero fork. This build is not updated by hermes update.`n", (New-Object Text.UTF8Encoding($false)))
  }
}

Step '放好种子模板'
$seed = Join-Path $Data 'seed'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
# 种子只补缺，不覆盖（已有的 data\seed 可能被你改过）。
robocopy (Join-Path $PSScriptRoot 'seed') $seed /E /XC /XN /XO /R:1 /W:1 /NFL /NDL /NP /NJH /NJS | Out-Null
foreach ($name in @('start.bat', 'sync-official.bat')) {
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination (Join-Path $Root $name) -Force
}

# ── 4. 快捷方式 ──────────────────────────────────────────────────────────────
Step '创建快捷方式'
$exe = Join-Path $Release 'Zermo.exe'
$shell = New-Object -ComObject WScript.Shell
foreach ($link in @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Zermo.lnk'),
    (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Zermo.lnk'))) {
  $s = $shell.CreateShortcut($link)
  $s.TargetPath = $exe
  $s.WorkingDirectory = $Release
  $s.Description = 'Zermo'
  $s.IconLocation = "$exe,0"
  $s.Save()
}

# ── 5. magpie 自动发现桥接 ──────────────────────────────────────────────────
Step '注册 Hermes 给 magpie 自动发现'
# magpie discovers Hermes at %LOCALAPPDATA%\hermes\config.yaml and expects
# hermes.exe beside it in bin/. Keep the real Zermo home authoritative: this
# is a small discovery bridge, not a second data store. Refresh it on every
# install so a fresh clone works without a custom launcher or PATH edit.
$bridge = Join-Path $env:LOCALAPPDATA 'hermes'
$bridgeBin = Join-Path $bridge 'bin'
New-Item -ItemType Directory -Force -Path $bridgeBin | Out-Null

$liveConfig = Join-Path $Data 'home\config.yaml'
if (Test-Path -LiteralPath $liveConfig) {
  Copy-Item -LiteralPath $liveConfig -Destination (Join-Path $bridge 'config.yaml') -Force
}

# The runtime home carries launchers hard-coded to the installed Python/agent
# payload. Copying those avoids leaking one machine's paths into source (and
# avoids a PATH edit), while still giving magpie a runnable hermes.exe.
$runtimeBin = Join-Path $Data 'home' | Join-Path -ChildPath 'bin'
foreach ($name in @('hermes.exe', 'hermes-acp.exe')) {
  $source = Join-Path $runtimeBin $name
  if (Test-Path -LiteralPath $source) {
    Copy-Item -LiteralPath $source -Destination (Join-Path $bridgeBin $name) -Force
  }
}

Step '完成'
Write-Host "应用：$exe"
Write-Host "数据：$Data\home（第一次打开时从种子建好）"
Write-Host '双击桌面上的 Zermo 打开，第一次进去在设置里填上自己的模型。'
if (-not $NoPause) { Read-Host '按回车关闭' }
