param(
    [Parameter(Mandatory)][string]$Raspberry,
    [string]$AndroidIP
)
$ErrorActionPreference = 'Stop'
if ($Raspberry -notmatch '^[a-zA-Z0-9_][a-zA-Z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*$') { throw 'Usa utente@raspberry' }
if ($AndroidIP -and ($AndroidIP -notmatch '^([0-9]{1,3}\.){3}[0-9]{1,3}$' -or ([ipaddress]$AndroidIP).ToString() -ne $AndroidIP)) { throw 'IPv4 non valido' }
if (!$AndroidIP) { Write-Host 'Rilevamento automatico dei client esterni attivo.' }
$stage = 'aircockpit-led-' + [guid]::NewGuid().ToString('N')
$archive = Join-Path ([IO.Path]::GetTempPath()) "$stage.tar"
try {
    tar.exe -cf $archive -C (Split-Path $PSScriptRoot) airbridge/relay_telemetry.py airbridge/wifi_config.py deploy/install-android-indicator.sh
    if ($LASTEXITCODE) { throw 'Creazione archivio fallita' }
    scp.exe $archive "${Raspberry}:$stage.tar"
    if ($LASTEXITCODE) { throw 'Trasferimento fallito' }
    ssh.exe -t $Raspberry "set -e; mkdir -m 700 $stage; tar -xf $stage.tar -C $stage; cd $stage; sed -i 's/\r$//' deploy/install-android-indicator.sh; sudo bash deploy/install-android-indicator.sh $AndroidIP"
    if ($LASTEXITCODE) { throw 'Controllare il messaggio del Raspberry' }
} finally {
    if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive }
}
