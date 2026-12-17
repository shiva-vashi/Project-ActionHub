# Shared by the start-*.ps1 scripts (dot-source it): runs the app from the repository root with uv.

$RepoRoot = Split-Path -Parent $PSScriptRoot
$AppModule = 'project_action_hub'

function Get-UvPath {
    $uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $uv) { throw 'uv not found on PATH: install it (https://docs.astral.sh/uv/) or add it to PATH.' }
    return $uv.Source
}

function Start-AppProcess {
    <#
    .SYNOPSIS
    Starts `python -m <app> <Arguments>` in the repository, in this console, with APP_ENV (and APP_CONFIG_DIR) set,
    and returns its process without waiting. It shares the console, so Ctrl+C reaches it too. The caller's variables
    are restored.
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
    try {
        return Start-Process -FilePath $uv -ArgumentList (@('run', '--no-sync', 'python', '-m', $AppModule) + $Arguments) `
            -WorkingDirectory $RepoRoot -NoNewWindow -PassThru
    }
    finally {
        $env:APP_ENV = $saved.APP_ENV
        $env:APP_CONFIG_DIR = $saved.APP_CONFIG_DIR
    }
}

function Stop-AppProcess {
    <#
    .SYNOPSIS
    Kills a process Start-AppProcess started, and its descendants whose command line is the same app command: the
    Python processes uv started. Other descendants (such as the runs a worker started) are left to finish.
    #>
    param(
        [Parameter(Mandatory)] [System.Diagnostics.Process] $Process,
        [Parameter(Mandatory)] [string] $Command  # e.g. 'worker'
    )
    $all = @(Get-CimInstance Win32_Process)
    $pattern = "-m\s+$AppModule\s+$Command(\s|`"|$)"
    $ids = [System.Collections.Generic.List[int]]::new()
    $ids.Add($Process.Id)
    for ($i = 0; $i -lt $ids.Count; $i++) {
        foreach ($child in $all | Where-Object { $_.ParentProcessId -eq $ids[$i] -and $_.CommandLine -match $pattern }) {
            $ids.Add([int]$child.ProcessId)
        }
    }
    foreach ($id in $ids) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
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
