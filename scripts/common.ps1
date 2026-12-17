# Shared by the start-*.ps1 scripts (dot-source it): runs the app from the repository root with uv.

$RepoRoot = Split-Path -Parent $PSScriptRoot
$AppModule = 'project_action_hub'

function Get-UvPath {
    $uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $uv) { throw 'uv not found on PATH: install it (https://docs.astral.sh/uv/) or add it to PATH.' }
    return $uv.Source
}

function Invoke-App {
    <#
    .SYNOPSIS
    Runs `python -m <app> <Arguments>` in the repository with APP_ENV (and APP_CONFIG_DIR) set, then exits the
    calling script with the app's exit code. The caller's folder and variables are restored first.
    #>
    param(
        [Parameter(Mandatory)] [string] $Environment,
        [string] $ConfigDir,
        [Parameter(Mandatory)] [string[]] $Arguments
    )
    $uv = Get-UvPath
    $saved = @{ APP_ENV = $env:APP_ENV; APP_CONFIG_DIR = $env:APP_CONFIG_DIR }
    $env:APP_ENV = $Environment
    if ($ConfigDir) { $env:APP_CONFIG_DIR = (Resolve-Path $ConfigDir).Path }
    Push-Location $RepoRoot
    try {
        & $uv run --no-sync python -m $AppModule @Arguments
        $code = $LASTEXITCODE
    }
    finally {
        Pop-Location
        $env:APP_ENV = $saved.APP_ENV
        $env:APP_CONFIG_DIR = $saved.APP_CONFIG_DIR
    }
    exit $code
}
