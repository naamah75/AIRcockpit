import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from airbridge import telescopius
from airbridge.planner import import_csv, parse_asiair_share


class PlannerTests(unittest.TestCase):
    def test_import_asiair_share_with_omitted_angle_and_epoch(self):
        source = "Plan, RA, DEC, Angle\nIC 405|IC 405, 05h 16m 29s, +34° 21′ 21″".encode()
        plan = parse_asiair_share(source)
        self.assertEqual(plan["name"], "IC 405")
        [selected] = plan["targets"]
        self.assertEqual(selected["name"], "IC 405")
        self.assertAlmostEqual(selected["ra_hours"], 5 + 16 / 60 + 29 / 3600)
        self.assertAlmostEqual(selected["dec_deg"], 34 + 21 / 60 + 21 / 3600)
        self.assertEqual(selected["coordinate_epoch"], "unspecified")
        self.assertIsNone(selected["asiair_angle_deg"])
        self.assertEqual(selected["sequences"], [])

    def test_import_asiair_share_keeps_native_angle_with_multiple_targets(self):
        source = (
            'Plan, RA, DEC, Angle\r\n'
            '"Orione|M 42", 05h 35m 17s, −05° 23′ 28″, 37.5°\r\n'
            '"Orione|M 43", 05h 35m 31s, −05° 16′ 03″,\r\n'
        ).encode()
        first, second = parse_asiair_share(source)["targets"]
        self.assertEqual(first["asiair_angle_deg"], 37.5)
        self.assertIsNone(first["position_angle_east_deg"])
        self.assertEqual(second["name"], "M 43")
        self.assertAlmostEqual(second["dec_deg"], -(5 + 16 / 60 + 3 / 3600))

    def test_import_single_framing_uses_name_column(self):
        source = (
            "Name, RA, DEC, Position Angle (East), Pane width (arcmins), Pane height (arcmins)\n"
            "Framing, 5hr 17' 24\", 34º 23' 00\", 300.00, 62.88, 35.34\n"
        ).encode()
        [selected] = import_csv(source, j2000=True)
        self.assertEqual(selected["name"], "Framing")
        self.assertEqual(selected["ra_hours"], 5.29)
        self.assertAlmostEqual(selected["dec_deg"], 34 + 23 / 60)
        self.assertEqual(selected["position_angle_east_deg"], 300)

    def test_import_mosaic_excludes_overview_center_and_keeps_each_panel_angle(self):
        source = (
            "\ufeffPane, RA, DEC, Position Angle (East), Row, Column\r\n"
            "Center, 0hr 42’ 44\", 41° 16’ 08\", 40.40, -, -\r\n"
            "Pane 1, 0hr 32’ 44\", −0º 30’ 00\", 40.40, 1, 1\r\n"
            "Pane 2, 0hr 42’ 44\", 42° 16’ 08\", 42.40, 1, 2\r\n"
        ).encode()
        with self.assertRaisesRegex(ValueError, "J2000"):
            import_csv(source)
        first, second = import_csv(source, j2000=True)
        self.assertAlmostEqual(first["ra_hours"], 32 / 60 + 44 / 3600)
        self.assertEqual(first["dec_deg"], -0.5)
        self.assertEqual(second["name"], "Pane 2")
        self.assertEqual(second["position_angle_east_deg"], 42.4)

    def test_observing_list_uses_j2000_even_when_jnow_is_available(self):
        source = (
            'Catalogue Entry,Right Ascension (j2000),Declination (j2000),'
            'Right Ascension (jNow),Declination (jNow),Label\n'
            '''M 42,05h 30' 00",−05º 15' 00",05h 35' 00",−05º 00' 00","Orione, sud"\n'''
        ).encode()
        [selected] = import_csv(source)
        self.assertEqual(selected["name"], "Orione, sud")
        self.assertEqual(selected["ra_hours"], 5.5)
        self.assertEqual(selected["dec_deg"], -5.25)

    def test_decimal_ra_requires_declared_units(self):
        source = b"Pane,RA,DEC\nPane 1,15,-5\n"
        with self.assertRaisesRegex(ValueError, "unità"):
            import_csv(source, j2000=True)
        [selected] = import_csv(source, j2000=True, decimal_ra="degrees")
        self.assertEqual(selected["ra_hours"], 1)

    @patch("airbridge.telescopius._get")
    def test_catalogue_search_maps_catalogue_coordinates(self, get):
        get.return_value = {"page_results": [{
            "object": {"main_id": "M 42", "ra": 5.58, "dec": -5.39},
            "transit_observation": {"ra": 6, "dec": 1},
        }]}
        [selected] = telescopius.search("M 42")
        request = urlsplit(get.call_args.args[0])
        self.assertEqual(request.path, "/targets/search")
        self.assertEqual(parse_qs(request.query)["name"], ["M 42"])
        self.assertEqual(selected["ra_hours"], 5.58)
        self.assertEqual(selected["dec_deg"], -5.39)

    @patch("airbridge.telescopius.build_opener")
    @patch("airbridge.telescopius.api_key", return_value="example")
    def test_api_identifies_aircockpit_to_telescopius(self, _key, opener):
        open_request = opener.return_value.open
        open_request.return_value.__enter__.return_value.read.return_value = b'{"page_results":[]}'
        self.assertEqual(telescopius.search("M42"), [])
        request = open_request.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "AIRcockpit")
        self.assertEqual(request.get_header("Authorization"), "Key example")

    @patch("airbridge.telescopius._get")
    def test_observing_list_preserves_catalogue_angle(self, get):
        get.return_value = {"targets": [{
            "object_id": "M 42", "name": "Orione", "ra_hr": 5.58, "dec": -5.39,
            "ra_hr_jnow": 5.6, "position_angle_east": 45, "position_angle_east_jnow": 45.2,
        }]}
        [selected] = telescopius.observing_list("12345678")
        get.assert_called_once_with("/target-lists/12345678")
        self.assertEqual(selected["name"], "Orione")
        self.assertEqual(selected["ra_hours"], 5.58)
        self.assertEqual(selected["position_angle_east_deg"], 45)

    @patch.dict(os.environ, {"TELESCOPIUS_API_KEY": ""})
    def test_api_requires_key_before_connecting(self):
        with self.assertRaisesRegex(telescopius.TelescopiusError, "TELESCOPIUS_API_KEY"):
            telescopius.search("M 42")
