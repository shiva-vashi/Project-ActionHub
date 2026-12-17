<#
.SYNOPSIS
Starts the web UI (default: server.host and server.web_port from the config), and a worker beside it so the runs it
queues get run. Ctrl+C stops both; -NoWorker starts the web UI alone.

.EXAMPLE
.\scripts\start-web.ps1 -Environment prod

.EXAMPLE
.\scripts\start-web.ps1 -NoWorker
#>
[CmdletBinding()]
param(
    [ValidateSet('dev', 'stage', 'prod')]
    [string] $Environment = 'dev',

    # Config folder (default: APP_CONFIG_DIR, else <repo>\configs)
    [string] $ConfigDir,

    # Address to listen on (default: server.host)
    [string] $ListenHost,

    # Port (default: server.web_port)
    [ValidateRange(1, 65535)]
    [int] $Port,

    # Don't start a worker (one already runs, for example as a scheduled task)
    [switch] $NoWorker
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

# Seconds the worker gets to stop by itself (it gets the same Ctrl+C) once the web UI has stopped.
$WorkerStopSeconds = 10

$arguments = @('web')
if ($ListenHost) { $arguments += @('--host', $ListenHost) }
if ($Port) { $arguments += @('--port', "$Port") }

$worker = $null
if (-not $NoWorker) {
    $worker = Start-AppProcess -Environment $Environment -ConfigDir $ConfigDir -Arguments @('worker')
}
try {
    Invoke-App -Environment $Environment -ConfigDir $ConfigDir -Arguments $arguments
}
finally {
    if ($worker -and -not $worker.HasExited) {
        if (-not $worker.WaitForExit($WorkerStopSeconds * 1000)) { Stop-AppProcess -Process $worker -Command 'worker' }
    }
}
