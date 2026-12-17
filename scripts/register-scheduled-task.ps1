<#
.SYNOPSIS
Registers a Windows Task Scheduler job for the app: run one task on a schedule (`run <task> --now`), or keep the
worker running from logon.

.DESCRIPTION
The job runs `uv run --no-sync python -m project_action_hub --env <Environment> ...` in this repository, as the current
user, only while that user is logged on. To run it whether or not anyone is logged on, open the job in Task
Scheduler afterwards and choose "Run whether user is logged on or not" (Windows asks for the password there).
With `run ... --now` the job's last result is the run's exit code (0 done, 1 failed, 3 busy, 4 cancelled).

Use -WhatIf to see the job without registering it.

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Task word-count -Schedule Daily -At 06:30 -Environment prod -WhatIf

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Task word-count -Schedule Weekly -DaysOfWeek Monday,Thursday -At 07:00

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Worker -Environment prod
#>
[CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Task')]
param(
    # The app's task to run, e.g. word-count
    [Parameter(Mandatory, ParameterSetName = 'Task')]
    [string] $Task,

    # Keep the worker running: start it at logon, restart it if it stops
    [Parameter(Mandatory, ParameterSetName = 'Worker')]
    [switch] $Worker,

    [Parameter(ParameterSetName = 'Task')]
    [ValidateSet('Once', 'Hourly', 'Daily', 'Weekly')]
    [string] $Schedule = 'Daily',

    # Time of day of the first run (Once: date and time)
    [Parameter(ParameterSetName = 'Task')]
    [datetime] $At = '06:00',

    # Weekly only
    [Parameter(ParameterSetName = 'Task')]
    [System.DayOfWeek[]] $DaysOfWeek = @('Monday'),

    # Task inputs, each key=value (passed as -p key=value)
    [Parameter(ParameterSetName = 'Task')]
    [string[]] $Params = @(),

    # Stop a run that takes longer than this
    [Parameter(ParameterSetName = 'Task')]
    [ValidateRange(1, 168)]
    [int] $TimeLimitHours = 12,

    [ValidateSet('dev', 'stage', 'prod')]
    [string] $Environment = 'prod',

    # Job name in Task Scheduler (default: the task's name, or "worker")
    [string] $Name,

    # Task Scheduler folder for the app's jobs
    [string] $TaskPath = '\project-action-hub\',

    # Replace a job of the same name
    [switch] $Force
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

if (-not $Name) { $Name = if ($Worker) { 'worker' } else { $Task } }
$appArguments = @('-m', $AppModule, '--env', $Environment)
if ($Worker) {
    $appArguments += 'worker'
}
else {
    $appArguments += @('run', $Task, '--now')
    foreach ($param in $Params) { $appArguments += @('-p', $param) }
}
$quoted = $appArguments | ForEach-Object { if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ } }
$arguments = "run --no-sync python $($quoted -join ' ')"
$uv = Get-UvPath

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $uv -Argument $arguments -WorkingDirectory $RepoRoot
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
if ($Worker) {
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
    $when = 'at logon, restarted if it stops'
}
else {
    $trigger = switch ($Schedule) {
        'Once' { New-ScheduledTaskTrigger -Once -At $At }
        'Hourly' { New-ScheduledTaskTrigger -Once -At $At -RepetitionInterval (New-TimeSpan -Hours 1) }
        'Daily' { New-ScheduledTaskTrigger -Daily -At $At }
        'Weekly' { New-ScheduledTaskTrigger -Weekly -DaysOfWeek $DaysOfWeek -At $At }
    }
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours $TimeLimitHours) `
        -MultipleInstances IgnoreNew -StartWhenAvailable
    $when = switch ($Schedule) {
        'Once' { "once at $At" }
        'Hourly' { "hourly from $($At.ToString('HH:mm'))" }
        'Daily' { "daily at $($At.ToString('HH:mm'))" }
        'Weekly' { "weekly on $($DaysOfWeek -join ', ') at $($At.ToString('HH:mm'))" }
    }
}

Write-Host "Job:       $TaskPath$Name"
Write-Host "Runs:      $uv $arguments"
Write-Host "In:        $RepoRoot"
Write-Host "When:      $when, as $user while logged on"

$existing = Get-ScheduledTask -TaskName $Name -TaskPath $TaskPath -ErrorAction SilentlyContinue
if ($existing -and -not $Force) {
    throw "A job named $TaskPath$Name already exists: pass -Force to replace it."
}
if ($PSCmdlet.ShouldProcess("$TaskPath$Name", 'Register scheduled task')) {
    $description = "Registered by scripts/register-scheduled-task.ps1 ($Environment)."
    Register-ScheduledTask -TaskName $Name -TaskPath $TaskPath -Action $action -Trigger $trigger `
        -Principal $principal -Settings $settings -Description $description -Force:$Force | Out-Null
    Write-Host "Registered. Start it now with: Start-ScheduledTask -TaskPath '$TaskPath' -TaskName '$Name'"
}
