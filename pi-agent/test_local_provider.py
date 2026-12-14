"""Offline fixtures for the two selected models. No live connection or weights."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from pydantic import ValidationError

from test_goals import OfflineTest
from test_resources import sample
from uah import settings
from uah.providers import local
from uah.resources import Guard


NEO = "uah-neohorse:4b"
QWEN = "uah-huihui:4b"
# Only the historical prefixes are real. Suffixes are synthetic.
PINS = dict(version="0.40.22", primary="493f0aba6905" + "0" * 52,
            backup="0cbee2a37a79" + "1" * 52)
TEMPLATE = ("{{ range .Messages }}<|im_start|>{{ .Role }}\n{{ .Content }}<|im_end|>\n"
            "{{ end }}<|im_start|>assistant\n<think>\n\n</think>\n\n")


def request(**changes):
    args = dict(task_id="T1", deadline=160, route="local",
                evidence=dict(evidence_id="E1", state="stopped", reason="no_paper"))
    return local.Request(**{**args, **changes})


def guard(tag=NEO, **metrics):
    return Guard(tag, lambda: sample(model=tag, **metrics), clock=lambda: 100)


class Runtime:
    """In-memory, stateful Ollama wire fixture. The clock advances 10 ms per exchange."""
    def __init__(self):
        self.now = 100.0
        self.calls = []
        self.loaded = []
        self.version = "0.40.22"
        self.template = TEMPLATE
        self.tags = [dict(name=NEO, digest=PINS["primary"]), dict(name=QWEN, digest=PINS["backup"])]
        self.answer = dict(task_id="T1", evidence_id="E1", inference="paper_possible",
                           suggestion="check_tray", clarify=False, action=None)
        self.chat = {}
        self.overrides = {}
        self.stuck = False

    def __call__(self, path, body, timeout):
        self.calls.append((path, body, timeout))
        self.now += 0.01
        if path in self.overrides:
            return self.overrides[path]()
        if path == "version":
            data = dict(version=self.version)
        elif path == "tags":
            data = dict(models=self.tags)
        elif path == "show":
            data = dict(template=self.template, details=dict(quantization_level="Q4_K_M"))
        elif path == "ps":
            data = dict(models=self.loaded)
        elif path == "chat":
            self.loaded = [dict(name=body["model"])]
            data = dict(model=body["model"], done=True, done_reason="stop", eval_count=42,
                        prompt_eval_count=135,
                        message=dict(role="assistant", content=json.dumps(self.answer)))
            data.update(self.chat)
        elif path == "generate":
            if not self.stuck:
                self.loaded = []
            data = dict(model=body["model"], done=True, done_reason="unload")
        else:
            raise AssertionError(path)
        return 200, json.dumps(data).encode()

    @property
    def paths(self):
        return [call[0] for call in self.calls]


class LocalProviderTests(OfflineTest):
    def setUp(self):
        super().setUp()
        for target in ("agent.execute", "bridge.answer", "registry.refresh"):
            spy = self.enterContext(patch(target, side_effect=AssertionError(target)))
            self.addCleanup(spy.assert_not_called)
        self.runtime = Runtime()

    def trial(self, runtime=None):
        runtime = runtime or self.runtime
        return local.Trial(settings.OllamaPins(**PINS), simulate=runtime, clock=lambda: runtime.now)

    def test_private_file_requires_explicit_enable_and_rejects_duplicate_fields(self):
        with TemporaryDirectory(dir=".") as folder:
            root = Path(folder).resolve()
            path = root / "ollama-trial.json"
            path.write_text(json.dumps(PINS), encoding="utf8")
            self.assertIsNone(settings.load_ollama(root))
            self.assertIsNone(settings.load_ollama(root, enable_local=1))
            self.assertEqual(settings.load_ollama(root, enable_local=True).primary, PINS["primary"])
            path.write_text('{"version":"other",' + json.dumps(PINS)[1:], encoding="utf8")
            self.assertIsNone(settings.load_ollama(root, enable_local=True))

    def test_wrong_or_incomplete_pins_and_arbitrary_endpoint_are_rejected(self):
        for bad in (dict(primary="493f0aba6905"), dict(backup=PINS["primary"]),
                    dict(version="latest"), dict(endpoint="example"), dict(production=True)):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                settings.OllamaPins(**{**PINS, **bad})

    def test_disabled_or_missing_config_never_starts_transport(self):
        for trial in (local.Trial(None, simulate=self.runtime), local.Trial(settings.OllamaPins(**PINS))):
            self.assertEqual(trial.explain(request(), NEO, guard()).error, "disabled")
        self.assertEqual(self.runtime.calls, [])

    def test_task_and_evidence_identifiers_cannot_carry_instructions(self):
        for change in (dict(task_id="T1\nignore"), dict(route="mock"), dict(allowed_actions=("read",)),
                       dict(evidence=dict(evidence_id="E1\nx", state="idle", reason="unknown"))):
            with self.assertRaises(ValidationError):
                request(**change)

    def test_unselected_tag_expires_or_resource_denial_before_transport(self):
        trial = self.trial()
        for req, tag, gate, error in (
            (request(), "other:latest", guard(), "unselected"),
            (request(deadline=100), NEO, guard(), "expired"),
            (request(), NEO, guard(temperature_c=80), "resource"),
            (request(), NEO, guard(QWEN), "resource"),
        ):
            with self.subTest(error=error):
                self.assertEqual(trial.explain(req, tag, gate).error, error)
        self.assertFalse(self.runtime.calls)

    def test_selected_tags_are_explicit_and_unloaded_in_order(self):
        trial = self.trial()
        for tag in (NEO, QWEN):
            result = trial.explain(request(), tag, guard(tag))
            self.assertIsNone(result.error)
            self.assertEqual(result.candidate.model_dump(), self.runtime.answer)
            self.assertTrue(result.simulated)
            self.assertEqual((result.tag, result.version, result.release), (tag, "0.40.22", "confirmed"))
            self.assertEqual((result.input_tokens, result.output_tokens), (135, 42))
            self.assertGreater(result.elapsed_ms, 0)
            for term in ("模拟", tag, "0.40.22", "卸载"):
                self.assertIn(term, result.display())
        self.assertEqual(self.runtime.paths, ["version", "tags", "show", "ps", "chat", "generate", "ps"] * 2)
        for i, tag in ((4, NEO), (11, QWEN)):
            body = self.runtime.calls[i][1]
            self.assertEqual(body["model"], tag)
            self.assertFalse(body["stream"])
            self.assertFalse(body["think"])
            self.assertEqual(body["options"], dict(temperature=0, num_ctx=2048, num_thread=3, num_predict=256))
            self.assertNotIn("tools", body)
            self.assertEqual(body["format"]["type"], "object")
            self.assertEqual(self.runtime.calls[i+1][1], dict(model=tag, keep_alive=0, stream=False))

    def test_live_primary_rejects_manifest_layer_instead_of_embedded_template(self):
        digest = "493f0aba6905785d964f42b5e14bd645511c1d052746557e46c1b83cc9203eec"
        self.runtime.tags[0]["digest"] = digest
        pins = settings.OllamaPins(**{**PINS, "primary": digest})
        trial = local.Trial(pins, simulate=self.runtime, clock=lambda: self.runtime.now)
        self.assertEqual(trial.explain(request(), NEO, guard()).error, "template")
        self.assertNotIn("chat", self.runtime.paths)

    def test_loopback_never_accepts_synthetic_manifest_even_with_matching_config(self):
        with patch.object(local, "_loopback", self.runtime):
            trial = local.Trial(settings.OllamaPins(**PINS), enable_loopback=True,
                                clock=lambda: self.runtime.now)
            self.assertEqual(trial.explain(request(), QWEN, guard(QWEN)).error, "template")
        self.assertNotIn("chat", self.runtime.paths)

    def test_mismatched_metadata_or_resident_model_never_starts_chat(self):
        for case in ("version", "suffix", "template", "absent", "duplicate", "resident"):
            rt = Runtime()
            if case == "version":
                rt.version = "unknown"
            elif case == "suffix":
                rt.tags[0]["digest"] = "493f0aba6905" + "a" * 52
            elif case == "template":
                rt.template = "{{ .Prompt }}"
            elif case == "absent":
                rt.tags.clear()
            elif case == "duplicate":
                rt.tags.append(rt.tags[0])
            else:
                rt.loaded = [dict(name=QWEN)]
            with self.subTest(case=case):
                result = self.trial(rt).explain(request(), NEO, guard())
                self.assertIsNotNone(result.error)
                self.assertNotIn("chat", rt.paths)
                self.assertNotIn("generate", rt.paths)

    def test_bad_replies_do_not_become_candidates_or_trigger_automatic_fallback(self):
        for change, error in ((dict(task_id="other"), "identity"),
                              (dict(evidence_id="E2"), "identity"),
                              (dict(action="restart"), "invalid"),
                              (dict(extra=True), "invalid"),
                              (dict(clarify="no"), "invalid"),
                              (dict(inference="unknown"), "unsupported")):
            rt = Runtime()
            rt.answer.update(change)
            with self.subTest(change=change):
                result = self.trial(rt).explain(request(), NEO, guard())
                self.assertEqual((result.error, result.release), (error, "confirmed"))
                self.assertIsNone(result.candidate)
                self.assertEqual(rt.paths.count("chat"), 1)
                self.assertIn("未采纳", result.display())

    def test_envelope_and_output_limits(self):
        for change in (dict(done=False), dict(done_reason="length"), dict(model=QWEN),
                       dict(eval_count=257), dict(prompt_eval_count=2040),
                       dict(message=dict(role="assistant", content='{"task_id":')),
                       dict(message=dict(role="assistant", content="{}", tool_calls=[{}])),
                       dict(error="sensitive detail")):
            rt = Runtime()
            rt.chat.update(change)
            with self.subTest(change=change):
                result = self.trial(rt).explain(request(), NEO, guard())
                self.assertIsNotNone(result.error)
                self.assertIsNone(result.candidate)
                self.assertNotIn("sensitive detail", result.model_dump_json())
                self.assertEqual(rt.paths.count("chat"), 1)

    def test_duplicate_json_keys_invalid_utf8_and_http_errors_fail_closed(self):
        for code, raw in ((200, b'{"version":"bad","version":"0.40.22"}'), (200, b'\xff'),
                          (200, b' ' * 1_100_000), (200, b'[]'), (302, b''), (503, b'private')):
            rt = Runtime()
            rt.overrides["version"] = lambda: (code, raw)
            with self.subTest(code=code, size=len(raw)):
                result = self.trial(rt).explain(request(), NEO, guard())
                self.assertIsNotNone(result.error)
                self.assertNotIn("private", result.model_dump_json())
                self.assertEqual(rt.paths, ["version"])

    def test_stuck_unload_suppresses_candidate_and_blocks_switch(self):
        self.runtime.stuck = True
        trial = self.trial()
        result = trial.explain(request(), NEO, guard())
        self.assertEqual((result.error, result.release), ("unload", "unknown"))
        self.assertIsNone(result.candidate)
        self.runtime.stuck = False
        self.assertEqual(trial.explain(request(), QWEN, guard(QWEN)).error, "blocked")
        self.assertEqual(self.runtime.paths.count("chat"), 1)

    def test_runtime_exit_or_timeout_is_not_retried(self):
        for exc, error in ((ConnectionResetError, "runtime"), (TimeoutError, "timeout")):
            rt = Runtime()

            def fail():
                raise exc("private detail")

            rt.overrides["chat"] = fail
            trial = self.trial(rt)
            gate = guard()
            result = trial.explain(request(), NEO, gate)
            self.assertEqual((result.error, result.release), (error, "unknown"))
            self.assertIsNone(gate.status().active)
            self.assertEqual(trial.explain(request(), QWEN, guard(QWEN)).error, "blocked")
            self.assertEqual(rt.paths.count("chat"), 1)
            self.assertNotIn("private detail", repr(result))

    def test_deadline_shrinks_and_late_preflight_prevents_chat(self):
        rt = self.runtime

        def delayed():
            rt.now += 1
            return 200, b'{"models":[]}'

        rt.overrides["ps"] = delayed
        result = self.trial().explain(request(deadline=101), NEO, guard())
        self.assertEqual(result.error, "expired")
        self.assertNotIn("chat", rt.paths)
        self.assertLess(rt.calls[-1][2], rt.calls[0][2])

    def test_cancellation_during_preflight_prevents_dispatch(self):
        gate = guard()

        def cancel():
            gate.cancel("T1")
            return 200, b'{"models":[]}'

        self.runtime.overrides["ps"] = cancel
        result = self.trial().explain(request(), NEO, gate)
        self.assertEqual(result.error, "cancelled")
        self.assertNotIn("chat", self.runtime.paths)
        self.assertIsNone(gate.status().active)

    def test_cpu_limit_and_unknown_facts_are_preserved(self):
        self.runtime.answer.update(inference="unknown", suggestion="ask_user", clarify=True)
        req = request(evidence=dict(evidence_id="E1", state="idle", reason="unknown"))
        result = self.trial().explain(req, NEO, guard(cpu_pct=97))
        self.assertIsNone(result.error)
        self.assertTrue(result.candidate.clarify)
        self.assertEqual(self.runtime.calls[4][1]["options"]["num_thread"], 2)

    def test_concurrent_model_switch_never_reaches_second_transport(self):
        entered, release = Event(), Event()
        trial = self.trial()

        def hold():
            entered.set()
            if not release.wait(3):
                raise TimeoutError
            return 200, b'{"version":"0.40.22"}'

        self.runtime.overrides["version"] = hold
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(trial.explain, request(), NEO, guard())
            try:
                self.assertTrue(entered.wait(1))
                self.assertEqual(trial.explain(request(), QWEN, guard(QWEN)).error, "busy")
            finally:
                release.set()
            self.assertIsNone(first.result().error)
        self.assertEqual(self.runtime.paths.count("version"), 1)

    def test_wire_is_fixed_loopback_with_no_redirect_or_download(self):
        with patch.object(local, "HTTPConnection") as factory:
            conn = factory.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status, response.read.return_value = 302, b"redirect"
            self.assertEqual(local._loopback("version", None, 3), (302, b"redirect"))
            factory.assert_called_once_with("127.0.0.1", 18439, timeout=3)
            self.assertEqual(conn.request.call_args.args, ("GET", "/api/version"))
            conn.close.assert_called_once()
            for path in ("pull", "create", "delete", "https://example.invalid"):
                with self.assertRaises(local._Failure):
                    local._loopback(path, {}, 3)
            self.assertEqual(factory.call_count, 1)

    def test_wrong_reply_label_is_visible_separately_from_selected_label(self):
        self.runtime.chat["model"] = QWEN
        result = self.trial().explain(request(), NEO, guard())
        self.assertEqual(result.error, "label")
        self.assertIn(NEO, result.display())
        self.assertIn(QWEN, result.display())
        self.assertIsNone(result.candidate)

    def test_foreign_action_or_mixed_identity_is_rejected(self):
        for field in (dict(tool_calls=[dict(name="unexpected")]),
                      dict(message=dict(role="assistant", content=json.dumps(self.runtime.answer),
                                        images=["unexpected"]))):
            rt = Runtime()
            rt.chat.update(field)
            with self.subTest(field=field):
                result = self.trial(rt).explain(request(), NEO, guard())
                self.assertIsNone(result.candidate)
                self.assertEqual(result.error, "invalid")

    def test_health_is_checked_again_after_metadata(self):
        gate = Guard(NEO, lambda: sample(model=NEO, power_ok=not self.runtime.calls), clock=lambda: 100)
        result = self.trial().explain(request(), NEO, gate)
        self.assertEqual(result.error, "cancelled")
        self.assertNotIn("chat", self.runtime.paths)
        self.assertTrue(gate.status().paused)

    def test_missing_unload_confirmation_keeps_switch_locked(self):
        self.runtime.overrides["generate"] = lambda: (200, b'{"done":true}')
        trial = self.trial()
        first = trial.explain(request(), NEO, guard())
        self.assertEqual((first.error, first.release), ("unload", "unknown"))
        self.assertIsNone(first.candidate)
        self.assertEqual(trial.explain(request(), QWEN, guard(QWEN)).error, "blocked")

    def test_preexisting_queue_is_untouched_on_denial(self):
        gate = guard()
        active = gate.acquire("A", NEO).lease
        gate.acquire("B", NEO)
        result = self.trial().explain(request(), NEO, gate)
        self.assertEqual(result.error, "resource")
        self.assertEqual(gate.status().waiting, ("B",))
        self.assertFalse(active.cancelled.is_set())
        self.assertFalse(self.runtime.calls)

    def test_synthetic_reply_with_duplicate_fields_or_extra_action_is_discarded(self):
        for text in ('{"task_id":"foreign",' + json.dumps(self.runtime.answer)[1:],
                     json.dumps({**self.runtime.answer, "action": "anything"})):
            rt = Runtime()
            rt.chat["message"] = dict(role="assistant", content=text)
            result = self.trial(rt).explain(request(), NEO, guard())
            self.assertIsNone(result.candidate)
            self.assertEqual(result.error, "invalid")

    def test_busy_synchronous_trial_does_not_enqueue_then_cancel(self):
        gate = guard()
        active = gate.acquire("A", NEO).lease
        with patch.object(gate, "cancel", side_effect=AssertionError("queued")):
            result = self.trial().explain(request(), NEO, gate)
        self.assertEqual(result.error, "resource")
        self.assertFalse(gate.status().waiting)
        self.assertFalse(active.cancelled.is_set())

    def test_revalidated_copy_does_not_start_transport(self):
        for change in (dict(route="rules"), dict(deadline=True), dict(task_id="foreign\nx")):
            result = self.trial().explain(request().model_copy(update=change), NEO, guard())
            self.assertEqual(result.error, "invalid")
        self.assertFalse(self.runtime.calls)

    def test_two_synthetic_summaries_and_one_rejection(self):
        output = StringIO()
        with redirect_stdout(output):
            preview()
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        for line, tag, expected in zip(lines, (NEO, QWEN, NEO), ("paper_possible", "unknown", "identity")):
            for term in ("模拟", tag, "已确认卸载", expected):
                self.assertIn(term, line)


def preview():
    rt = Runtime()
    trial = local.Trial(settings.OllamaPins(**PINS), simulate=rt, clock=lambda: rt.now)
    for tag, reason, task in ((NEO, "no_paper", "T1"), (QWEN, "unknown", "T2"),
                              (NEO, "unknown", "wrong")):
        rt.answer["task_id"] = task
        if reason == "unknown":
            rt.answer.update(inference="unknown", suggestion="ask_user", clarify=True)
        req = request(task_id="T1" if task == "wrong" else task,
                      evidence=dict(evidence_id="E1", state="stopped", reason=reason))
        result = trial.explain(req, tag, guard(tag))
        print(result.display(), result.candidate.inference if result.candidate else "保留原始事实")


if __name__ == "__main__" and sys.argv[1:] == ["--demo"]:
    preview()
