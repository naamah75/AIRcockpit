import unittest
from unittest.mock import patch

from airbridge.dashboard import Dashboard
from airbridge.relay_telemetry import client_presence, read_presence


LAN = "192.0.2.1"
SERVER = "192.0.2.2"
PHONE = "192.0.2.3"
SERVER_ROWS = "0 0 192.0.2.1:4700 192.0.2.2:52000\n0 0 192.0.2.1:4400 192.0.2.2:52001\n"
PHONE_ROW = "0 0 192.0.2.1:4700 192.0.2.3:54000\n"


class AndroidPresence(unittest.TestCase):
    def test_dynamic_address(self):
        with patch("airbridge.relay_telemetry.Path.read_text", return_value="\n"), \
                patch("airbridge.relay_telemetry.subprocess.run") as run:
            for address in (PHONE, "192.0.2.55"):
                run.return_value.stdout = SERVER_ROWS + PHONE_ROW.replace(PHONE, address)
                self.assertEqual(read_presence(LAN, SERVER), "unidentified")
                run.return_value.stdout = SERVER_ROWS
                self.assertEqual(read_presence(LAN, SERVER), "none")

    def test_only_matching_clients_count(self):
        rows = SERVER_ROWS + "0 0 192.0.2.1:59999 192.0.2.3:4700\n"
        self.assertEqual(client_presence(rows, LAN, SERVER, {PHONE}), "disconnected")
        self.assertEqual(client_presence(rows, LAN, SERVER, set()), "none")
        self.assertEqual(client_presence(rows + PHONE_ROW, LAN, SERVER, set()), "unidentified")
        self.assertEqual(client_presence(rows + PHONE_ROW, LAN, SERVER, {"192.0.2.4"}), "unidentified")
        for port in ("4400", "4700"):
            self.assertEqual(client_presence(rows + PHONE_ROW.replace("4700", port),
                                             LAN, SERVER, {PHONE}), "connected")

    def test_missing_ss_and_malformed_results(self):
        with patch("airbridge.relay_telemetry.Path.read_text", return_value=PHONE):
            with patch("airbridge.relay_telemetry.subprocess.run", side_effect=FileNotFoundError):
                self.assertEqual(read_presence(LAN, SERVER), "unknown")
            with patch("airbridge.relay_telemetry.subprocess.run") as run:
                run.return_value.stdout = "bad"
                self.assertEqual(read_presence(LAN, SERVER), "unknown")
                run.return_value.stdout = PHONE_ROW
                self.assertEqual(read_presence(LAN, SERVER), "connected")

    def test_expiry_old_server_and_direct_connection(self):
        d = Dashboard(None, None, 1, events=LAN, relay_telemetry_port=8091)
        packet = {"schema": "aircockpit-relay/1"}
        self.assertEqual(d.enriched_status()["android_client"], "unknown")
        with patch("airbridge.dashboard.time.monotonic", return_value=1):
            d.accept_relay({**packet, "android_client": "connected"})
            self.assertEqual(d.enriched_status()["android_client"], "connected")
        with patch("airbridge.dashboard.time.monotonic", return_value=9):
            self.assertEqual(d.enriched_status()["android_client"], "unknown")
        for sample in (packet, {"android_client": "connected"}, {**packet, "android_client": "bad"}):
            d.accept_relay(sample)
            self.assertEqual(d.client_presence(), "unknown")
        self.assertEqual(Dashboard(None, None, 1, events=LAN).client_presence(), "disabled")
