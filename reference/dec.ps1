param($dir, $name)
$sh = New-Object -ComObject Shell.Application
$ip = $sh.NameSpace(17).Items() | Where-Object { $_.Name -eq 'Apple iPhone' }
$st = @($ip.GetFolder.Items())[0].GetFolder
$f = $st.Items() | Where-Object { $_.Name -eq $name }
$w = [IO.StreamWriter]::new("$dir\dec_$name.tsv"); $w.AutoFlush = $true
foreach ($i in $f.GetFolder.Items()) {
  $m = $i.ExtendedProperty('System.DateModified'); $c = $i.ExtendedProperty('System.DateCreated')
  $ms = if ($m) { ([datetime]$m).ToString('s') + ' ' + ([datetime]$m).Kind }; $cs = if ($c) { ([datetime]$c).ToString('s') + ' ' + ([datetime]$c).Kind }
  $w.WriteLine("$name`t$($i.Name)`t$($i.ExtendedProperty('System.Size'))`t$ms`t$cs")
}
$w.WriteLine('#done'); $w.Close()
