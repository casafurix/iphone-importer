# Shared by the phone workers. COPY ONLY: nothing here may delete, move or write on the phone.
# Workers talk to server.py with one JSON object per line on stdout.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

function Send($o) { [Console]::Out.WriteLine((ConvertTo-Json $o -Compress)) }

# Returns the phone's storage folder, or reports why not and returns $null.
# If the phone is locked or not trusted this HANGS; server.py times it out and kills the worker.
function Get-Storage($sh) {
  $ip = $sh.NameSpace(17).Items() | Where-Object { $_.Name -eq 'Apple iPhone' -or $_.Name -like '*iPhone*' } | Select-Object -First 1
  if (-not $ip) { Send @{event = 'not_connected' }; return $null }
  Send @{event = 'device' }
  $top = @($ip.GetFolder.Items())
  if ($top.Count -eq 0) { Send @{event = 'locked' }; return $null }
  return $top[0].GetFolder
}

function Get-ItemName($i) {
  $n = $i.Name
  if ($n -notmatch '\.[A-Za-z0-9]{2,5}$') { $full = $i.ExtendedProperty('System.FileName'); if ($full) { $n = $full } }
  return [string]$n
}
