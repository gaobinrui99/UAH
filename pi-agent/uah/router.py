"""A0-15-1. Provider-independent decisions and an in-memory simulation only."""
from __future__ import annotations

import sys
from threading import Lock
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from . import models
from .context import Revision, Scope, Timestamp
from .goals import Constraints
from .settings import Strict


Units = Annotated[int, Field(gt=0)]
Path = Literal["rules", "local", "cloud", "clarify", "stop"]
CORE = ("list", "status", "permission", "cancel", "control", "budget")
LABELS = dict(rules="核心规则", local="模拟本地", cloud="模拟云端", clarify="补问", stop="停止")
ERRORS = {
    "network": "网络不可达，确认未送达。",
    "timeout": "等待回包超时，不自动重试。",
    "rate_limit": "请求被限流，稍后可再评估。",
    "exhausted": "提供方额度已耗尽。",
    "unavailable": "服务不可用，稍后可再评估。",
    "malformed": "输出格式、引用或结论未通过核验。",
    "refused": "提供方拒绝，已终止该请求，禁止转发。",
}


class Request(Strict):
    """Synthetic inputs supplied by the core. No free-form prompts or authorization."""
    v: int = Field(default=1, ge=1, le=1)
    scope: Scope
    revision: Revision
    deadline: Timestamp
    task: Literal["list", "status", "permission", "cancel", "control", "budget",
                  "unclear", "out_of_scope", "explain", "analysis", "compare"]
    constraints: Constraints = Constraints()
    privacy: Literal["private", "public"] = "private"
    retrieval: Literal["missing", "conflict", "sufficient", "partial"] = "missing"
    evidence: models.Observation | None = None
    max_cost: Units | None = None


class Policy(Strict):
    """Current simulation switches and approvals, separate from the task."""
    local_enabled: bool = False
    local_ready: bool = False
    local_capable: bool = False
    cloud_enabled: bool = False
    cloud_capable: bool = False
    online: bool = False
    approved: bool = False
    redacted: bool = False
    per_call_cap: Units | None = None


class Decision(Strict):
    path: Path
    reason: str
    constraints: Constraints
    reserve: int = Field(default=0, ge=0)


def decide(req: Request, policy: Policy, *, now: int, remaining: int | None) -> Decision:
    """Preview only. The simulation re-evaluates the gates when it can reserve funds."""
    req, policy = _validated(req, policy)
    return _decide(req, policy, now, remaining)


def _validated(req, policy):
    # model_copy(update=...) can bypass strict field checks, including in nested objects.
    return (Request.model_validate(req.model_dump(warnings=False)),
            Policy.model_validate(policy.model_dump(warnings=False)))


def _decide(req: Request, policy: Policy, now: int, remaining: int | None) -> Decision:
    def choose(path: Path, reason: str, reserve=0):
        limits = Constraints(local_only=path != "cloud", no_new_read=True)
        return Decision(path=path, reason=reason, constraints=limits, reserve=reserve)

    if req.task in CORE:
        return choose("rules", "由核心处理，不让模型猜测状态或决定权限。")
    if req.deadline <= now:
        return choose("stop", "任务已过期。")
    if req.task == "out_of_scope":
        return choose("stop", "请求超出允许范围。")
    if req.task == "unclear":
        return choose("clarify", "请先说明要解决的问题。")
    if req.retrieval == "conflict":
        return choose("clarify", "依据互相冲突，请核对来源。")
    if req.retrieval == "missing" or req.evidence is None:
        return choose("clarify", "缺少可核对的依据，请先补充资料。")
    if req.retrieval == "sufficient" and req.task != "compare":
        return choose("rules", "已有资料足够，直接引用本地依据。")

    def local(reason: str):
        if not policy.local_enabled:
            return choose("rules", reason + "本地模型已关闭。")
        if not policy.local_capable:
            return choose("rules", reason + "本地解释能力未核准。")
        if not policy.local_ready:
            return choose("rules", reason + "本地资源不足。")
        return choose("local", reason + "只在本地解释已有依据。")

    if req.constraints.local_only or req.privacy != "public":
        return local("用户限定本机或资料为私有。")
    if req.task == "explain":
        return local("简短解释无需云端。")
    if not policy.online:
        return local("当前离线。")
    if not policy.cloud_enabled or not policy.cloud_capable:
        return local("云端未启用或能力未核准。")
    if not policy.approved or not policy.redacted:
        return local("外发未获批或脱敏未通过。")
    if req.max_cost is None or policy.per_call_cap is None or type(remaining) is not int:
        return local("费用上限或剩余额度未知。")
    if req.max_cost > min(policy.per_call_cap, remaining):
        return local("单次上限或剩余额度不足。")
    return choose("cloud", "公开分析或对照已获准，仅允许一次模拟咨询。", req.max_cost)


