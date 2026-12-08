<#
.SYNOPSIS
    Reproducible Windows build script for Ginger Tracker.
    1. Generates assets\ginger_tracker.ico (pure stdlib, zero external deps)
    2. Runs the unit test suite
    3. Builds dist\GingerTracker\GingerTracker.exe via PyInstaller
    4. Compiles dist\GingerTrackerSetup.exe via Inno Setup 6 (installer.iss)
#>
[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$SkipInstaller,
    [switch]$InstallPyInstaller
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Push-Location $Root

try {
    Write-Host "[1/4] Ensuring multi-resolution application icon..." -ForegroundColor Cyan
    python -m ginger_tracker.icon
    if ($LASTEXITCODE -ne 0) {
        throw "Icon generation failed with exit code $LASTEXITCODE."
    }

    if (-not $SkipTests) {
        Write-Host "[2/4] Running unit test suite..." -ForegroundColor Cyan
        python -m unittest discover -s tests -t .
        if ($LASTEXITCODE -ne 0) {
            throw "Unit tests failed with exit code $LASTEXITCODE."
        }
    } else {
        Write-Host "[2/4] Skipping unit tests (-SkipTests)." -ForegroundColor Yellow
    }

    Write-Host "[3/4] Building dist\GingerTracker\GingerTracker.exe with PyInstaller..." -ForegroundColor Cyan
    $hasPyInstaller = $false
    try {
        python -m PyInstaller --version *> $null
        if ($LASTEXITCODE -eq 0) { $hasPyInstaller = $true }
    } catch {
        $hasPyInstaller = $false
    }

    if (-not $hasPyInstaller) {
        if ($InstallPyInstaller) {
            Write-Host "Installing PyInstaller via pip..." -ForegroundColor Yellow
            python -m pip install --upgrade pyinstaller
            if ($LASTEXITCODE -ne 0) {
                throw "Failed to install PyInstaller via pip."
            }
        } else {
            throw "PyInstaller is not installed. Run 'python -m pip install pyinstaller' (or re-run .\build.ps1 -InstallPyInstaller)."
        }
    }

    foreach ($dir in @("build\GingerTracker", "dist\GingerTracker")) {
        if (Test-Path $dir) {
            Remove-Item -Recurse -Force $dir
        }
    }

    python -m PyInstaller --noconfirm --clean GingerTracker.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE."
    }

    $BuiltExe = Join-Path $Root "dist\GingerTracker\GingerTracker.exe"
    if (-not (Test-Path $BuiltExe)) {
        throw "Expected executable was not produced at $BuiltExe"
    }
    Write-Host "  -> Built $BuiltExe" -ForegroundColor Green

    if (-not $SkipInstaller) {
        Write-Host "[4/4] Compiling dist\GingerTrackerSetup.exe with Inno Setup..." -ForegroundColor Cyan
        $isccPath = $null
        $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($cmd) {
            $isccPath = $cmd.Source
        } else {
            $candidates = @(
                "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
                "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
                "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
            )
            foreach ($c in $candidates) {
                if ($c -and (Test-Path $c)) {
                    $isccPath = $c
                    break
                }
            }
        }

        if (-not $isccPath) {
            Write-Warning "Inno Setup 6 (ISCC.exe) was not found. Install Inno Setup 6 and run 'ISCC.exe installer.iss' to produce dist\GingerTrackerSetup.exe."
        } else {
            & $isccPath (Join-Path $Root "installer.iss")
            if ($LASTEXITCODE -ne 0) {
                throw "Inno Setup compilation failed with exit code $LASTEXITCODE."
            }
            $SetupExe = Join-Path $Root "dist\GingerTrackerSetup.exe"
            if (-not (Test-Path $SetupExe)) {
                throw "Expected installer was not produced at $SetupExe"
            }
            Write-Host "  -> Built $SetupExe" -ForegroundColor Green
        }
    } else {
        Write-Host "[4/4] Skipping Inno Setup installer (-SkipInstaller)." -ForegroundColor Yellow
    }

    Write-Host "Build completed." -ForegroundColor Green
} finally {
    Pop-Location
}
