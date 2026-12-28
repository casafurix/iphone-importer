param([Parameter(Mandatory)][string]$JobFile)
# Copy only: reads from the phone, never deletes or moves there. Copies into the local staging folder
# <staging>\<phone folder>\<name> and checks the size of each file.
. (Join-Path $PSScriptRoot 'common.ps1')

# True once the local file has the expected size and the shell has closed it.
function Test-Complete([string]$p, [int64]$size) {
  if (-not (Test-Path -LiteralPath $p)) { return $false }
  if ((Get-Item -LiteralPath $p -Force).Length -ne $size) { return $false }
  try { [IO.File]::Open($p, 'Open', 'Read', 'None').Close(); return $true } catch { return $false }
}

try {
  $job = Get-Content -LiteralPath $JobFile -Raw -Encoding utf8 | ConvertFrom-Json
  $sh = New-Object -ComObject Shell.Application
  $st = Get-Storage $sh
  if (-not $st) { exit 0 }
  $all = @($st.Items())
  if ($all.Count -eq 0) { Send @{event = 'locked' }; exit 0 }
  Send @{event = 'storage' }
  $bad = 0   # failures in a row; several means the phone is gone
  foreach ($g in ($job.files | Group-Object folder)) {
    $want = @{}; foreach ($r in $g.Group) { $want[[string]$r.name] = [int64]$r.size }
    $src = $all | Where-Object { $_.Name -eq $g.Name } | Select-Object -First 1
    $out = [string](Join-Path $job.staging $g.Name)
    [void][IO.Directory]::CreateDirectory($out)
    $target = $sh.NameSpace($out)
    if (-not $target) { throw "Windows cannot open the staging folder $out" }
    $seen = 0
    $items = if ($src) { $src.GetFolder.Items() } else { @() }
    foreach ($i in $items) {
      if ((++$seen % 25) -eq 0) { Send @{event = 'tick' } }
      $n = Get-ItemName $i
      if (-not $want.ContainsKey($n)) { continue }
      $size = $want[$n]; $want.Remove($n)
      $p = Join-Path $out $n
      if (-not (Test-Complete $p $size)) {
        # A half-copied LOCAL file from an earlier run would make Windows ask to replace it.
        if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force }
        Send @{event = 'start'; folder = $g.Name; name = $n; size = $size }
        $target.CopyHere($i, 4 + 16 + 512 + 1024)
        $sw = [Diagnostics.Stopwatch]::StartNew(); $limit = 60 + $size / 2MB; $ok = $false; $last = 0
        while ($sw.Elapsed.TotalSeconds -lt $limit) {
          if (Test-Complete $p $size) { $ok = $true; break }
          if ($sw.Elapsed.TotalSeconds - $last -ge 1) {
            $last = $sw.Elapsed.TotalSeconds
            $have = if (Test-Path -LiteralPath $p) { (Get-Item -LiteralPath $p -Force).Length } else { 0 }
            Send @{event = 'progress'; bytes = [int64]$have }
          }
          Start-Sleep -Milliseconds 50
        }
        if (-not $ok) {
          Send @{event = 'fail'; folder = $g.Name; name = $n; reason = 'copy did not finish in time' }
          if (++$bad -ge 3) { Send @{event = 'lost' }; exit 0 }
          continue
        }
      }
      $bad = 0
      Send @{event = 'ok'; folder = $g.Name; name = $n }
    }
    foreach ($n in @($want.Keys)) { Send @{event = 'fail'; folder = $g.Name; name = $n; reason = 'not found on the phone' } }
  }
  Send @{event = 'done' }
} catch { Send @{event = 'error'; message = "$($_.Exception.Message)" }; exit 1 }
