$ErrorActionPreference = 'Stop'
$stateDirectory = if ($env:APP_MANAGER_DATA_DIR) { $env:APP_MANAGER_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'AppManager' }
$logs = New-Item -ItemType Directory -Force -Path (Join-Path $stateDirectory 'logs')
$resultFile = Join-Path $logs.FullName 'openvpn-firewall.json'
$hubScript = Join-Path $PSScriptRoot 'web_manager.py'
$port = if ($env:APP_MANAGER_PORT) { [int]$env:APP_MANAGER_PORT } else { 8092 }
try {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) { throw 'Administrator approval is required.' }
    $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $port -State Listen | Select-Object -First 1
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($process.Name -ne 'pythonw.exe' -or $process.CommandLine -notlike "*$hubScript*") {
        throw "Port $port is not owned by the expected hub. No firewall changes made."
    }
    $interfaces = @(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | Select-Object -ExpandProperty InterfaceAlias)
    if (-not $interfaces) { throw 'No home-network interface found.' }
    $name = 'LocalAIHub-OpenVPN-LAN'
    $rule = Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
    if ($rule) {
        Set-NetFirewallRule -Name $name -Enabled True -Direction Inbound -Action Allow -Profile Any -InterfaceAlias $interfaces -Program $process.ExecutablePath -Protocol TCP -LocalPort $port -RemoteAddress @('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16') | Out-Null
    } else {
        New-NetFirewallRule -Name $name -DisplayName 'Private AI Hub - OpenVPN and home network' -Enabled True -Direction Inbound -Action Allow -Profile Any -InterfaceAlias $interfaces -Program $process.ExecutablePath -Protocol TCP -LocalPort $port -RemoteAddress @('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16') | Out-Null
    }
    @{success=$true;port=$port;interfaces=$interfaces} | ConvertTo-Json | Set-Content -LiteralPath $resultFile
} catch {
    @{success=$false;error=$_.Exception.Message} | ConvertTo-Json | Set-Content -LiteralPath $resultFile
    exit 1
}
