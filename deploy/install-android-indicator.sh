#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
service=airbridge-live-telemetry
lib=/usr/local/lib/airbridge
config=/etc/airbridge/android-clients
systemctl is-active "$service"
ss -Htn4 state established '( sport = :4700 or sport = :4400 )'
if [[ -n ${1:-} ]]; then
    python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$1"
fi
python3 airbridge/relay_telemetry.py --help >/dev/null
backup=$(mktemp -d /var/backups/aircockpit-led.XXXXXXXX)
echo "Backup $backup"
cp -p "$lib/relay_telemetry.py" "$backup/"
if [[ -f $config ]]; then cp -p "$config" "$backup/"; fi
rollback() {
    cp -p "$backup/relay_telemetry.py" "$lib/"
    if [[ -f $backup/android-clients ]]; then
        cp -p "$backup/android-clients" "$config"
    else
        rm -f -- "$config"
    fi
    systemctl restart "$service"
    exit 1
}
trap rollback ERR
if [[ ! -f $lib/wifi_config.py ]]; then install -m 0644 airbridge/wifi_config.py "$lib/"; fi
install -m 0644 airbridge/relay_telemetry.py "$lib/"
mkdir -p /etc/airbridge
printf '%s\n' "${1:-}" > "$config"
chmod 0644 "$config"
systemctl restart "$service"
sleep 3
systemctl is-active "$service"
trap - ERR
ss -Htn4 state established '( sport = :4700 or sport = :4400 )'
