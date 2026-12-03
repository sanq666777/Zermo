# Tests for install.ps1's TaskBar pin migration (#startup-flash fix).
#
# Run from a PowerShell prompt:
#
#   pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/tests/test-install-ps1-taskbar-pin.ps1
#
# A Hermes*.lnk pinned to the TaskBar by an earlier install targets
# start.bat (the CLI fallback). Every click spawns a console window that
# flashes on launch — the startup flash the owner saw. New-DesktopShortcuts
# must migrate those pins to the exe in place, and leave pins already on the
# exe alone (the owner's own pin is migrated by hand).
#
# HOW THIS RUNS THE CODE: by dot-sourcing install.ps1 (its documented test
# entry: definitions enter the caller's session, the install never runs) and
# invoking New-DesktopShortcuts against a fake TaskBar directory. WScript.Shell
# shortcuts are real .lnk files written to a temp dir, so TargetPath reads back
# exactly what the function wrote. Nothing parses install.ps1's source.

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
. (Join-Path $repoRoot "scripts/install.ps1")

$failures = 0

function Assert-Equal($expected, $actual, $label) {
    if ($expected -eq $actual) {
        Write-Host "  ok   $label"
    } else {
        $script:failures++
        Write-Host "  FAIL $label : expected '$expected', got '$actual'"
    }
}

function New-FakeDirs {
    # All three writable locations the function touches (Start Menu, Desktop,
    # TaskBar pin) live under one fake APPDATA/Programs/Desktop root so the test
    # never writes a real shortcut.
    param([string]$TargetBat)
    $root = Join-Path ([System.IO.Path]::GetTempPath()) ("hermes-test-dirs-" + [Guid]::NewGuid().ToString('N'))
    $programs = Join-Path $root 'Programs'
    $desktop = Join-Path $root 'Desktop'
    $taskbar = Join-Path $root 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'
    foreach ($d in @($programs, $desktop, $taskbar)) {
        New-Item -ItemType Directory -Force -Path $d | Out-Null
    }
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut((Join-Path $taskbar 'Hermes.lnk'))
    $sc.TargetPath = $TargetBat
    $sc.WorkingDirectory = $taskbar
    $sc.IconLocation = "$TargetBat,0"
    $sc.Save()
    return @{ Root = $root; Programs = $programs; Desktop = $desktop; TaskBar = $taskbar }
}

function Get-PinTarget($dirs) {
    $shell = New-Object -ComObject WScript.Shell
    return $shell.CreateShortcut((Join-Path $dirs.TaskBar 'Hermes.lnk')).TargetPath
}

function Get-LnkTarget($lnk) {
    $shell = New-Object -ComObject WScript.Shell
    return $shell.CreateShortcut($lnk).TargetPath
}

# APPDATA is read live by New-DesktopShortcuts; point it at the fake TaskBar root.
$exe = Join-Path ([System.IO.Path]::GetTempPath()) ("hermes-test-exe-" + [Guid]::NewGuid().ToString('N') + '.exe')
New-Item -ItemType File -Force -Path $exe | Out-Null

try {
    # 1. A start.bat pin is migrated to the exe; Start-Menu and Desktop
    #    shortcuts land in the temp dirs, never the real ones.
    $bat = Join-Path ([System.IO.Path]::GetTempPath()) 'start.bat'
    New-Item -ItemType File -Force -Path $bat | Out-Null
    $dirs = New-FakeDirs $bat
    $env:APPDATA = $dirs.Root
    New-DesktopShortcuts -TargetExe $exe -ProgramsDir $dirs.Programs -DesktopDir $dirs.Desktop
    Assert-Equal $exe (Get-PinTarget $dirs) 'start.bat pin migrated to the exe'
    Assert-Equal $exe (Get-LnkTarget (Join-Path $dirs.Programs 'Hermes.lnk')) 'start menu shortcut in temp dir'
    Assert-Equal $exe (Get-LnkTarget (Join-Path $dirs.Desktop 'Hermes.lnk')) 'desktop shortcut in temp dir'

    # 2. A pin already on the exe is left alone.
    $dirs = New-FakeDirs $exe
    $env:APPDATA = $dirs.Root
    New-DesktopShortcuts -TargetExe $exe -ProgramsDir $dirs.Programs -DesktopDir $dirs.Desktop
    Assert-Equal $exe (Get-PinTarget $dirs) 'exe pin untouched'
} finally {
    Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $bat -Force -ErrorAction SilentlyContinue
    Get-ChildItem ([System.IO.Path]::GetTempPath()) -Filter 'hermes-test-dirs-*' -Directory -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

if ($failures) {
    Write-Host "`n$failures taskbar-pin test(s) FAILED"
    exit 1
}
Write-Host "`nAll taskbar-pin tests passed"
