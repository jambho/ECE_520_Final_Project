# Latency data collection.
# Runs s13_latency_run 3x per mode in alternating order (PS, PL, PL, PS, PS, PL)
# with a warm-up each time, writing results/s13_latency_run_<mode>_run<K>.csv.
# Keep the PC idle while this runs.
#
#   powershell -ExecutionPolicy Bypass -File run_latency.ps1

param(
    [int]$Warmup = 500,
    [int]$TimeoutMs = 200,
    [string]$Stream = 's13_latency_run',
    [string]$BoardIp = '192.168.1.10',
    [string]$HostIp = '192.168.1.100',
    [string]$ResultsDir = ''
)

Set-Location $PSScriptRoot
if (-not $ResultsDir) { $ResultsDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'results' }
$order = @(
    @('ps', 1), @('pl', 1),
    @('pl', 2), @('ps', 2),
    @('ps', 3), @('pl', 3)
)

$failed = @()
foreach ($r in $order) {
    $mode = $r[0]; $run = $r[1]
    python exchange_sim.py --stream $Stream --mode $mode --warmup $Warmup --run $run --timeout-ms $TimeoutMs `
        --board-ip $BoardIp --host-ip $HostIp --results-dir $ResultsDir
    if ($LASTEXITCODE -ne 0) { $failed += "$mode run$run" }
}

Write-Host ''
if ($failed.Count -gt 0) {
    Write-Host "==== $($failed.Count) run(s) had problems: $($failed -join ', ') ===="
    exit 1
}
Write-Host '==== all 6 latency runs passed; next: python analyze.py ===='
exit 0
