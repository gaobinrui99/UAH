import unittest
from ipaddress import ip_network
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError

from bridge import VirtualLamp, answer, inspect_routes, roles, usb


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.lamp = VirtualLamp()

    def test_roundtrip(self):
        for n in (0, 42, 100):
            self.assertIn(f"{n}%", answer(f"模拟写入 {n}", self.lamp))
            self.assertIn(f"{n}%", answer("模拟读取", self.lamp))
        self.assertEqual(VirtualLamp().read(), 0)

    def test_rejected_requests_do_not_open_port(self):
        with patch("bridge.serial.serial_for_url") as backend:
            for req in ({"device": "usb", "level": 1},
                        {"device": "sim.light", "level": 4, "port": "/dev/ttyUSB0"},
                        *({"device": "sim.light", "level": n} for n in (-1, 101, False, "2", 1.4))):
                with self.assertRaises(ValidationError):
                    self.lamp.write(req)
            backend.assert_not_called()
            self.assertEqual(self.lamp.read(), 0)

    def test_bad_ack_preserves_state(self):
        self.lamp.write({"device": "sim.light", "level": 65})
        with patch("bridge.serial.serial_for_url") as backend:
            port = backend.return_value.__enter__.return_value
            port.write.side_effect = len
            port.read_until.return_value = b"bad"
            with self.assertRaises(OSError):
                self.lamp.write({"device": "sim.light", "level": 3})
            backend.assert_called_once_with("loop://", timeout=0.5, write_timeout=0.5)
        self.assertEqual(self.lamp.read(), 65)

    def test_snapshot_no_serial(self):
        with patch("bridge.serial.serial_for_url") as backend:
            self.assertIsInstance(usb(), list)
            self.assertIsInstance(roles(), dict)
            backend.assert_not_called()

    def test_composite_usb_maps_only_its_own_tty(self):
        with TemporaryDirectory(dir=".") as tmp:
            root = Path(tmp).resolve()
            device = root / "3-2"
            device.mkdir()
            for key, val in {"idVendor": "1234", "idProduct": "5678", "speed": "480"}.items():
                (device / key).write_text(val)
            port = device / "3-2:1.1/tty/ttyACM4"
            port.mkdir(parents=True)
            tty = root / "tty"
            tty.mkdir()
            (tty / "ttyACM4").symlink_to(port)
            (tty / "ttyUSB1").mkdir()
            row, = usb(root, tty)
            self.assertIn("1234:5678  480 Mb/s", row)
            self.assertIn("/dev/ttyACM4", row)
            self.assertNotIn("ttyUSB1", row)

    def test_wifi_roles_ignore_numeric_order(self):
        mapping = {"wlx7": "brcmfmac", "wlan0": "mt7921u"}
        nets = {"wlx7": [ip_network("10.0.0.0/24")], "wlan0": [ip_network("192.168.1.0/24")]}
        self.assertFalse(inspect_routes(mapping, {"wlx7"}, "wlx7", nets))
        nets["wlan0"] = [ip_network("10.0.0.0/25")]
        warnings = inspect_routes(mapping, set(mapping), "wlan0", nets)
        self.assertEqual(len(warnings), 3)

    def test_missing_aux_is_reported(self):
        warnings = inspect_routes({"m": "brcmfmac"}, {"m"}, "m", {})
        self.assertIn("mt7921u", warnings[0])
