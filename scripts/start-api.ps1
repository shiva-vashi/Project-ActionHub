<#
.SYNOPSIS
Starts the HTTP API (default: server.host and server.api_port from the config).

.EXAMPLE
.\scripts\start-api.ps1 -Environment prod -Port 8080
#>
[CmdletBinding()]
param(
    [ValidateSet('dev', 'stage', 'prod')]
    [string] $Environment = 'dev',

    # Config folder (default: APP_CONFIG_DIR, else <repo>\configs)
    [string] $ConfigDir,

    # Address to listen on (default: server.host)
    [string] $ListenHost,

    # Port (default: server.api_port)
    [ValidateRange(1, 65535)]
    [int] $Port
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

$arguments = @('api')
if ($ListenHost) { $arguments += @('--host', $ListenHost) }
if ($Port) { $arguments += @('--port', "$Port") }
Invoke-App -Environment $Environment -ConfigDir $ConfigDir -Arguments $arguments
