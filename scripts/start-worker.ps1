<#
.SYNOPSIS
Starts the worker: it runs queued task runs until Ctrl+C.

.EXAMPLE
.\scripts\start-worker.ps1 -Environment prod
#>
[CmdletBinding()]
param(
    [ValidateSet('dev', 'stage', 'prod')]
    [string] $Environment = 'dev',

    # Config folder (default: APP_CONFIG_DIR, else <repo>\configs)
    [string] $ConfigDir
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

Invoke-App -Environment $Environment -ConfigDir $ConfigDir -Arguments @('worker')
