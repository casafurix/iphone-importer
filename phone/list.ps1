param([Parameter(Mandatory)][string]$JobFile)
# Lists files in the month folders between first_month and last_month (YYYYMM). Read only.
. (Join-Path $PSScriptRoot 'common.ps1')
try {
  $job = Get-Content -LiteralPath $JobFile -Raw -Encoding utf8 | ConvertFrom-Json
  $st = Get-Storage (New-Object -ComObject Shell.Application)
  if (-not $st) { exit 0 }
  $all = @($st.Items())
  if ($all.Count -eq 0) { Send @{event = 'locked' }; exit 0 }
  # Folders not named like a month are listed too, so nothing is silently missed.
  $folders = @($all | Where-Object { $_.Name -notmatch '^(\d{6})(_|$)' -or ($Matches[1] -ge $job.first_month -and $Matches[1] -le $job.last_month) })
  Send @{event = 'storage'; folders = $folders.Count }
  foreach ($f in $folders) {
    Send @{event = 'folder'; name = [string]$f.Name }
    foreach ($i in $f.GetFolder.Items()) {
      $m = $i.ExtendedProperty('System.DateModified'); $c = $i.ExtendedProperty('System.DateCreated')
      # The phone's dates are UTC although marked Unspecified; server.py converts them.
      Send @{event = 'file'; folder = [string]$f.Name; name = (Get-ItemName $i); size = [int64]$i.ExtendedProperty('System.Size')
        modified = $(if ($m) { ([datetime]$m).ToString('s') } else { '' }); created = $(if ($c) { ([datetime]$c).ToString('s') } else { '' }) }
    }
  }
  Send @{event = 'done' }
} catch { Send @{event = 'error'; message = "$($_.Exception.Message)" }; exit 1 }
