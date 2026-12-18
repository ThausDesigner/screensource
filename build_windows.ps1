param(
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$PyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $PyInstaller)) {
    throw "PyInstaller nao encontrado em $PyInstaller. Instale com: .\.venv\Scripts\pip install pyinstaller"
}

Write-Host "==> [1/3] Compilando ScreenSource.exe (PyInstaller --onedir)..." -ForegroundColor Cyan
& $PyInstaller --noconfirm --clean (Join-Path $Root "screensource.spec")
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller falhou com codigo $LASTEXITCODE"
}

$ExePath = Join-Path $Root "dist\ScreenSource\ScreenSource.exe"
if (-not (Test-Path $ExePath)) {
    throw "Executavel nao encontrado apos build: $ExePath"
}

Write-Host "==> [2/3] Validando executavel empacotado (--self-check)..." -ForegroundColor Cyan
$env:QT_QPA_PLATFORM = "offscreen"
$checkOutput = & $ExePath --self-check 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Falha no --self-check de ScreenSource.exe (exit=$LASTEXITCODE): $checkOutput"
}
if ($checkOutput) {
    Write-Host "    self-check: $checkOutput" -ForegroundColor Green
}

if (-not $SkipInstaller) {
    Write-Host "==> [3/3] Compilando instalador Windows (Inno Setup)..." -ForegroundColor Cyan
    $isccCandidates = @(
        (Get-Command iscc.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    )
    $Iscc = $isccCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $Iscc) {
        throw "ISCC.exe (Inno Setup 6) nao encontrado. Instale via: winget install -e --id JRSoftware.InnoSetup"
    }

    & $Iscc (Join-Path $Root "installer\screensource.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "ISCC.exe falhou com codigo $LASTEXITCODE"
    }
}

Write-Host ""
Write-Host "=== Artefatos gerados ===" -ForegroundColor Green
$exeInfo = Get-Item $ExePath
$dirBytes = (Get-ChildItem (Join-Path $Root "dist\ScreenSource") -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Host ("  App EXE   : {0} ({1:N2} MB; pasta completa: {2:N2} MB)" -f $exeInfo.FullName, ($exeInfo.Length / 1MB), ($dirBytes / 1MB))

$SetupPath = Join-Path $Root "dist\ScreenSource-Setup.exe"
if (Test-Path $SetupPath) {
    $setupInfo = Get-Item $SetupPath
    Write-Host ("  Installer : {0} ({1:N2} MB)" -f $setupInfo.FullName, ($setupInfo.Length / 1MB))
}
