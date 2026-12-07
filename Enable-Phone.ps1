$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv/Scripts/pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Set up the App Manager virtual environment first.' }
$port = if ($env:APP_MANAGER_PORT) { [int]$env:APP_MANAGER_PORT } else { 8092 }
$script = Join-Path $root 'web_manager.py'
$tailscaleAddress = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -like '*Tailscale*' } | Select-Object -First 1 -ExpandProperty IPAddress
if (-not $tailscaleAddress) { throw 'Connect Tailscale first.' }
# Replace only this manager, never the apps it controls.
$listeners = @(Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
foreach ($listener in $listeners) {
    $target = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($target.Name -ne 'pythonw.exe' -or $target.CommandLine -notlike "*$script*") {
        throw "Port $port belongs to another program. No process was stopped."
    }
    Stop-Process -Id $target.ProcessId
}
$shell = New-Object -ComObject WScript.Shell
$startup = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'App Manager.lnk'))
$startup.TargetPath = $python
$startup.Arguments = '"' + $script + '" --tailscale'
$startup.WorkingDirectory = $root
$startup.Save()
$desktop = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'App Manager.lnk'))
$desktop.TargetPath = $python
$desktop.Arguments = '"' + $script + '" --tailscale --open'
$desktop.WorkingDirectory = $root
$desktop.Save()
Start-Process -FilePath $python -ArgumentList @(('"' + $script + '"'), '--tailscale') -WorkingDirectory $root -WindowStyle Hidden
Write-Host "App Manager: http://${tailscaleAddress}:$port/"
