# Builds Phoenix for Windows on this PC. Run from the repository folder:
#   powershell -ExecutionPolicy Bypass -File desktop\build.ps1
# Needs Python 3.13 and Node.js. With Inno Setup 6 installed it also makes Phoenix-Setup.exe.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Run { $exe, $rest = $args; & $exe @rest; if ($LASTEXITCODE -ne 0) { throw "Failed: $args" } }

if (-not (Get-Command py -ErrorAction SilentlyContinue)) { throw "Install Python first: winget install Python.Python.3.13" }
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw "Install Node.js first: winget install OpenJS.NodeJS.LTS" }

Run py -3.13 -m venv .venv
$python = ".venv\Scripts\python.exe"
Run $python -m pip install -q -r requirements.txt pyinstaller
Run npm ci --omit=dev --prefix connector

Run $python -m PyInstaller --noconfirm --name Phoenix --console --paths . --add-data "app/templates;app/templates" --add-data "app/static;app/static" --collect-data tzdata --collect-submodules uvicorn --exclude-module psycopg desktop/launcher.py
New-Item -ItemType Directory -Force dist\Phoenix\node, dist\Phoenix\connector | Out-Null
Copy-Item (Get-Command node).Source dist\Phoenix\node\node.exe
Copy-Item connector\*.js, connector\package.json dist\Phoenix\connector
Copy-Item connector\node_modules dist\Phoenix\connector -Recurse -Force

Run dist\Phoenix\Phoenix.exe --check

$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    Run $iscc desktop\installer.iss
    Write-Host "`nDone. Run dist\Phoenix-Setup.exe to install Phoenix."
} else {
    Write-Host "`nDone. Start dist\Phoenix\Phoenix.exe, or for an installer: winget install JRSoftware.InnoSetup and run this again."
}
