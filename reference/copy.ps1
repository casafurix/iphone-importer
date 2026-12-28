param($dir, $dest)
# Copy only: reads from the phone, never deletes or moves there. Resumable; checks size of each file.
$log = "$dir\copy.log"
function Log($m) { [IO.File]::AppendAllText($log, "$(Get-Date -f HH:mm:ss) $m`n") }
$want = Import-Csv "$dir\tocopy.csv"
$sh = New-Object -ComObject Shell.Application
$ip = $sh.NameSpace(17).Items() | Where-Object { $_.Name -eq 'Apple iPhone' }
$st = @($ip.GetFolder.Items())[0].GetFolder
foreach ($g in ($want | Group-Object Folder)) {
  $src = ($st.Items() | Where-Object { $_.Name -eq $g.Name }).GetFolder
  $out = Join-Path $dest $g.Name; New-Item -ItemType Directory -Force $out | Out-Null
  $target = $sh.NameSpace($out)
  $sizes = @{}; foreach ($r in $g.Group) { $sizes[$r.Name] = [int64]$r.Size }
  foreach ($i in $src.Items()) {
    $n = $i.Name; if (-not $sizes.ContainsKey($n)) { continue }
    $p = Join-Path $out $n
    if ((Test-Path -LiteralPath $p) -and (Get-Item -LiteralPath $p).Length -eq $sizes[$n]) { continue }
    $target.CopyHere($i, 4 + 16 + 512 + 1024)
    $sw = [Diagnostics.Stopwatch]::StartNew(); $limit = 60 + $sizes[$n] / 2MB; $ok = $false
    while ($sw.Elapsed.TotalSeconds -lt $limit) {
      if ((Test-Path -LiteralPath $p) -and (Get-Item -LiteralPath $p).Length -eq $sizes[$n]) { $ok = $true; break }
      Start-Sleep -Milliseconds 50
    }
    if ($ok) { Log "OK $($g.Name)/$n" } else { Log "FAIL $($g.Name)/$n expected $($sizes[$n])" }
  }
}
Log 'done'
