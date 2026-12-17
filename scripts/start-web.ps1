<#
.SYNOPSIS
Starts the web UI (default: server.host and server.web_port from the config).

.EXAMPLE
.\scripts\start-web.ps1 -Environment prod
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
    [int] $Port
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

$arguments = @('web')
if ($ListenHost) { $arguments += @('--host', $ListenHost) }
if ($Port) { $arguments += @('--port', "$Port") }
Invoke-App -Environment $Environment -ConfigDir $ConfigDir -Arguments $arguments
