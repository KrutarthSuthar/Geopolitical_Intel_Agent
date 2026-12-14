$ErrorActionPreference = "Stop"
$Project = (Resolve-Path (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$Python = Join-Path $Project ".venv\Scripts\python.exe"
$Main = Join-Path $Project "main.py"
if (-not (Test-Path $Python)) { throw "Run .\install.ps1 first." }
$Tasks = @(
    @{ Name = "Geopolitical Intelligence - Morning"; Time = "06:00"; Edition = "morning" },
    @{ Name = "Geopolitical Intelligence - Evening"; Time = "17:30"; Edition = "evening" }
)
foreach ($T in $Tasks) {
    $Action = New-ScheduledTaskAction -Execute $Python -Argument "`"$Main`" --edition $($T.Edition)" -WorkingDirectory $Project
    $Trigger = New-ScheduledTaskTrigger -Daily -At ([DateTime]::ParseExact($T.Time,"HH:mm",$null))
    $Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
    $Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $T.Name -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Description "Local geopolitical briefing: $($T.Edition)" -Force | Out-Null
    Write-Host "Registered $($T.Name) at $($T.Time)"
}
Write-Host "Open Task Scheduler with taskschd.msc to inspect or run the tasks."
