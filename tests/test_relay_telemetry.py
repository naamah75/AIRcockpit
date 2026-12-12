import io
import json
import struct
import unittest

from airbridge.relay_telemetry import measurement, read_measurements


DEVICE = bytes((192, 0, 2, 1))


def frame(payload, sequence):
    ip = bytearray(20)
    ip[0] = 0x45
    struct.pack_into("!H", ip, 2, 40 + len(payload))
    ip[9] = 6
    ip[12:16] = DEVICE
    ip[16:20] = bytes((192, 0, 2, 2))
    tcp = bytearray(20)
    struct.pack_into("!HHI", tcp, 0, 4700, 52000, sequence)
    tcp[12] = 0x50
    return bytes(12) + b"\x08\x00" + ip + tcp + payload


class RelayTelemetryTests(unittest.TestCase):
    def test_pcap_reassembles_measurement_and_skips_duplicate_and_unrelated_frames(self):
        response = json.dumps({
            "code": 0, "method": "get_control_value", "result": {"name": "Temperature", "value": -123},
        }).encode() + b"\r\n"
        capture = bytearray(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for index, packet in enumerate((
            frame(response[:24], 500),
            frame(response[:24], 500),
            frame(response[24:] + b'{"method":"test_connection","code":0}\n', 524),
        )):
            capture.extend(struct.pack("<IIII", 10 + index, 0, len(packet), len(packet)))
            capture.extend(packet)
        self.assertEqual(list(read_measurements(io.BytesIO(capture), DEVICE)), [
            ("camera", {"at": 12.0, "celsius": -12.3}),
        ])

    def test_only_documented_power_shape_and_real_zero_cooler_are_accepted(self):
        result = [[12.2, 0.8], [12.2, 0.8], [0, 0]]
        reply = {"code": 0, "method": "get_power_supply", "result": result}
        self.assertEqual(measurement(reply, 10), ("power", {"at": 10, "volts": 12.2, "amps": 0.8}))
        self.assertIsNone(measurement({**reply, "result": result[:2]}, 10))
        self.assertEqual(measurement({
            "code": 0, "method": "get_control_value", "result": {"name": "CoolPowerPerc", "value": 0},
        }, 10), ("cooler", {"at": 10, "percent": 0}))

    def test_focuser_position_is_available_with_or_without_temperature(self):
        reply = {"code": 0, "method": "get_focuser_info"}
        self.assertEqual(measurement({**reply, "result": {"position": 9762, "temperature": 17.36}}, 10), (
            "eaf", {"at": 10, "position": 9762, "celsius": 17.36},
        ))
        self.assertEqual(measurement({**reply, "result": {"position": 0}}, 10), ("eaf", {"at": 10, "position": 0}))
        self.assertIsNone(measurement({**reply, "result": {"state": "close", "position": 9762}}, 10))

    def test_guide_gain_and_binning_come_only_from_the_guide_channel(self):
        gain = {"code": 0, "method": "get_gain", "result": {"val": 80}}
        binning = {"code": 0, "method": "get_camera_binning", "result": {"bin": 1, "max_bin": 4}}
        self.assertEqual(measurement(gain, 10, 4400), ("guide_gain", {"at": 10, "value": 80}))
        self.assertEqual(measurement(binning, 11, 4400), ("guide_bin", {"at": 11, "value": 1}))
        self.assertIsNone(measurement(gain, 10, 4700))
        self.assertIsNone(measurement(binning, 11, 4700))

    def test_camera_exposure_is_converted_from_microseconds(self):
        reply = {
            "code": 0, "method": "get_control_value", "result": {"name": "Exposure", "value": 1_500_000},
        }
        self.assertEqual(measurement(reply, 10), ("camera_exposure", {"at": 10, "value": 1.5}))

    def test_storage_and_dither_use_reported_values_including_zero_and_false(self):
        reply = {"code": 0, "method": "get_disk_volume", "result": {"freeMB": 0, "totalMB": 1000}}
        self.assertEqual(measurement(reply, 10), ("storage", {"at": 10, "free_mb": 0, "total_mb": 1000}))
        self.assertIsNone(measurement({**reply, "result": {"freeMB": 1001, "totalMB": 1000}}, 10))
        reply = {"code": 0, "method": "get_dither", "result": {"enable": False, "interval": 3, "settle_arcsec": 1.5}}
        self.assertEqual(measurement(reply, 10), (
            "dither", {"at": 10, "enabled": False, "interval": 3, "settle_arcsec": 1.5},
        ))
