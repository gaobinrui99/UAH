from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from uah import models
from uah.settings import load_settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        data = Path(__file__).parent / "uah/local.example.json"
        self.local = json.loads(data.read_text(encoding="utf8"))
        self.cloud = {**self.local, "provider": "cloud"}
        self.write("local", self.local)
        self.write("cloud", self.cloud)

    def write(self, name, data):
        (self.root / (name + ".json")).write_text(json.dumps(data), encoding="utf8")

    def read(self):
        return load_settings(self.root, enable_local=True, enable_cloud=True)

    def test_missing_key_isolated(self):
        cfg = self.read()
        self.assertIsNotNone(cfg.local)
        self.assertIsNone(cfg.cloud)
        self.assertEqual(cfg.issues, ("cloud_unavailable",))

    def test_private_key_and_runtime_off(self):
        fake = "not-a-real-value-12345"
        (self.root / "cloud.key").write_text(fake)
        cfg = self.read()
        self.assertTrue(cfg.diagnostics()["cloud"])
        for text in (repr(cfg), cfg.model_dump_json(), str(cfg.diagnostics())):
            self.assertNotIn(fake, text)
        self.assertIsNone(load_settings(self.root).cloud_key)

    def test_bad_path_or_values(self):
        missing = load_settings(self.root / "missing", enable_local=True)
        self.assertIsNone(missing.local)
        for updates in ({"provider": "cloud"}, {"output": 3000}, {"endpoint": "invalid"},
                        {"concurrency": 2}, {"concurrency": True}, {"timeout_seconds": -1}):
            self.write("local", {**self.local, **updates})
            self.assertIsNone(self.read().local)
        (self.root / "local.json").write_text('{"context":1,"context":2}')
        self.assertIsNone(self.read().local)
        self.assertIn("模拟", self.render_demo())

    @staticmethod
    def render_demo():
        with redirect_stdout(StringIO()) as out:
            models.demo()
        return out.getvalue()


class ModelTests(unittest.TestCase):
    def request(self, **kwargs):
        defaults = dict(task_id="T01", route="mock", deadline=200,
                        evidence=dict(evidence_id="E01", state="stopped", reason="no_paper"))
        return models.Request(**{**defaults, **kwargs})

    def setUp(self):
        self.enterContext(patch("uah.models.time.time", return_value=100))
        self.connect = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.port = self.enterContext(patch("serial.serial_for_url", side_effect=AssertionError))
        self.process = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))

    def tearDown(self):
        for spy in (self.connect, self.port, self.process):
            spy.assert_not_called()

    def test_success_and_rule_agree(self):
        result = models.explain(self.request())
        self.assertEqual(result.record.actual, "mock")
        self.assertEqual(result.explanation.inference, "paper_possible")
        self.assertFalse(result.record.sent_external)
        with patch("uah.models.mock_reply") as provider:
            rules = models.explain(self.request(route="rules"))
            provider.assert_not_called()
        self.assertEqual(rules.explanation, result.explanation)
        self.assertIn("模拟", rules.display())

    def test_invalid_output_falls_back(self):
        for case in ("timeout", "malformed", "fabricated", "wrong_task", "action", "extra"):
            with self.subTest(case=case):
                result = models.explain(self.request(), scenario=case)
                self.assertEqual(result.record.actual, "rules")
                self.assertIn("已使用规则", result.display())
                self.assertEqual(result.explanation.evidence_id, "E01")
                self.assertIsNone(result.explanation.action)
                self.assertFalse(result.record.sent_external)

    def test_unknown_reason_never_becomes_paper(self):
        req = self.request(evidence=dict(evidence_id="E02", state="stopped", reason="unknown"))
        result = models.explain(req, scenario="unsupported")
        self.assertEqual(result.record.error, "结论缺少依据")
        self.assertNotIn("缺纸", result.display())
        self.assertTrue(result.explanation.clarify)

    def test_expired_and_out_of_scope(self):
        with patch("uah.models.mock_reply") as provider:
            result = models.explain(self.request(deadline=100))
            self.assertIn("过期", result.display())
            provider.assert_not_called()
        for params in (dict(v=2), dict(allowed_actions=("write",)),
                       dict(route="cloud"), dict(extra=True)):
            with self.assertRaises(ValidationError):
                self.request(**params)
