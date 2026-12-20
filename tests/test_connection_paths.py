import unittest

from airbridge.dashboard import Dashboard


class ConnectionPaths(unittest.TestCase):
    def test_direct_events_need_no_gateway(self):
        for display_ip in (None, "192.0.2.1"):
            live = Dashboard(None, None, 1, events="192.0.2.1", asiair_ip=display_ip)
            status = live.enriched_status()
            self.assertEqual(status["connection"]["asiair_ip"], "192.0.2.1")
            self.assertIsNone(status["connection"]["relay_ip"])
            self.assertFalse(status["passive_enabled"])

    def test_optional_gateway_feed(self):
        live = Dashboard(None, None, 1, events="192.0.2.2", relay_telemetry_port=8091)
        status = live.enriched_status()
        self.assertIsNone(status["connection"]["asiair_ip"])
        self.assertEqual(status["connection"]["relay_ip"], "192.0.2.2")
        self.assertTrue(status["passive_enabled"])
