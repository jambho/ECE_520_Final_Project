# Joint Step C: run every stream s01..s12 (s13 is the latency run) in each mode
# and report which runs failed.
#
#   powershell -ExecutionPolicy Bypass -File run_verify.ps1
#   powershell -ExecutionPolicy Bypass -File run_verify.ps1 -Modes ps
#   powershell -ExecutionPolicy Bypass -File run_verify.ps1 -BoardIp 127.0.0.1 -HostIp 127.0.0.1   # fake_board.py

param(
    [string[]]$Modes = @('ps', 'pl'),
    [string]$BoardIp = '192.168.1.10',
    [string]$HostIp = '192.168.1.100',
    [string]$ResultsDir = ''
)

Set-Location $PSScriptRoot
if (-not $ResultsDir) { $ResultsDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'results' }
$streams = Get-ChildItem streams\s*.csv | Where-Object Name -notlike 's13*' | Sort-Object Name
if (-not $streams) { Write-Error 'No streams found. Run: python gen_streams.py'; exit 2 }

$failed = @()
foreach ($f in $streams) {
    foreach ($m in $Modes) {
        python exchange_sim.py --stream $f.FullName --mode $m --board-ip $BoardIp --host-ip $HostIp --results-dir $ResultsDir
        if ($LASTEXITCODE -ne 0) { $failed += "$($f.BaseName) [$m]" }
    }
}

$total = $streams.Count * $Modes.Count
Write-Host ''
Write-Host "==== $($total - $failed.Count)/$total runs passed ===="
if ($failed.Count -gt 0) {
    $failed | ForEach-Object { Write-Host "  FAIL $_" }
    exit 1
}
exit 0
