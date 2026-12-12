#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 || $EUID != 0 ]]; then
    printf 'Uso: sudo bash enable-live-telemetry.sh IP_RASPBERRY IP_UBUNTU IP_ASIAIR\n' >&2
    exit 2
fi

python3 - "$@" <<'PY'
import ipaddress
import sys

private = [ipaddress.IPv4Network(prefix) for prefix in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
if not all(any(ipaddress.IPv4Address(address) in network for network in private) for address in sys.argv[1:]):
    raise SystemExit("Servono indirizzi IPv4 privati")
PY

if ! command -v tcpdump >/dev/null; then
    printf 'Installare il pacchetto tcpdump prima di continuare.\n' >&2
    exit 1
fi

source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
script="$source_dir/relay_telemetry.py"
if [[ ! -f $script ]]; then
    script="$source_dir/../airbridge/relay_telemetry.py"
fi

install -d -m 0755 /usr/local/lib/airbridge
install -m 0644 "$script" /usr/local/lib/airbridge/relay_telemetry.py
install -m 0644 "$(dirname -- "$script")/wifi_config.py" /usr/local/lib/airbridge/
cat > /etc/systemd/system/airbridge-live-telemetry.service <<EOF
[Unit]
Description=AIRbridge passive live measurements for AIRcockpit
After=network-online.target airbridge-dhcp.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 /usr/local/lib/airbridge/relay_telemetry.py --listen $1 --peer $2 --device $3
Restart=on-failure
RestartSec=5
DynamicUser=yes
AmbientCapabilities=CAP_NET_RAW
CapabilityBoundingSet=CAP_NET_RAW
ProtectSystem=strict
ProtectHome=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
EOF
systemd-analyze verify /etc/systemd/system/airbridge-live-telemetry.service
systemctl daemon-reload
systemctl enable airbridge-live-telemetry.service
systemctl restart airbridge-live-telemetry.service
systemctl is-active airbridge-live-telemetry.service
