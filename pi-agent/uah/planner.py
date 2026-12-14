"""A0 offline planner. All steps describe a proposal, none can be dispatched."""
from __future__ import annotations

from collections.abc import Callable
import time

from pydantic import Field

from .context import ContextStore, Scope, Snapshot
from .contracts import Plan, Step
from .goals import Constraints, TargetId
from .knowledge import Index, Query
from .settings import Strict


# The only recognized actions and versions. No callable or transport is registered.
_TOOLS = {
    "clarify": dict(tool_version="1", output="answer", timeout_s=30,
                    reason="继续前还缺一项信息。", impact="只提出一个问题，不读取设备。",
                    verify="回答必须明确且属于当前任务。", stop_if="问完即停，等待用户回答。"),
    "check_target": dict(tool_version="1", output="checked_target", timeout_s=3,
                         reason="先确认选中的打印机，避免串用其他设备的资料。", impact="只核对模拟登记。",
                         verify="目标编号与登记唯一对应。", stop_if="目标缺失、重复或已更改。"),
    "check_sources": dict(tool_version="1", output="checked_sources", timeout_s=5,
                          reason="先确认手册对状态字段的解释是否适用。", impact="仅核对本地资料。",
                          verify="逐段核对版本、可见性、出处及原文。", stop_if="资料已撤下、失效或相互冲突。"),
    "read_status": dict(tool_version="2", output="observation", timeout_s=10,
                        reason="需要本次状态和原因，才能区分缺纸与其他故障。",
                        impact="只提出读取建议，尚未访问设备，不修改设置。",
                        verify="核对目标、状态、原因、时间及来源。缺项保留未知。",
                        stop_if="用户取消、未确认、许可撤销、来源失效或超时即停止，不重试。"),
    "explain": dict(tool_version="1", output="explanation", timeout_s=5,
                    reason="区分可核对的事实、历史和仍待确认的内容。", impact="仅整理解释，不操作设备。",
                    verify="逐条核对依据，不把历史或手册默认值当成实读。",
                    stop_if="给出说明后停止。依据不足标为未知，不自动复测。"),
}

_QUESTIONS = {
    "which_device": "你指的是哪台打印机？",
    "what_goal": "你想了解什么？",
    "what_to_explain": "想让我解释哪段内容？",
    "provide_source": "没有适用的资料，能提供相应的手册段落吗？",
    "provide_history": "没有这台设备的历史引用，能提供上次的结果吗？",
    "provide_observation": "不会新增读取，能提供已有的状态记录吗？",
    "missing_source": "这台设备没有可用的模拟状态来源，能提供已有记录吗？",
    "source_conflict": "资料有冲突，能确认适用的版本吗？",
    "suggestion_blocked": "当前不能建议读取，要改为只解释已有资料吗？",
}


class MockCatalog(Strict):
    """Per-task simulation inputs from the caller. IDs only, no real endpoints."""
    registered: tuple[TargetId, ...] = Field(default=(), max_length=16)
    status_sources: tuple[TargetId, ...] = Field(default=(), max_length=16)
    may_suggest: bool = False
    sources_conflict: bool = False


class TaskCancelled(ValueError):
    """The current planning session has been closed by the caller."""


