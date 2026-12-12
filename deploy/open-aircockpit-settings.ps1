param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9.-]*$')]
    [string]$ServerName,
    [Parameter(Mandatory)]
    [ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_-]*$')]
    [string]$SshUser,
    [string]$IdentityFile,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$settingsUrl = 'http://127.0.0.1:3003/'

function Test-SettingsPage {
    try {
        $status = Invoke-RestMethod -Uri "${settingsUrl}api/settings" -TimeoutSec 2
        return $status.service -eq 'aircockpit-settings'
    } catch {
        return $false
    }
}

if (-not (Test-SettingsPage)) {
    $arguments = @('-m', 'airbridge.settings_admin', '--ssh-target', "$SshUser@$ServerName")
    if ($IdentityFile) {
        $identity = (Resolve-Path -LiteralPath $IdentityFile).Path
        $arguments += @('--identity', ('"' + $identity + '"'))
    }
    $workspace = Split-Path -Parent $PSScriptRoot
    $settingsProcess = Start-Process -FilePath 'python.exe' -ArgumentList $arguments `
        -WorkingDirectory $workspace -WindowStyle Hidden -PassThru
    $deadline = (Get-Date).AddSeconds(12)
    do {
        Start-Sleep -Milliseconds 250
        $ready = Test-SettingsPage
    } until ($ready -or (Get-Date) -ge $deadline -or $settingsProcess.HasExited)
    if (-not $ready) {
        if (-not $settingsProcess.HasExited) { Stop-Process -Id $settingsProcess.Id }
        throw 'Impossibile aprire le impostazioni. Verifica accesso SSH, porta locale 3003 e servizio Ubuntu.'
    }
}

if (-not $NoBrowser) { Start-Process $settingsUrl }
Write-Output $settingsUrl
