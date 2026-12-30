$ErrorActionPreference = 'Stop'

$LabRoot = $PSScriptRoot
$FrontendDir = Join-Path $LabRoot 'frontend'
$FrontendDist = Join-Path $FrontendDir 'dist\index.html'
$DesktopDir = Join-Path $LabRoot 'desktop'
$DesktopMain = Join-Path $DesktopDir 'dist\main.js'
$ElectronExe = Join-Path $DesktopDir 'node_modules\electron\dist\electron.exe'

$PreviousHome = $env:ACE_LAB_HOME
try {
    if (-not $env:ACE_LAB_HOME) {
        $env:ACE_LAB_HOME = Join-Path $LabRoot '.ace-lab'
    }
    New-Item -ItemType Directory -Force -Path $env:ACE_LAB_HOME | Out-Null

    if (-not (Test-Path -LiteralPath $FrontendDist)) {
        Write-Host 'Building ACE Lab frontend...' -ForegroundColor Yellow
        Push-Location $FrontendDir
        try {
            npm run build
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        } finally {
            Pop-Location
        }
    }

    if (-not (Test-Path -LiteralPath $DesktopMain)) {
        Write-Host 'Building ACE Lab Electron shell...' -ForegroundColor Yellow
        Push-Location $DesktopDir
        try {
            npm run build
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        } finally {
            Pop-Location
        }
    }

    if (-not (Test-Path -LiteralPath $ElectronExe)) {
        Write-Error "Electron executable not found at $ElectronExe. Run 'npm install' in ace_lab/desktop."
        exit 1
    }

    Write-Host "Launching ACE Lab Desktop (ACE_LAB_HOME=$env:ACE_LAB_HOME)..." -ForegroundColor Green
    & $ElectronExe $DesktopMain
    exit $LASTEXITCODE
} finally {
    $env:ACE_LAB_HOME = $PreviousHome
}
