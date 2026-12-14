from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import registry as r
import bridge


class DeviceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "db.sqlite"
        self.db = r.connect(self.path)
        self.addCleanup(self.db.close)
        self.row = ("sim.light", "虚拟灯", "模拟", "loop://", "测试")
        r.refresh(self.db, lambda salt: [self.row])

    def cmd(self, text):
        return r.command(text, self.path)

    def test_name_persistence_and_no_repeated_events(self):
        self.cmd("命名 D001 Panel A")
        r.refresh(self.db, lambda salt: [self.row])
        with closing(r.connect(self.path)) as reopened:
            self.assertIn("Panel A", r.dashboard(reopened))
            self.assertEqual(reopened.execute("SELECT count(*) FROM events").fetchone()[0], 2)
        self.assertNotIn("identity", json.loads(r.export_rows(self.db))[0])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_offline_and_back(self):
        self.cmd("停用 D001")
        r.refresh(self.db, lambda salt: [])
        self.assertIn("离线", self.cmd("详情 D001"))
        r.refresh(self.db, lambda salt: [self.row])
        self.assertIn("再次出现", self.cmd("记录"))
        self.assertFalse(r.allow_sim(self.path))
        self.cmd("恢复 D001")
        self.assertTrue(r.allow_sim(self.path))

    def test_pause_blocks_transport(self):
        self.cmd("停用 D001")
        with patch("bridge.serial.serial_for_url") as port:
            for text in ["模拟读取", "模拟写入 10", "请闪灯 2 次", "blink 1"]:
                self.assertIn("停用", bridge.answer(text, bridge.VirtualLamp(), self.path))
            port.assert_not_called()

    def test_rollback_on_duplicate(self):
        with self.assertRaises(ValueError):
            r.refresh(self.db, lambda salt: [self.row, self.row])
        self.assertTrue(r.allow_sim(self.path))
        self.assertEqual(self.cmd("记录").count("登记"), 1)

    def test_invalid_input(self):
        self.assertIn("名称限", self.cmd("命名 D001 xx;DROP TABLE devices"))
        self.assertIn("不存在", self.cmd("详情 D999"))
        self.assertIsNone(self.cmd("写入硬件 D001"))
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_ui_edit_is_limited_to_metadata(self):
        item = dict(code="D001", action="rename", name="LED 1")
        self.assertIn("LED 1", r.edit(item, self.path))
        for bad in (dict(action="write"), dict(name="bad;"), dict(code="D023"),
                    dict(code="D001\n"), dict(port="/dev/ttyUSB0")):
            with self.assertRaises(ValueError):
                r.edit({**item, **bad}, self.path)
        r.edit(dict(code="D001", action="disable", name=""), self.path)
        self.assertFalse(r.allow_sim(self.path))
        r.edit(dict(code="D001", action="restore", name=""), self.path)
        self.assertTrue(r.allow_sim(self.path))

    def test_real_hardware_remains_blocked(self):
        r.refresh(self.db, lambda salt: [("usb:a", "sensor", "USB", "1-1", "test")])
        self.cmd("停用 D002")
        self.assertIn("禁止直接读写", self.cmd("恢复 D002"))
        self.assertFalse(r.allow_sim(self.path))

    def test_identical_devices_and_no_plaintext_serial(self):
        for folder in ["net", "tty", "usb/1-1", "usb/1-2"]:
            (self.root / folder).mkdir(parents=True)
        def collect(salt):
            return r.snapshot(salt, self.root/"usb", self.root/"net", self.root/"tty")
        for node in (self.root / "usb").iterdir():
            (node / "idVendor").write_text("aabb")
            (node / "idProduct").write_text("0099")
            (node / "serial").write_text("duplicate-private-id")
        r.refresh(self.db, collect)
        self.assertEqual(self.db.execute("SELECT count(*) FROM devices").fetchone()[0], 3)
        self.assertNotIn("duplicate-private-id", "\n".join(self.db.iterdump()))

    def test_device_moves(self):
        for folder in ["net", "tty", "usb/1-3"]:
            (self.root / folder).mkdir(parents=True)
        node = self.root / "usb/1-3"
        (node / "idVendor").write_text("aabb")
        (node / "idProduct").write_text("0011")
        (node / "serial").write_text("unique")
        def collect(salt):
            return r.snapshot(salt, self.root/"usb", self.root/"net", self.root/"tty")
        r.refresh(self.db, collect)
        self.cmd("命名 D002 传感器")
        node.rename(self.root / "usb/1-4")
        r.refresh(self.db, collect)
        self.assertIn("传感器  [1-4]", self.cmd("详情 D002"))
