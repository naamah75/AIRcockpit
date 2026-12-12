import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CLITests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "airbridge", "--simulate", *args],
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_probe_distinguishes_simulation_and_preserves_responses(self):
        completed = self.run_cli("probe")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        data = json.loads(completed.stdout)
        self.assertEqual(data["mode"], "simulation")
        self.assertEqual(data["firmware"], "simulated")
        self.assertEqual(data["capabilities"]["list_plan"], "responded")
        self.assertEqual(data["responses"]["list_plan"]["result"][0]["id"], 1)

    def test_telemetry_reports_simulated_readings_with_raw_rpc_results(self):
        completed = self.run_cli("telemetry")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        data = json.loads(completed.stdout)
        self.assertEqual(data["mode"], "simulation")
        self.assertEqual(data["capabilities"], {
            "camera_temperature": "responded",
            "cooler_power": "responded",
            "focuser": "responded",
            "power_supply": "responded",
            "disk_volume": "responded",
        })
        results = {label: response["result"] for label, response in data["responses"].items()}
        self.assertEqual(results, {
            "camera_temperature": {"name": "Temperature", "value": -100},
            "cooler_power": {"name": "CoolPowerPerc", "value": 20},
            "focuser": {"state": "idle", "position": 1000, "temperature": 15.5},
            "power_supply": [[12.0, 0.5], [12.0, 0.5], [0, 0]],
            "disk_volume": {"freeMB": 256, "totalMB": 1024},
        })

    def test_watch_saves_jsonl_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture" / "events.jsonl"
            args = ("--output", str(path), "watch", "--seconds", "0.1")
            completed = self.run_cli(*args)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            saved = path.read_text(encoding="utf-8")
            records = [json.loads(line) for line in saved.splitlines()]
            self.assertTrue(all(record["mode"] == "simulation" for record in records))
            self.assertTrue(any(record["kind"] == "event" for record in records))
            self.assertEqual(records[-1]["kind"], "completed")
            self.assertEqual(self.run_cli(*args).returncode, 1)
            self.assertEqual(path.read_text(encoding="utf-8"), saved)

    def test_plan_write_is_not_a_command(self):
        self.assertEqual(self.run_cli("set_plan").returncode, 2)
