<#
.SYNOPSIS
Registers a Windows Task Scheduler job for the app: run one task on a schedule, an onboarded repository's
(`run-repo <repo> <task> --now`) or the app's own (`run <task> --now`), or keep the worker running from logon.

.DESCRIPTION
The job runs `uv run --no-sync python -m project_action_hub --env <Environment> ...` in this repository, as the current
user, only while that user is logged on. To run it whether or not anyone is logged on, open the job in Task
Scheduler afterwards and choose "Run whether user is logged on or not" (Windows asks for the password there).
With `--now` the job's last result is the run's exit code (0 done, 1 failed or refused, 4 cancelled), or 3 when
the lock slots were busy, another exclusive task of the repository was running, or a worker took the run first.
After 3 the run isn't lost: a worker runs it, so keep one running (-Worker) and see how the run ended with the
`runs` command.

To run a repository's task on a schedule, the usual way is ActionHub's own schedules (docs/operations/schedules.md):
they need only the worker (-Worker), and show their next and last runs. Don't schedule the same job in both: neither
knows about the other, so it would run twice.

Use -WhatIf to see the job without registering it.

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Repo Project-Rudra -Task my-task -Schedule Daily -At 06:30 -WhatIf

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Repo 'Pdf Extractor' -Task my-task -Params 'folder=D:\My Files\', 'limit=5'

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Task my-task -Schedule Weekly -DaysOfWeek Monday,Thursday -At 07:00

.EXAMPLE
.\scripts\register-scheduled-task.ps1 -Worker -Environment prod
#>
[CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Task')]
param(
    # The task to run, e.g. my-task: the repository's with -Repo, else the app's own
    [Parameter(ParameterSetName = 'Task')]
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

    # Job name in Task Scheduler (default: "<repo>.<task>", the app's task's name, or "worker")
    [string] $Name,

    # Task Scheduler folder for the app's jobs
    [string] $TaskPath = '\project-action-hub\',

    # The onboarded repository the task belongs to, as the `repos` command names it (with -Task only)
    [ValidateNotNullOrEmpty()]
    [string] $Repo,

    # Replace a job of the same name
    [switch] $Force
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"

function ConvertTo-QuotedArgument([string] $Value) {
    # Windows programs read \" as a quote, and halve the backslashes right before a quote, the closing one included.
    if ($Value -and $Value -notmatch '[\s"]') { return $Value }
    return '"' + ($Value -replace '(\\*)"', '$1$1\"' -replace '(\\+)\z', '$1$1') + '"'
}

if ($Repo -and $Worker) { throw '-Repo goes with -Task, not with -Worker: the worker runs every repository''s tasks.' }
if ($Repo -and -not $Task) { throw "-Repo needs -Task: the task of '$Repo' to run." }
if (-not $Worker -and -not $Task) { throw 'Pass -Task (with -Repo for a repository''s task) or -Worker.' }

if (-not $Name) {
    $Name = if ($Worker) { 'worker' } elseif ($Repo) { "$Repo.$Task" } else { $Task }
    # Task Scheduler's names can't hold what file names can't
    $Name = $Name.Split([System.IO.Path]::GetInvalidFileNameChars()) -join '_'
}
$appArguments = @('-m', $AppModule, '--env', $Environment)
if ($Worker) {
    $appArguments += 'worker'
}
else {
    $appArguments += if ($Repo) { @('run-repo', $Repo, $Task, '--now') } else { @('run', $Task, '--now') }
    foreach ($param in $Params) { $appArguments += @('-p', $param) }
}
$quoted = $appArguments | ForEach-Object { ConvertTo-QuotedArgument $_ }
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
