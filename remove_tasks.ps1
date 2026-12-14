Unregister-ScheduledTask -TaskName "Geopolitical Intelligence - Morning" -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "Geopolitical Intelligence - Evening" -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Geopolitical Intelligence tasks removed (if present)."
