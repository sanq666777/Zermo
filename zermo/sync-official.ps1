<#
  Zermo 一键同步官方：把官方 Hermes Agent（NousResearch/hermes-agent）的新提交融合进来，
  不覆盖 Zermo 自己的改动。

  用法：
    powershell -ExecutionPolicy Bypass -File <根目录>\app\zermo\sync-official.ps1          只合并
    powershell -ExecutionPolicy Bypass -File <根目录>\app\zermo\sync-official.ps1 -Build   合并后直接构建并装好
    再加 -Relaunch：装好后重新打开 Zermo（设置 → 关于 → 官方更新 里点“更新”就是这样跑的）

  步骤（和 CLAUDE.md「同步官方上游」一致）：
    1. 只读拉取官方 main 到 refs/upstream-check/main，不加远程、不推送任何东西。
    2. 从 zero/main 开一个单独分支 upstream/sync-<日期>，在那里合并。
    3. 冲突先交给 git rerere：以前解决过的同一处冲突自动按上次的解法处理，所以越同步越快。
       README.md 这类我们改写过的说明文件按我们的版本保留。
    4. 还剩冲突就停下，列出文件，zero/main 原样不动，交给 AI 或人去解决后再运行一次。
    5. 没有冲突就做语法检查，通过后快进并回 zero/main；带 -Build 时接着构建安装。

  不运行 hermes update，不自动推送到 GitHub（推送前要先扫敏感信息）。
