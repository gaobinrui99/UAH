"""Offline A0 explanation contract. There is no transport or action executor here."""
from __future__ import annotations

import time
from typing import Literal

from pydantic import Field, ValidationError

from .settings import Strict


class Observation(Strict):
    evidence_id: str = Field(min_length=1, max_length=64)
    state: Literal["idle", "stopped", "processing"]
    reason: Literal["no_paper", "unknown"]


class ExplanationRequest(Strict):
    v: Literal[1] = 1
    task_id: str = Field(min_length=1, max_length=64)
    intent: Literal["explain"] = "explain"
    language: Literal["zh"] = "zh"
    evidence: Observation
    allowed_actions: tuple[()] = ()
    deadline: int


class Request(ExplanationRequest):
    route: Literal["rules", "mock"]


class Explanation(Strict):
    task_id: str
    evidence_id: str
    inference: Literal["paper_possible", "unknown"]
    suggestion: Literal["check_tray", "ask_user"]
    clarify: bool
    action: None = None


class Record(Strict):
    task_id: str
    requested: Literal["rules", "mock"]
    actual: Literal["rules", "mock"]
    template: Literal["explain-v1"] = "explain-v1"
    model: Literal["mock-v1"] | None
    elapsed_ms: int
    tokens: None = None
    error: str | None
    sent_external: Literal[False] = False


class Result(Strict):
    facts: Observation
    explanation: Explanation
    record: Record

    def display(self):
        state = {"idle": "空闲", "stopped": "已停止", "processing": "处理中"}[self.facts.state]
        reason = "缺纸" if self.facts.reason == "no_paper" else "原因未知"
        advice = ("缺纸可能导致停机。请检查纸盒，再复测。" if
                  self.explanation.inference == "paper_possible" else "暂时无法判断原因，请补充信息。")
        fallback = f"（{self.record.error}，已使用规则）" if self.record.error else ""
        return (f"[模拟] {state} / {reason} · 证据 {self.facts.evidence_id}\n"
                f"{advice}\n来源 {self.record.actual}{fallback} · 未外发")


def rules(req):
    paper = req.evidence.state == "stopped" and req.evidence.reason == "no_paper"
    return Explanation(task_id=req.task_id, evidence_id=req.evidence.evidence_id,
                       inference="paper_possible" if paper else "unknown",
                       suggestion="check_tray" if paper else "ask_user", clarify=not paper)


def mock_reply(req, scenario):
    if scenario == "timeout":
        raise TimeoutError
    reply = rules(req).model_dump()
    changes = {
        "ok": {},
        "malformed": {"clarify": "no"},
        "fabricated": {"evidence_id": "not-this-evidence"},
        "wrong_task": {"task_id": "other-task"},
        "action": {"action": "unapproved"},
        "extra": {"unexpected": True},
        "unsupported": {"inference": "paper_possible"},
    }
    return {**reply, **changes[scenario]}


def explain(req: Request, *, scenario="ok") -> Result:
    start = time.monotonic()
    answer = rules(req)
    error = None
    attempted = False
    if req.deadline <= time.time():
        error = "请求已过期"
    elif req.route == "mock":
        attempted = True
        try:
            parsed = Explanation.model_validate(mock_reply(req, scenario))
            if parsed.task_id != req.task_id or parsed.evidence_id != req.evidence.evidence_id:
                error = "证据或任务不匹配"
            elif parsed != answer:
                error = "结论缺少依据"
            else:
                answer = parsed
        except TimeoutError:
            error = "模型超时"
        except (ValidationError, KeyError):
            error = "模型结果不符合合同"
    record = Record(task_id=req.task_id, requested=req.route,
                    actual="mock" if attempted and not error else "rules",
                    model="mock-v1" if attempted else None, error=error,
                    elapsed_ms=int((time.monotonic() - start) * 1000))
    return Result(facts=req.evidence, explanation=answer, record=record)


def demo():
    sample = Observation(evidence_id="sample-01", state="stopped", reason="no_paper")
    for route, case in (("rules", "ok"), ("mock", "ok"), ("mock", "timeout")):
        req = Request(task_id="demo-" + route + "-" + case, route=route,
                      deadline=int(time.time()) + 30, evidence=sample)
        print(explain(req, scenario=case).display())


if __name__ == "__main__":
    demo()
