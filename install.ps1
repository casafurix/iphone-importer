# Installs the built app for the current user, with a Start menu shortcut. No admin rights needed.
$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot 'dist\iPhone Importer.exe'; $to = Join-Path $env:LOCALAPPDATA 'Programs\iPhone Importer'; $exe = Join-Path $to 'iPhone Importer.exe'
if (-not (Test-Path -LiteralPath $src)) { throw 'Run build.ps1 first.' }
if (Get-Process 'iPhone Importer' -ErrorAction Ignore | Where-Object Path -eq $exe) { throw 'Close iPhone Importer first.' }
[void][IO.Directory]::CreateDirectory($to)
Copy-Item -LiteralPath $src $exe -Force
$ws = New-Object -ComObject WScript.Shell
foreach ($d in @([Environment]::GetFolderPath('Programs'))) {
  $l = $ws.CreateShortcut((Join-Path $d 'iPhone Importer.lnk')); $l.TargetPath = $exe; $l.WorkingDirectory = $to; $l.Description = 'Copy photos and videos from an iPhone by date'; $l.Save() }
"Installed to $to"; exit 0