class Planner:
    """One local instance per task. Review against the live store, never a caller's snapshot."""
    def __init__(self, scope: Scope, store: ContextStore, index: Index, *,
                 clock: Callable[[], float] = time.time):
        self._scope = scope
        self._store = store
        self._index = index
        self._clock = clock
        self._issued: Plan | None = None
        self._proposal_no = 0
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self._issued = None

    def _snapshot(self) -> Snapshot:
        if self._cancelled:
            raise TaskCancelled("task cancelled")
        return self._store.read(self._scope)

    def draft(self, catalog: MockCatalog) -> Plan:
        state = self._snapshot()
        self._issued = None
        self._proposal_no += 1
        plan = self._compose(state, catalog, int(self._clock()) + 60)
        plan.check_graph()
        self._issued = plan
        return plan

    def review(self, candidate: Plan | dict, catalog: MockCatalog) -> Plan:
        """Reject stale, altered or out-of-scope proposals. This grants no authority."""
        state = self._snapshot()
        data = candidate.model_dump() if isinstance(candidate, Plan) else candidate
        plan = Plan.model_validate(data)
        plan.check_graph()
        if plan.scope != self._scope or plan.revision != state.revision:
            raise ValueError("scope or revision changed")
        if self._issued != plan:
            raise ValueError("unissued or altered plan")
        if self._clock() >= plan.deadline:
            self._issued = None
            raise ValueError("plan expired")
        # Rebuild against current restrictions, evidence and visible sources.
        # Once invalidated, a proposal cannot revive if a flag is later restored.
        self._issued = None
        if plan != self._compose(state, catalog, plan.deadline):
            raise ValueError("plan prerequisites changed")
        self._issued = plan
        return plan

    def _compose(self, state: Snapshot, catalog: MockCatalog, deadline: int) -> Plan:
        goal = state.goal
        target = goal.target_id if goal else None
        base = dict(v=1, scope=state.scope, revision=state.revision, target_id=target,
                    proposal_no=self._proposal_no,
                    intent=goal.intent if goal else "unknown", deadline=deadline,
                    constraints=goal.constraints if goal else Constraints())
        steps = []

        def add(tool, inputs, deps=()):
            steps.append(Step(number=len(steps) + 1, tool=tool, inputs=inputs,
                              depends_on=deps, max_attempts=1, **_TOOLS[tool]))

        def ask(question):
            add("clarify", ("goal",))
            return Plan(**base, path="clarify", question=question, summary=_QUESTIONS[question],
                        success="确认缺失信息后再规划。", steps=tuple(steps), evidence=None, citations=())

        if not goal or goal.clarification:
            return ask(goal.clarification if goal else "what_goal")
        if goal.intent == "change":
            add("explain", ("goal",))
            return Plan(**base, path="explain", question=None, summary="重启超出只读范围，不会执行。",
                        success="说明只读限制后停止。", steps=tuple(steps), evidence=None, citations=())
        if goal.intent != "learn" and catalog.registered.count(target) != 1:
            return ask("which_device")
        if catalog.sources_conflict:
            return ask("source_conflict")

        citations = ()
        evidence = None
        suggest = False
        if goal.intent == "history":
            records = [ref for ref in state.history
                       if ref.scope == state.scope and ref.target_id == target]
            if not records:
                return ask("provide_history")
            evidence = max(records, key=lambda ref: ref.observed_at)
            summary = "只解释该设备的历史记录，当前状态未知。"
            inputs = ("history",)
        elif goal.intent == "learn":
            citations = self._lookup(state)
            if not citations:
                return ask("provide_source")
            summary = "根据手册解释术语，无法据此确认当前状态。"
            inputs = ("checked_sources",)
        elif goal.constraints.no_new_read:
            return ask("provide_observation")
        elif state.active:
            evidence = state.active
            if (evidence.scope != state.scope or evidence.target_id != target
                    or not evidence.observed_at <= self._clock() < evidence.expires_at):
                raise ValueError("invalid evidence")
            base["deadline"] = min(deadline, evidence.expires_at)
            summary = "已有本次证据引用，核对后解释，无需再次读取。"
            inputs = ("evidence",)
        else:
            if not catalog.may_suggest:
                return ask("suggestion_blocked")
            if catalog.status_sources.count(target) != 1:
                return ask("missing_source")
            citations = self._lookup(state)
            summary = "当前状态未知。建议先确认目标和读取范围，获得有效结果后再解释。"
            inputs = ("observation",)
            suggest = True

        if target:
            add("check_target", ("target",))
        if citations:
            add("check_sources", ("citations",), (1,) if target else ())
        if suggest:
            add("read_status", ("checked_target",), tuple(s.number for s in steps))
        add("explain", inputs, (steps[-1].number,))
        return Plan(**base, path="suggest_read" if suggest else "explain", question=None,
                    citations=citations, evidence=evidence, summary=summary,
                    success="说明依据与未知项，等待用户决定是否复测。", steps=tuple(steps))

    def _lookup(self, state: Snapshot):
        text = state.goal.previous_question or state.goal.utterance
        # The synthetic catalog is printer-only. Disambiguate “停了” without
        # inferring a cause or taking words from the device description.
        if state.goal.intent == "diagnose" and "打印" not in text:
            text = "打印机 " + text
        # Never trim away qualifiers to fit the smaller retrieval budget.
        if len(text) > 256:
            return ()
        query = Query(question=text, subject_id=state.scope.subject_id,
                      tool="printer.status", tool_version=_TOOLS["read_status"]["tool_version"])
        return self._index.search(query).hits


def demo():
    """Preview a fixed synthetic proposal and prove cancellation is terminal."""
    from .knowledge.samples import PASSAGES

    scope = Scope(subject_id="alice", session_id="demo", task_id="printer")
    store = ContextStore()
    store.start(scope, (dict(target_id="P1", alias="书房"), dict(target_id="P2", alias="客厅")))
    request = "书房那台怎么又停了"
    store.apply(scope, 0, request)
    catalog = MockCatalog(registered=("P1", "P2"), status_sources=("P1",), may_suggest=True)
    with Index(PASSAGES) as index:
        planner = Planner(scope, store, index)
        plan = planner.review(planner.draft(catalog), catalog)
        print(f"[模拟] {request}（{plan.target_id}）")
        print(plan.summary)
        for step in plan.steps:
            print(f"{step.number}. {step.reason} {step.impact}")
            print(f"   停止条件 · {step.stop_if}")
        planner.cancel()
        try:
            planner.draft(catalog)
        except TaskCancelled:
            print("[模拟] 已取消。未生成后续步骤，未读取设备。")
        else:
            raise AssertionError("cancelled task continued")


if __name__ == "__main__":
    demo()
