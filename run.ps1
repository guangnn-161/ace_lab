$ErrorActionPreference = 'Stop'

$LabRoot = $PSScriptRoot
$WorkspaceRoot = Split-Path -Parent $LabRoot
$FrontendDir = Join-Path $LabRoot 'frontend'
$FrontendDist = Join-Path $FrontendDir 'dist\index.html'

$Candidates = @(
    (Join-Path $LabRoot '.venv\Scripts\python.exe'),
    (Join-Path $WorkspaceRoot '.venv\Scripts\python.exe')
)
$PythonExe = $Candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $PythonExe) {
    $Cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($Cmd) { $PythonExe = $Cmd.Source }
}
if (-not $PythonExe) {
    Write-Error 'Python 3.12+ not found. Create a virtual environment in .venv and run: pip install -e ./backend'
    exit 1
}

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

    Write-Host "Starting ACE Lab API + UI at http://127.0.0.1:8788 (ACE_LAB_HOME=$env:ACE_LAB_HOME)" -ForegroundColor Green
    Push-Location -LiteralPath (Join-Path $LabRoot 'backend')
    try {
        & $PythonExe -m ace_lab serve --host 127.0.0.1 --port 8788
        exit $LASTEXITCODE
    } finally { Pop-Location }
} finally {
    $env:ACE_LAB_HOME = $PreviousHome
}
