param([string]$JobFile)
. (Join-Path $PSScriptRoot 'common.ps1')
try {
  $st = Get-Storage (New-Object -ComObject Shell.Application)
  if (-not $st) { exit 0 }
  if (@($st.Items()).Count -eq 0) { Send @{event = 'locked' } } else { Send @{event = 'ready' } }
} catch { Send @{event = 'error'; message = "$($_.Exception.Message)" }; exit 1 }
