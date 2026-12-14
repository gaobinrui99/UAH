"""Deterministic A0-08-2 fixtures using synthetic, task-scoped evidence only."""
from concurrent.futures import ThreadPoolExecutor
import unittest

from pydantic import ValidationError

from test_goals import OfflineTest, PRINTERS, STUDY, LOUNGE
from uah.context import ContextStore, Evidence, RevisionConflict, Scope


ALICE = Scope(subject_id="alice", session_id="first", task_id="print")
BOB = Scope(subject_id="bob", session_id="second", task_id="print")


def evidence(snapshot, name="e1", *, observed=90, expires=120):
    return Evidence(scope=snapshot.scope, revision=snapshot.revision,
                    target_id=snapshot.goal.target_id, evidence_id=name,
                    observed_at=observed, expires_at=expires)


def replay():
    """Interleave the same room changes in two sessions, one step apart."""
    store = ContextStore(clock=lambda: 100)
    for scope in (ALICE, BOB):
        store.start(scope, PRINTERS)
    frames = []
    conflicts = 0

    def step(scope, event):
        state = store.apply(scope, store.read(scope).revision, event)
        frames.append(state)
        return state

    a = step(ALICE, "查书房")
    step(ALICE, evidence(a, "a-study"))
    b = step(BOB, "查书房")
    step(ALICE, "查客厅")
    step(BOB, evidence(b, "b-study"))
    step(ALICE, "还是那台")
    step(BOB, "查客厅")
    for initial in (a, b):
        current = store.read(initial.scope)
        try:
            store.apply(initial.scope, initial.revision, evidence(initial, "delayed"))
        except RevisionConflict:
            conflicts += 1
        if store.read(initial.scope) != current:
            raise AssertionError("stale update changed the snapshot")
    step(BOB, "还是那台")
    for scope, label in ((ALICE, "a"), (BOB, "b")):
        step(scope, evidence(store.read(scope), label + "-old", observed=20, expires=99))
        step(scope, evidence(store.read(scope), label + "-now"))
        step(scope, "它呢")
    return frames, conflicts


class ContextTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.now = 100
        self.store = ContextStore(clock=lambda: self.now)
        self.store.start(ALICE, PRINTERS)

    def test_interleaved_replay_preserves_each_target_and_only_its_evidence(self):
        frames, conflicts = replay()
        self.assertEqual((frames, conflicts), replay())
        self.assertEqual(conflicts, 2)
        for scope, label in ((ALICE, "a"), (BOB, "b")):
            rows = [s for s in frames if s.scope == scope]
            self.assertEqual([s.revision for s in rows], list(range(1, 8)))
            self.assertEqual([s.goal.target_id for s in rows], ["P1", "P1"] + ["P2"] * 5)
            self.assertEqual([s.active.evidence_id if s.active else None for s in rows],
                             [None, label + "-study", None, None, None] + [label + "-now"] * 2)
            self.assertEqual(rows[-1].goal.previous_question, "查客厅")
            self.assertEqual([e.evidence_id for e in rows[-1].history],
                             [label + "-study", label + "-old"])
            for row in rows:
                for ref in row.history + ((row.active,) if row.active else ()):
                    self.assertEqual(ref.scope, scope)

    def test_ambiguous_goal_continues_after_a_room_answer(self):
        initial = self.store.apply(ALICE, 0, "又打不出来了")
        self.assertEqual(initial.goal.clarification, "which_device")
        self.assertIsNone(initial.goal.target_id)
        chosen = self.store.apply(ALICE, 1, "书房")
        self.assertEqual((chosen.goal.target_id, chosen.goal.intent), ("P1", "diagnose"))
        self.assertIsNone(chosen.goal.clarification)
        reply = self.store.apply(ALICE, 2, "它呢")
        self.assertEqual(reply.goal.previous_question, "又打不出来了")
        other = self.store.apply(ALICE, 3, "客厅")
        self.assertEqual((other.goal.target_id, other.goal.intent), ("P2", "diagnose"))
        self.assertEqual(self.store.apply(ALICE, 4, "还是那台").goal.target_id, "P2")

    def test_ambiguous_alias_does_not_reuse_previous_target(self):
        self.store.start(BOB, (STUDY, LOUNGE, dict(STUDY, target_id="P3")))
        self.store.apply(BOB, 0, "查客厅")
        for rev, text in enumerate(("查书房", "它呢"), 1):
            state = self.store.apply(BOB, rev, text)
            self.assertEqual(state.goal.clarification, "which_device")
            self.assertIsNone(state.goal.target_id)

    def test_unresolved_pronoun_does_not_discard_the_pending_question(self):
        self.store.apply(ALICE, 0, "又打不出来了")
        self.assertEqual(self.store.apply(ALICE, 1, "它呢").goal.clarification, "which_device")
        goal = self.store.apply(ALICE, 2, "客厅").goal
        self.assertEqual((goal.intent, goal.previous_question), ("diagnose", "又打不出来了"))

    def test_no_evidence_for_a_change_or_unresolved_goal(self):
        for revision, text in enumerate(("重启书房那台", "它呢")):
            state = self.store.apply(ALICE, revision, text)
            with self.assertRaises(ValueError):
                self.store.apply(ALICE, state.revision, evidence(state))
            self.assertIsNone(self.store.read(ALICE).active)

    def test_no_cross_subject_access_or_session_takeover(self):
        self.store.apply(ALICE, 0, "查书房")
        stolen = Scope(subject_id="bob", session_id="first", task_id="print")
        for action in (lambda: self.store.read(stolen), lambda: self.store.apply(stolen, 1, "它呢"),
                       lambda: self.store.start(stolen, PRINTERS)):
            with self.assertRaises(PermissionError):
                action()
        self.assertEqual(self.store.read(ALICE).revision, 1)

    def test_distinct_tasks_and_sessions_do_not_share_goals(self):
        self.store.apply(ALICE, 0, "只在本机查书房")
        for session, task in (("first", "second"), ("other", "print")):
            scope = Scope(subject_id="alice", session_id=session, task_id=task)
            self.store.start(scope, PRINTERS)
            state = self.store.apply(scope, 0, "它呢")
            self.assertIsNone(state.goal.target_id)
            self.assertFalse(state.goal.constraints.local_only)
        with self.assertRaises(RevisionConflict):
            self.store.start(ALICE, PRINTERS)

    def test_foreign_wrong_target_and_relabelled_old_evidence_rejected(self):
        self.store.start(BOB, PRINTERS)
        a = self.store.apply(ALICE, 0, "查书房")
        b = self.store.apply(BOB, 0, "查书房")
        with self.assertRaises(PermissionError):
            self.store.apply(ALICE, a.revision, evidence(b))
        other = self.store.apply(ALICE, 1, "查客厅")
        with self.assertRaises(ValueError):
            self.store.apply(ALICE, 2, Evidence(**{**evidence(other).model_dump(), "target_id": "P1"}))
        back = self.store.apply(ALICE, 2, "查书房")
        with self.assertRaises(RevisionConflict):
            self.store.apply(ALICE, 3, evidence(a))
        self.assertEqual(self.store.read(ALICE), back)

    def test_evidence_expires_even_without_a_turn_and_never_revives(self):
        a = self.store.apply(ALICE, 0, "查书房")
        self.store.apply(ALICE, 1, evidence(a))
        self.now = 120
        expired = self.store.read(ALICE)
        self.assertIsNone(expired.active)
        self.assertEqual(expired.history, (evidence(a),))
        self.now = 110
        self.assertEqual(self.store.read(ALICE), expired)

    def test_older_sample_cannot_replace_fresher_evidence(self):
        a = self.store.apply(ALICE, 0, "查书房")
        b = self.store.apply(ALICE, 1, evidence(a))
        c = self.store.apply(ALICE, 2, evidence(b, "older", observed=80))
        self.assertEqual(c.active, b.active)
        self.assertEqual(c.history[0].evidence_id, "older")
        for ref in (evidence(c, "future", observed=101), evidence(c, "empty", expires=90),
                    evidence(c, "e1")):
            with self.assertRaises(ValueError):
                self.store.apply(ALICE, 3, ref)
        self.assertEqual(self.store.read(ALICE), c)

    def test_scope_revision_and_events_are_strict(self):
        for revision in (True, "0", -1, 1, 0.0):
            with self.assertRaises((ValueError, RevisionConflict)):
                self.store.apply(ALICE, revision, "查书房")
        with self.assertRaises(ValidationError):
            Scope(**ALICE.model_dump(), approved=True)
        for event in (" ", "查" * 513, {"action": "fake"}, None):
            with self.assertRaises(ValueError):
                self.store.apply(ALICE, 0, event)
        self.assertEqual(self.store.read(ALICE).revision, 0)

    def test_history_is_bounded_and_restrictions_survive_room_changes(self):
        state = self.store.apply(ALICE, 0, "只在本机查书房")
        for i in range(20):
            state = self.store.apply(ALICE, state.revision, evidence(state, f"e{i}", observed=70+i))
        self.assertEqual(len(state.history), 8)
        self.assertEqual(state.active.evidence_id, "e19")
        state = self.store.apply(ALICE, state.revision, "只解释书房上次的结果，别查")
        self.assertIsNone(state.active)
        for text in ("查客厅", "还是那台", "它呢"):
            state = self.store.apply(ALICE, state.revision, text)
            self.assertTrue(state.goal.constraints.local_only)
            self.assertTrue(state.goal.constraints.no_new_read)
            self.assertEqual(state.goal.expected_outcome, "unknown")
        self.assertEqual(len(state.history), 8)
        self.assertEqual(state.history[-1].evidence_id, "e19")
        with self.assertRaises(ValueError):
            self.store.apply(ALICE, state.revision, evidence(state, "new"))

    def test_concurrent_updates_only_one_wins_a_revision(self):
        def attempt(text):
            try:
                self.store.apply(ALICE, 0, text)
                return "accepted"
            except RevisionConflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ("查书房", "查客厅")))
        self.assertCountEqual(results, ["accepted", "conflict"])
        self.assertEqual(self.store.read(ALICE).revision, 1)
