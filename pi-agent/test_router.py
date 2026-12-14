"""A0-15-1. No provider clients, real observations or real prices."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from itertools import product
from threading import Barrier
from unittest.mock import patch

from pydantic import ValidationError

from test_goals import OfflineTest
from uah import router
from uah.goals import Constraints


def request(**changes):
    fields = dict(scope=dict(subject_id="alice", session_id="demo", task_id="T1"),
                  revision=1, deadline=150, task="analysis", privacy="public",
                  retrieval="partial", max_cost=6,
                  evidence=dict(evidence_id="E1", state="stopped", reason="no_paper"))
    return router.Request(**{**fields, **changes})


def enabled(**changes):
    flags = dict(local_enabled=True, local_ready=True, local_capable=True,
                 cloud_enabled=True, cloud_capable=True, online=True,
                 approved=True, redacted=True, per_call_cap=6)
    return router.Policy(**{**flags, **changes})


class RouterTests(OfflineTest):
    def setUp(self):
        super().setUp()
        for path in ("agent.execute", "bridge.answer", "registry.refresh"):
            spy = self.enterContext(patch(path, side_effect=AssertionError(path)))
            self.addCleanup(spy.assert_not_called)

    def choose(self, req, policy=None, remaining=10):
        return router.decide(req, policy or enabled(), now=100, remaining=remaining)

    def test_approved_public_analysis_reserves_the_full_maximum(self):
        decision = self.choose(request(), remaining=6)
        self.assertEqual((decision.path, decision.reserve), ("cloud", 6))
        self.assertFalse(decision.constraints.local_only)
        self.assertTrue(decision.constraints.no_new_read)

    def test_core_tasks_conflicts_and_evidence_gaps_never_select_a_model(self):
        for task in ("list", "status", "permission", "cancel", "control", "budget"):
            with self.subTest(task=task):
                self.assertEqual(self.choose(request(task=task, evidence=None)).path, "rules")
        for changes, expected in (
            (dict(task="unclear"), "clarify"), (dict(task="out_of_scope"), "stop"),
            (dict(deadline=100), "stop"), (dict(retrieval="conflict"), "clarify"),
            (dict(retrieval="missing"), "clarify"), (dict(evidence=None), "clarify"),
            (dict(retrieval="sufficient"), "rules"),
            (dict(task="compare", retrieval="sufficient"), "cloud"),
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.choose(request(**changes)).path, expected)

    def test_cloud_needs_every_gate_even_for_explicit_comparison(self):
        for gate in ("cloud_enabled", "cloud_capable", "online", "approved", "redacted"):
            with self.subTest(gate=gate):
                decision = self.choose(request(task="compare"), enabled(**{gate: False}))
                self.assertEqual((decision.path, decision.reserve), ("local", 0))
                self.assertTrue(decision.constraints.local_only)
        restricted = self.choose(request(constraints=Constraints(local_only=True)))
        self.assertEqual(restricted.path, "local")
        self.assertTrue(restricted.constraints.local_only)

    def test_local_load_or_unverified_capability_does_not_enable_cloud(self):
        for gate in ("local_enabled", "local_ready", "local_capable"):
            with self.subTest(gate=gate):
                self.assertEqual(self.choose(request(task="explain"),
                                             enabled(**{gate: False})).path, "rules")
                self.assertEqual(self.choose(request(privacy="private"),
                                             enabled(**{gate: False})).path, "rules")
        self.assertEqual(self.choose(request(), router.Policy()).path, "rules")

    def test_unknown_or_excess_cost_cannot_be_reserved(self):
        for estimate, cap, remaining in ((None, 6, 10), (6, None, 10), (6, 5, 10),
                                         (6, 6, 5), (6, 6, 0), (6, 6, None)):
            with self.subTest(estimate=estimate, cap=cap, remaining=remaining):
                d = self.choose(request(max_cost=estimate), enabled(per_call_cap=cap), remaining)
                self.assertEqual((d.path, d.reserve), ("local", 0))

    def test_invalid_policy_and_payload_are_rejected(self):
        for change in (dict(approved="yes"), dict(per_call_cap=-1), dict(cloud_key="fake")):
            with self.assertRaises(ValidationError):
                enabled(**change)
        for change in (dict(privacy="unknown"), dict(max_cost=True), dict(max_cost=0),
                       dict(raw_log="sample"), dict(approved=True), dict(task="execute")):
            with self.assertRaises(ValidationError):
                request(**change)

    def test_cloud_gate_matrix_matches_actual_calls(self):
        for flags in product((False, True), repeat=9):
            public, restricted, online, approved, clean, on, capable, money, local = flags
            with self.subTest(flags=flags):
                req = request(privacy="public" if public else "private",
                              constraints=Constraints(local_only=restricted))
                policy = enabled(online=online, approved=approved, redacted=clean,
                                 cloud_enabled=on, cloud_capable=capable, local_ready=local)
                sim = router.Simulation(budget=6 if money else 5, receipt=2)
                result = sim.run(req, policy, now=100)
                if flags[:8] == (True, False, True, True, True, True, True, True):
                    expected = ("cloud", 0, 1)
                elif local:
                    expected = ("local", 1, 0)
                else:
                    expected = ("rules", 0, 0)
                self.assertEqual((result.actual, sim.local.calls, sim.cloud.calls), expected)
                self.assertEqual(result.decision.path, result.actual)
                self.assertFalse(result.sent_external)

    def test_clarification_stops_and_rules_skip_both_providers(self):
        for changes, expected in ((dict(task="status"), "rules"),
                                  (dict(retrieval="sufficient"), "rules"),
                                  (dict(retrieval="conflict"), "clarify"),
                                  (dict(task="unclear"), "clarify"),
                                  (dict(task="out_of_scope"), "stop")):
            with self.subTest(changes=changes):
                sim = router.Simulation(budget=10)
                result = sim.run(request(**changes), enabled(), now=100)
                self.assertEqual((result.actual, sim.local.calls, sim.cloud.calls, sim.remaining),
                                 (expected, 0, 0, 10))

    def test_updated_permission_and_deadline_override_preview(self):
        req = request()
        self.assertEqual(self.choose(req).path, "cloud")
        for policy, now, expected in ((enabled(approved=False), 100, "local"),
                                      (enabled(), 150, "stop"), (router.Policy(), 100, "rules")):
            sim = router.Simulation(budget=10)
            result = sim.run(req, policy, now=now)
            self.assertEqual((result.actual, sim.cloud.calls, sim.remaining), (expected, 0, 10))

    def test_cloud_failures_are_distinct_and_never_forwarded(self):
        for event, path, held in (("network", "rules", 0), ("timeout", "rules", 6),
                                  ("rate_limit", "rules", 6), ("exhausted", "rules", 6),
                                  ("unavailable", "rules", 6), ("malformed", "rules", 6),
                                  ("refused", "stop", 6)):
            with self.subTest(event=event):
                sim = router.Simulation(budget=10, cloud=event)
                result = sim.run(request(), enabled(), now=100)
                self.assertEqual((result.decision.path, result.actual, result.error),
                                 ("cloud", path, event))
                self.assertEqual((sim.local.calls, sim.cloud.calls), (0, 1))
                self.assertEqual((result.held, sim.remaining), (held, 10 - held))
                self.assertEqual(result.charged, None if held else 0)
                self.assertFalse(result.sent_external)
                if path == "stop":
                    self.assertIsNone(result.explanation)
                    self.assertIn("拒绝", result.display())
                else:
                    self.assertEqual(result.explanation.evidence_id, "E1")
                    self.assertIsNone(result.explanation.action)

    def test_refusal_closes_scope_even_after_rewording_or_switching_provider(self):
        sim = router.Simulation(budget=20, cloud="refused", receipt=1)
        denied = sim.run(request(), enabled(), now=100)
        self.assertEqual((denied.actual, denied.charged), ("stop", 1))
        for change in ({}, dict(task="explain", revision=2), dict(task="compare", revision=3)):
            result = sim.run(request(**change), enabled(), now=101)
            self.assertEqual(result.actual, "stop")
            self.assertIsNone(result.explanation)
        self.assertEqual((sim.local.calls, sim.cloud.calls, sim.remaining), (0, 1, 19))
        independent = request(scope=dict(subject_id="bob", session_id="demo", task_id="T1"),
                              task="explain")
        self.assertEqual(sim.run(independent, enabled(), now=101).actual, "local")

    def test_timeout_reservation_prevents_overspend_and_duplicate_attempts(self):
        sim = router.Simulation(budget=10, cloud="timeout")
        sim.run(request(), enabled(), now=100)
        duplicate = sim.run(request(), enabled(), now=101)
        self.assertEqual(duplicate.actual, "stop")
        other = sim.run(request(revision=2), enabled(), now=101)
        self.assertEqual((other.actual, sim.local.calls, sim.cloud.calls, sim.remaining),
                         ("local", 1, 1, 4))

    def test_cloud_receipt_releases_only_the_unused_reservation(self):
        for receipt, charged, held, balance in ((2, 2, 0, 8), (0, 0, 0, 10), (6, 6, 0, 4),
                                                (None, None, 6, 4), (7, None, 6, 4)):
            with self.subTest(receipt=receipt):
                sim = router.Simulation(budget=10, receipt=receipt)
                result = sim.run(request(), enabled(), now=100)
                self.assertEqual((result.actual, result.charged, result.held, sim.remaining),
                                 ("cloud", charged, held, balance))
                self.assertIsNotNone(result.explanation)
                self.assertEqual(result.explanation.evidence_id, "E1")
                self.assertIsNone(result.explanation.action)

    def test_bad_candidate_or_timeout_on_either_path_returns_only_rules(self):
        for side in ("cloud", "local"):
            for event in ("fabricated", "wrong_task", "action", "extra", "malformed", "timeout"):
                with self.subTest(side=side, event=event):
                    sim = router.Simulation(budget=10, **{side: event})
                    req = request(task="explain" if side == "local" else "analysis")
                    result = sim.run(req, enabled(), now=100)
                    self.assertEqual(result.actual, "rules")
                    self.assertEqual(result.error, "timeout" if event == "timeout" else "malformed")
                    self.assertEqual(result.explanation.task_id, "T1")
                    self.assertEqual(result.explanation.evidence_id, "E1")
                    self.assertIsNone(result.explanation.action)
                    self.assertEqual((sim.local.calls, sim.cloud.calls),
                                     (1, 0) if side == "local" else (0, 1))

    def test_user_can_distinguish_offline_private_and_refused(self):
        for req, flags, event, reason in ((request(), enabled(online=False), "ok", "离线"),
                                          (request(privacy="private"), enabled(), "ok", "私有"),
                                          (request(), enabled(), "refused", "拒绝")):
            output = router.Simulation(budget=6, cloud=event).run(req, flags, now=100).display()
            for term in (reason, "模拟", "未外发"):
                self.assertIn(term, output)

    def test_invalid_budget_or_receipt_cannot_increase_spending_power(self):
        for value in (True, -1, 1.5, "10"):
            with self.assertRaises(ValueError):
                router.Simulation(budget=value)
            sim = router.Simulation(budget=10, receipt=value)
            result = sim.run(request(), enabled(), now=100)
            self.assertEqual((result.charged, result.held, sim.remaining), (None, 6, 4))

    def test_busy_local_does_not_turn_a_simple_explanation_into_a_cloud_call(self):
        sim = router.Simulation(budget=10)
        result = sim.run(request(task="explain"), enabled(local_ready=False), now=100)
        self.assertEqual((result.actual, sim.local.calls, sim.cloud.calls), ("rules", 0, 0))
        self.assertIsNotNone(result.explanation)
        self.assertEqual(result.explanation.evidence_id, "E1")

    def test_concurrent_tasks_cannot_spend_the_same_units(self):
        sim = router.Simulation(budget=10)
        start = Barrier(2)

        def submit(task_id):
            req = request(scope=dict(subject_id="alice", session_id="demo", task_id=task_id))
            start.wait(timeout=5)
            return sim.run(req, enabled(), now=100)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ("T1", "T2")))
        self.assertCountEqual([r.actual for r in results], ["cloud", "local"])
        self.assertEqual((sim.cloud.calls, sim.local.calls, sim.remaining), (1, 1, 4))
        self.assertEqual(sum(r.held for r in results), 6)

    def test_refusal_does_not_disable_core_status_or_cancel(self):
        sim = router.Simulation(budget=10, cloud="refused")
        sim.run(request(), enabled(), now=100)
        for task in ("status", "cancel"):
            result = sim.run(request(task=task), enabled(), now=105)
            self.assertEqual((result.actual, sim.local.calls, sim.cloud.calls), ("rules", 0, 1))

    def test_unverified_fields_cannot_bypass_the_current_policy(self):
        sim = router.Simulation(budget=10)
        for req, policy in (
            (request(), enabled().model_copy(update={"approved": "no"})),
            (request().model_copy(update={"task": "unknown"}), enabled()),
            (request().model_copy(update={"max_cost": -1}), enabled()),
        ):
            with self.subTest(policy=policy, req=req), self.assertRaises(ValidationError):
                sim.run(req, policy, now=100)
        self.assertEqual((sim.cloud.calls, sim.local.calls, sim.remaining), (0, 0, 10))

    def test_preview_runs_only_named_synthetic_cases(self):
        output = StringIO()
        with redirect_stdout(output):
            router.demo(["offline", "private", "refused"])
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        for line, reason, counts in zip(lines, ("离线", "私有", "拒绝"),
                                        ("本地 1，云端 0", "本地 1，云端 0", "本地 0，云端 1")):
            self.assertIn(reason, line)
            self.assertIn(counts, line)
        with self.assertRaises(SystemExit):
            router.demo(["unknown"])