class Result(Strict):
    decision: Decision
    actual: Path
    explanation: models.Explanation | None = None
    error: str | None = None
    charged: int | None = 0
    held: int = 0
    sent_external: Literal[False] = False

    def display(self):
        path = LABELS[self.decision.path]
        if self.actual != self.decision.path:
            path += " → " + LABELS[self.actual]
        fee = f"待核 {self.held}" if self.charged is None else f"结算 {self.charged}"
        return (f"[模拟] {path} · {self.decision.reason}{ERRORS.get(self.error, '')}"
                f" 预留 {self.decision.reserve}，{fee}（模拟单位）· 未外发")


class _Fake:
    def __init__(self, scenario):
        self.scenario = scenario
        self.calls = 0

    def reply(self, sample: models.Request):
        self.calls += 1
        if self.scenario in ERRORS and self.scenario != "malformed":
            return self.scenario
        return models.mock_reply(sample, self.scenario)


class Simulation:
    """One in-memory run. Only synthetic providers are available."""
    def __init__(self, *, budget=None, local="ok", cloud="ok", receipt=None):
        if budget is not None and (type(budget) is not int or budget < 0):
            raise ValueError("invalid simulation budget")
        self.remaining = budget
        self.local = _Fake(local)
        self.cloud = _Fake(cloud)
        self.receipt = receipt
        self._lock = Lock()
        self._attempted: set[tuple[Scope, int]] = set()
        self._refused: set[Scope] = set()

    def run(self, req: Request, policy: Policy, *, now: int) -> Result:
        # The fake is synchronous and memory-only. Never hold this lock across real I/O.
        with self._lock:
            req, policy = _validated(req, policy)
            decision = _decide(req, policy, now, self.remaining)
            if req.task in CORE:
                return Result(decision=decision, actual="rules")
            key = req.scope, req.revision
            if req.scope in self._refused or key in self._attempted:
                reason = ("此前已被拒绝，禁止转发。" if req.scope in self._refused
                          else "该任务修订已尝试过模型，不再重试。")
                stop = Decision(path="stop", reason=reason,
                                constraints=Constraints(local_only=True, no_new_read=True))
                return Result(decision=stop, actual="stop")
            if decision.path in ("clarify", "stop"):
                return Result(decision=decision, actual=decision.path)

            sample = models.Request(task_id=req.scope.task_id, deadline=req.deadline,
                                    evidence=req.evidence,
                                    route="rules" if decision.path == "rules" else "mock")
            baseline = models.rules(sample)
            if decision.path == "rules":
                return Result(decision=decision, actual="rules", explanation=baseline)

            self._attempted.add(key)
            if decision.path == "cloud":
                self.remaining -= decision.reserve
                reply = self.cloud.reply(sample)
            else:
                reply = self.local.reply(sample)

            charged, held = self._settle(decision.reserve, reply)
            if reply == "refused":
                self._refused.add(req.scope)
                return Result(decision=decision, actual="stop", error=reply, charged=charged, held=held)
            if isinstance(reply, str):
                error = reply
            else:
                try:
                    candidate = models.Explanation.model_validate(reply)
                except ValidationError:
                    candidate = None
                # The A0 contract fixes the supported inference, task, evidence and zero actions.
                if candidate == baseline:
                    return Result(decision=decision, actual=decision.path, explanation=candidate,
                                  charged=charged, held=held)
                error = "malformed"
            return Result(decision=decision, actual="rules", explanation=baseline,
                          error=error, charged=charged, held=held)

    def _settle(self, reserve, reply):
        if not reserve:
            return 0, 0
        # Only a confirmed pre-send failure proves zero cost without a receipt.
        amount = 0 if reply == "network" else self.receipt
        if type(amount) is not int or not 0 <= amount <= reserve:
            return None, reserve
        self.remaining += reserve - amount
        return amount, 0


def demo(cases):
    """Run named synthetic examples, each with its own budget."""
    options = ("public", "offline", "private", "busy", "budget", *ERRORS)
    for name in cases or options:
        if name not in options:
            raise SystemExit("可选模拟场景 " + " / ".join(options))
        req = Request(scope=dict(subject_id="alice", session_id="demo", task_id="T1"),
                      revision=1, task="explain" if name == "busy" else "analysis",
                      privacy="private" if name == "private" else "public",
                      retrieval="partial", deadline=150, max_cost=6,
                      evidence=dict(evidence_id="E1", state="stopped", reason="no_paper"))
        flags = Policy(local_enabled=True, local_ready=name != "busy", local_capable=True,
                       online=name != "offline", cloud_enabled=True, cloud_capable=True,
                       approved=True, redacted=True, per_call_cap=6)
        sim = Simulation(budget=5 if name == "budget" else 10, cloud=name if name in ERRORS else "ok",
                         receipt=2 if name == "public" else None)
        result = sim.run(req, flags, now=100)
        print(f"{name}  {result.display()} · 调用次数 本地 {sim.local.calls}，云端 {sim.cloud.calls}")


if __name__ == "__main__":
    demo(sys.argv[1:])
