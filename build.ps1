# Builds dist\iPhone Importer.exe. Needs Python 3.12 and internet the first time.
$ErrorActionPreference = 'Stop'; Set-Location -LiteralPath $PSScriptRoot
$py = '.buildenv\Scripts\python.exe'
if (-not (Test-Path $py)) { python -m venv .buildenv; & $py -m pip install -q pywebview pyinstaller pillow }
& $py -m PyInstaller --noconfirm --clean --onefile --windowed --name 'iPhone Importer' --icon app.ico `
  --add-data 'web;web' --add-data 'phone;phone' --add-data 'tool;tool' --add-data 'app.ico;.' `
  --hidden-import zlib --hidden-import struct --log-level WARN desktop.py
if ($LASTEXITCODE) { throw "Build failed ($LASTEXITCODE)" }
