"""A0 candidate plans. No approval, address, arbitrary argument or executor field."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from ..context import Evidence, Revision, Scope, Timestamp
from ..goals import Constraints, Intent, Question, TargetId
from ..knowledge import Citation, Label
from ..settings import Strict


Path = Literal["clarify", "explain", "suggest_read"]
Tool = Literal["check_target", "check_sources", "read_status", "explain", "clarify"]
Port = Literal["goal", "target", "checked_target", "citations", "checked_sources",
               "observation", "history", "evidence", "explanation", "answer"]
Pending = Question | Literal["provide_source", "provide_history", "provide_observation",
                             "missing_source", "source_conflict", "suggestion_blocked"]
Number = Annotated[int, Field(ge=1, le=4)]


class Step(Strict):
    number: Number
    depends_on: tuple[Number, ...] = Field(max_length=3)
    tool: Tool
    tool_version: Label
    inputs: tuple[Port, ...] = Field(min_length=1, max_length=4)
    output: Port
    reason: Label
    impact: Label
    verify: Label
    stop_if: Label
    timeout_s: int = Field(ge=1, le=30)
    max_attempts: int = Field(ge=1, le=1)


class Plan(Strict):
    v: int = Field(ge=1, le=1)
    scope: Scope
    revision: Revision
    proposal_no: int = Field(ge=1)
    intent: Intent
    target_id: TargetId | None
    constraints: Constraints
    path: Path
    question: Pending | None
    citations: tuple[Citation, ...] = Field(max_length=3)
    evidence: Evidence | None
    summary: Label
    success: Label
    deadline: Timestamp
    steps: tuple[Step, ...] = Field(min_length=1, max_length=4)

    def check_graph(self):
        """Require an already ordered DAG, one occurrence of each catalog tool."""
        seen = set()
        tools = set()
        for expected, step in enumerate(self.steps, 1):
            deps = set(step.depends_on)
            if step.number != expected or not deps <= seen or len(deps) != len(step.depends_on):
                raise ValueError("invalid dependency order or cycle")
            if step.tool in tools:
                raise ValueError("repeated tool")
            seen.add(step.number)
            tools.add(step.tool)
