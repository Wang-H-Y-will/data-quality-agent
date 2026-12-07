param(
    [ValidateSet('Start','Stop','Status')]
    [string]$Action = 'Status'
)

$ErrorActionPreference = 'Stop'
$runtime = Join-Path (Split-Path -Parent $PSScriptRoot) '.runtime'
$data = Join-Path $runtime 'postgres-data'
$pgCtl = Join-Path $runtime 'postgres-bin\bin\pg_ctl.exe'
$log = Join-Path $runtime 'postgres.log'

if (-not (Test-Path -LiteralPath $pgCtl -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $data 'PG_VERSION') -PathType Leaf)) {
    throw 'The local PostgreSQL runtime or its data directory is missing.'
}

if ($Action -eq 'Status') {
    & $pgCtl -D $data status
    exit $LASTEXITCODE
}

& $pgCtl -D $data status | Out-Null
$status = $LASTEXITCODE
if ($status -notin @(0,3)) { throw "Could not check database status (exit $status)." }

if ($Action -eq 'Stop') {
    if ($status -eq 0) {
        & $pgCtl -D $data -m fast -w -t 30 stop
        if ($LASTEXITCODE -ne 0) { throw "Database shutdown failed. See $log." }
    }
    return
}
if ($status -eq 0) { return }

$arguments = @('-D', ('"' + $data + '"'), '-l', ('"' + $log + '"'), '-w', '-t', '30', 'start')
$controller = Start-Process -FilePath $pgCtl -ArgumentList $arguments -WindowStyle Hidden -PassThru
if (-not $controller.WaitForExit(40000) -or $controller.ExitCode -ne 0) {
    throw "Database startup failed. See $log."
}
