import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from airbridge import settings_admin, telescopius


class SettingsTests(unittest.TestCase):
    def test_api_uses_saved_key_without_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "telescopius.key"
            with patch.dict(os.environ, {"TELESCOPIUS_API_KEY_FILE": str(path), "TELESCOPIUS_API_KEY": "fallback"}):
                self.assertEqual(telescopius.api_key(), "fallback")
                settings_admin.save_key(path, "example")
                self.assertEqual(telescopius.api_key(), "example")
                with self.assertRaises(ValueError):
                    settings_admin.save_key(path, "malformed\nkey")
                self.assertEqual(telescopius.api_key(), "example")
                settings_admin.save_key(path, "replacement")
                self.assertEqual(telescopius.api_key(), "replacement")
                if os.name == "posix":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_settings_save_requires_local_host_and_origin_and_never_returns_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "telescopius.key"
            handler = settings_admin.handler_for(path.exists, lambda key: settings_admin.save_key(path, key))
            host = settings_admin.SETTINGS_HOST
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
                thread.start()
                try:
                    with_http = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    for request_host, origin in [(host, "https://example.com"), ("example.com", f"http://{host}")]:
                        with_http.request("POST", "/api/settings", b'{"key":"example"}', {
                            "Host": request_host, "Origin": origin, "Content-Type": "application/json",
                        })
                        response = with_http.getresponse()
                        self.assertEqual(response.status, 403)
                        response.read()
                        self.assertFalse(path.exists())
                    with_http.request("POST", "/api/settings", b'{"key":"example"}', {
                        "Host": host, "Origin": f"http://{host}", "Content-Type": "application/json",
                    })
                    response = with_http.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertNotIn(b"example", response.read())
                    with_http.request("GET", "/api/settings", headers={"Host": host})
                    response = with_http.getresponse()
                    self.assertEqual(json.loads(response.read()), {
                        "service": "aircockpit-settings", "configured": True,
                    })
                    self.assertEqual(path.read_text().strip(), "example")
                    with_http.close()
                finally:
                    server.shutdown()
                    thread.join()

    @patch("airbridge.settings_admin.subprocess.run")
    def test_ssh_uses_fixed_commands_and_sends_key_only_on_stdin(self, run):
        run.return_value.stdout = "empty\n"
        self.assertFalse(settings_admin._ssh_settings("operator@host", None))
        self.assertEqual(run.call_args.args[0][-1], "--read")
        self.assertEqual(run.call_args.kwargs["input"], "")
        run.return_value.stdout = "configured\n"
        self.assertTrue(settings_admin._ssh_settings("operator@host", None, "example"))
        self.assertEqual(run.call_args.args[0][-1], "--write")
        self.assertNotIn("example", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["input"], "example")