#>
[CmdletBinding()]
param(
  [switch]$Build,
  [switch]$Relaunch,
  [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$App = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Official = 'https://github.com/NousResearch/hermes-agent.git'
$CheckRef = 'refs/upstream-check/main'
$Main = 'zero/main'

function Step([string]$Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }
function Done([int]$Code, [string]$Text, [string]$Color = 'Green') {
  Write-Host ''
  Write-Host $Text -ForegroundColor $Color
  if (-not $NoPause) { Read-Host '按回车关闭' | Out-Null }
  exit $Code
}
function Invoke-Git { & git -C $App @args; if ($LASTEXITCODE -ne 0) { throw "git $($args -join ' ') 失败（$LASTEXITCODE）" } }

Step '检查源码状态'
$branch = (& git -C $App rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne $Main) { Done 1 "当前在分支 $branch，请先切回 $Main 再同步。" 'Red' }
$dirty = & git -C $App status --porcelain --untracked-files=no
if ($dirty) { Done 1 "有未提交的修改，先提交再同步：`n$dirty" 'Red' }

# rerere 记住每一处冲突的解法，下次同样的冲突自动套用；大合并里改名多，放宽改名检测上限。
Invoke-Git config rerere.enabled true
Invoke-Git config rerere.autoupdate true
Invoke-Git config merge.renameLimit 30000
Invoke-Git config merge.ours.driver true
# 只写本机的 .git/info/attributes，不改官方的 .gitattributes：我们改写过的说明文件合并时保留我们的版本。
$attr = Join-Path $App '.git\info\attributes'
New-Item -ItemType Directory -Force -Path (Split-Path $attr) | Out-Null
$keep = @('README.md merge=ours', 'CLAUDE.md merge=ours')
$have = if (Test-Path $attr) { Get-Content -LiteralPath $attr } else { @() }
$missing = $keep | Where-Object { $have -notcontains $_ }
if ($missing) { Add-Content -LiteralPath $attr -Value $missing -Encoding ASCII }

Step '只读拉取官方 main'
Invoke-Git fetch --no-tags $Official "+main:$CheckRef"
# 浅克隆的仓库拉官方时，历史可能在新提交中间被截断；那样合并虽然能做，推到 GitHub 时会因为
# 缺对象被拒（index-pack failed）。截断点落在这次要合的范围里，就往回补历史，直到补齐为止。
$shallowFile = Join-Path $App '.git\shallow'
for ($i = 0; $i -lt 6 -and (Test-Path $shallowFile); $i++) {
  $cut = @(Get-Content -LiteralPath $shallowFile)
  $range = @(& git -C $App rev-list "$Main..$CheckRef")
  if (-not ($cut | Where-Object { $range -contains $_ })) { break }
  Write-Host '历史在新提交中间被截断，往回补 3000 个提交……'
  Invoke-Git fetch --no-tags --deepen=3000 $Official "+main:$CheckRef"
}
$officialSha = (& git -C $App rev-parse $CheckRef).Trim()
$count = [int](& git -C $App rev-list --count "$Main..$CheckRef")
Write-Host "官方最新：$($officialSha.Substring(0, 10))，有 $count 个新提交还没合进来。"
if ($count -eq 0) { Done 0 '已经和官方同步，不需要合并。' }

$name = "upstream/sync-$(Get-Date -Format 'yyyyMMdd')"
& git -C $App show-ref --verify --quiet "refs/heads/$name"
if ($LASTEXITCODE -eq 0) { $name = "upstream/sync-$(Get-Date -Format 'yyyyMMdd-HHmm')" }

Step "在单独分支 $name 上合并"
Invoke-Git switch -c $name
$message = "merge: 同步官方 hermes-agent main（$($officialSha.Substring(0, 10))，$count 个提交），保留 Zermo 的改动"
& git -C $App merge --no-ff --no-edit -m $message $CheckRef
if ($LASTEXITCODE -ne 0) {
  $left = @(& git -C $App diff --name-only --diff-filter=U)
  if ($left.Count -gt 0) {
    Write-Host "rerere 自动处理后，还剩 $($left.Count) 个文件有冲突：" -ForegroundColor Yellow
    $left | ForEach-Object { Write-Host "  $_" }
    Done 2 ("合并停在分支 $name，$Main 没有动。`n" +
      "解决原则：官方的新结构和修复全部收下，Zermo 的行为保留。解决完 git add、git commit，`n" +
      "再切回 $Main 重新运行本脚本（或 git merge --ff-only $name）。") 'Yellow'
  }
  Invoke-Git commit --no-edit
}

Step '语法检查'
$changedPy = @(& git -C $App diff --name-only --diff-filter=AM "$Main..$name" -- '*.py')
$python = $null
foreach ($candidate in @($env:HERMES_PYTHON, 'py', 'python')) {
  if (-not $candidate) { continue }
  $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
  if ($cmd -and $cmd.Source -notlike '*\WindowsApps\*') { $python = $cmd.Source; break }
}
if ($python -and $changedPy.Count -gt 0) {
  $list = Join-Path $env:TEMP 'zermo-sync-py.txt'
  $changedPy | ForEach-Object { Join-Path $App $_ } | Where-Object { Test-Path $_ } | Set-Content -LiteralPath $list -Encoding UTF8
  $check = 'import sys,py_compile; bad=[]' + "`n" +
    'for f in open(sys.argv[1],encoding="utf-8-sig").read().split():' + "`n" +
    '    try: py_compile.compile(f, doraise=True, cfile=None)' + "`n" +
    '    except py_compile.PyCompileError as e: bad.append(str(e))' + "`n" +
    'print("\n".join(bad)); sys.exit(1 if bad else 0)'
  & $python -c $check $list
  if ($LASTEXITCODE -ne 0) {
    Invoke-Git switch $Main
    Done 3 "合并后的 Python 有语法错误，$Main 没有动，合并结果留在分支 $name。" 'Red'
  }
  Write-Host "检查了 $($changedPy.Count) 个改动的 Python 文件，没有语法错误。"
}

Step "并回 $Main"
Invoke-Git switch $Main
Invoke-Git merge --ff-only $name
Write-Host "$Main 已更新到 $((& git -C $App rev-parse --short HEAD).Trim())。"

if ($Build) {
  Step '构建并安装'
  & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'setup.ps1') -NoPause
  if ($LASTEXITCODE -ne 0) { Done 4 "合并已完成，但构建失败（$LASTEXITCODE），上面有原因。" 'Red' }
  if ($Relaunch) {
    # 从设置里点“更新”时，安装那一步会关掉 Zermo；装好后替主人重新打开。
    $exe = Join-Path (Split-Path -Parent $App) 'release\Zermo.exe'
    if (Test-Path -LiteralPath $exe) { Start-Process -FilePath $exe -WorkingDirectory (Split-Path -Parent $exe) }
  }
}

Done 0 "同步完成：合进 $count 个官方提交。还没推送到 GitHub，推送前先扫一遍敏感信息。"
