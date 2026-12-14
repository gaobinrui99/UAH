"""Bounded, in-memory A0 context for synthetic tasks. No device or model access."""
from __future__ import annotations

from collections.abc import Callable
from threading import Lock
import time
from typing import Annotated

from pydantic import Field

from . import goals
from .settings import Strict


Revision = Annotated[int, Field(ge=0, le=2**63 - 1)]
Timestamp = Annotated[int, Field(ge=0, le=2**63 - 1)]
HISTORY_LIMIT = 8


class RevisionConflict(ValueError):
    """Reload the current task before trying another update."""


class Scope(Strict):
    """Opaque identifiers supplied by the trusted caller, never parsed from chat."""
    subject_id: goals.TargetId
    session_id: goals.TargetId
    task_id: goals.TargetId


class Evidence(Strict):
    """A reference scoped to the revision that requested it. Times are Unix seconds."""
    scope: Scope
    revision: Revision
    target_id: goals.TargetId
    evidence_id: goals.TargetId
    observed_at: Timestamp
    expires_at: Timestamp


class Snapshot(Strict):
    scope: Scope
    revision: Revision = 0
    goal: goals.GoalDraft | None = None
    active: Evidence | None = None
    history: tuple[Evidence, ...] = Field(default=(), max_length=HISTORY_LIMIT)


class _Task(Strict):
    candidates: tuple[goals.Candidate, ...] = Field(max_length=16)
    snapshot: Snapshot


def _history(state: Snapshot, ref: Evidence) -> tuple[Evidence, ...]:
    return (*state.history, ref)[-HISTORY_LIMIT:]


def _turn(task: _Task, text: str) -> Snapshot:
    state = task.snapshot
    last = state.goal
    prior = None
    if last:
        # Only read-only questions carry over. Never infer approval from earlier turns.
        prior = goals.PriorSelection(target_id=last.target_id)
        if last.intent in ("diagnose", "status", "history", "advice"):
            prior = goals.PriorSelection(target_id=last.target_id, intent=last.intent,
                                         question=last.previous_question or last.utterance)
    goal = goals.interpret(goals.GoalRequest(
        utterance=text, candidates=task.candidates, context=prior,
        constraints=last.constraints if last else goals.Constraints(),
    ))
    active, history = state.active, state.history
    if active and (active.target_id != goal.target_id or goal.constraints.no_new_read):
        active, history = None, _history(state, active)
    return Snapshot(scope=state.scope, revision=state.revision + 1, goal=goal,
                    active=active, history=history)


def _observe(state: Snapshot, ref: Evidence, now: float) -> Snapshot:
    if ref.scope != state.scope:
        raise PermissionError("foreign evidence")
    if ref.revision != state.revision:
        raise RevisionConflict("evidence belongs to a different revision")
    goal = state.goal
    if (not goal or goal.target_id != ref.target_id or goal.constraints.no_new_read
            or goal.clarification or goal.intent not in ("diagnose", "status", "advice")):
        raise ValueError("evidence does not match the current goal")
    if ref.observed_at > now or ref.expires_at <= ref.observed_at:
        raise ValueError("invalid observation interval")
    active, history = state.active, state.history
    if ((active and active.evidence_id == ref.evidence_id)
            or any(old.evidence_id == ref.evidence_id for old in history)):
        raise ValueError("duplicate evidence")
    if ref.expires_at <= now or (active and ref.observed_at <= active.observed_at):
        history = _history(state, ref)
    else:
        if active:
            history = _history(state, active)
        active = ref
    return Snapshot(scope=state.scope, revision=state.revision + 1, goal=goal,
                    active=active, history=history)


class ContextStore:
    def __init__(self, *, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = Lock()
        self._owners: dict[str, str] = {}
        self._tasks: dict[Scope, _Task] = {}

    def start(self, scope: Scope, candidates: tuple) -> Snapshot:
        with self._lock:
            owner = self._owners.get(scope.session_id)
            if owner is not None and owner != scope.subject_id:
                raise PermissionError("invalid context")
            if scope in self._tasks:
                raise RevisionConflict("task already exists")
            task = _Task(candidates=candidates, snapshot=Snapshot(scope=scope))
            if len({c.target_id for c in task.candidates}) != len(task.candidates):
                raise ValueError("duplicate candidate ID")
            self._owners[scope.session_id] = scope.subject_id
            self._tasks[scope] = task
            return task.snapshot

    def _get(self, scope: Scope, now: float) -> _Task:
        task = self._tasks.get(scope)
        if task is None:
            raise PermissionError("invalid context")
        state = task.snapshot
        if state.active and state.active.expires_at <= now:
            # Expiration is derived from time, not a new user event. Persist the
            # demotion so a clock adjustment cannot reactivate an expired reference.
            expired = Snapshot(scope=scope, revision=state.revision, goal=state.goal,
                               history=_history(state, state.active))
            task = _Task(candidates=task.candidates, snapshot=expired)
            self._tasks[scope] = task
        return task

    def read(self, scope: Scope) -> Snapshot:
        with self._lock:
            return self._get(scope, self._clock()).snapshot

    def apply(self, scope: Scope, revision: int, event: str | Evidence) -> Snapshot:
        """Atomically accept a user utterance or an independently scoped reference."""
        with self._lock:
            now = self._clock()
            task = self._get(scope, now)
            if type(revision) is not int or revision != task.snapshot.revision:
                raise RevisionConflict("invalid revision")
            if isinstance(event, str):
                state = _turn(task, event)
            elif isinstance(event, Evidence):
                state = _observe(task.snapshot, event, now)
            else:
                raise ValueError("unsupported context event")
            self._tasks[scope] = _Task(candidates=task.candidates, snapshot=state)
            return state
