"""Offline goal drafts for the A0 printer examples. No authority or device access."""
from __future__ import annotations

import re
import sys
import time
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from . import models
from .settings import Strict


TargetId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")]
Utterance = Annotated[str, Field(max_length=512, pattern=r"\S")]
Intent = Literal["diagnose", "status", "history", "advice", "change", "learn",
                 "explain", "follow_up", "unknown"]
Outcome = Literal["explain_cause", "verify_current", "explain_history", "assess_need",
                  "out_of_scope", "explain_concept", "clarify", "unknown"]
Question = Literal["which_device", "what_to_explain", "what_goal"]


class Candidate(Strict):
    target_id: TargetId
    alias: str = Field(pattern=r"^[\u4e00-\u9fffA-Za-z0-9_-]{1,32}$")
    # Untrusted metadata. Never included in the text to interpret or in a draft.
    description: str = Field(default="", max_length=1024)


class Constraints(Strict):
    # False means no such restriction was expressed. It never grants permission.
    local_only: bool = False
    no_new_read: bool = False


class PriorSelection(Strict):
    """A caller-supplied selection or a pending question with no target yet."""
    target_id: TargetId | None
    intent: Literal["diagnose", "status", "history", "advice"] | None = None
    question: Utterance | None = None


class GoalRequest(Strict):
    v: int = Field(default=1, ge=1, le=1)
    utterance: Utterance
    candidates: tuple[Candidate, ...] = Field(max_length=16)
    constraints: Constraints = Constraints()
    context: PriorSelection | None = None


class GoalDraft(Strict):
    v: int = Field(ge=1, le=1)
    utterance: Utterance
    intent: Intent
    target_id: TargetId | None
    previous_question: Utterance | None
    clarification: Question | None
    expected_outcome: Outcome
    constraints: Constraints


# Only the optional device reference is captured. Match a whole utterance so
# unrelated text containing a keyword cannot silently select a printer.
_PATTERNS: tuple[tuple[Intent, str], ...] = (
    ("learn", r"(?:手册|说明书).+?(?:什么意思|怎么理解)"),
    ("follow_up", r"(它|那台|这台)呢"),
    ("follow_up", r"还是(它|那台|这台)"),
    ("history", r"(?:只|仅)?(?:解释|看)(.*?)上次的?(?:结果|记录|状态)"),
    ("explain", r"(?:只|仅)?解释"),
    ("advice", r"(?:是不是要|要不要|是否需要|需不需要)重启(.*)"),
    ("advice", r"重启(.*?)吗"),
    ("change", r"重启(.*)"),
    ("diagnose", r"(.*?)(?:怎么|为什么)?又?(?:停了|打不出来了?|不出纸了?|不能打印了?)"),
    ("status", r"那?(.*?)现在(?:空闲吗|怎么样|什么状态)"),
    ("status", r"(?:查看|查询|查|看看)(?:一下)?(.*?)(?:的?状态)?"),
)
_OUTCOMES: dict[Intent, Outcome] = {
    "diagnose": "explain_cause", "status": "verify_current", "history": "explain_history",
    "advice": "assess_need", "change": "out_of_scope", "learn": "explain_concept",
}
_NEGATIVE = r"(?:别|不要|不用|禁止|不再|不)"
_LOCAL = rf"(?:(?:只|仅)(?:在|限)(?:本机|本地)|{_NEGATIVE}(?:外发|联网)|离线)"
_NO_READ = rf"{_NEGATIVE}(?:查询?|读取?)"


def _parse(text: str) -> tuple[Intent, str]:
    text = re.sub(rf"^(?:请|帮我|麻烦|{_LOCAL})+", "", text)
    text = re.sub(rf"(?:{_NO_READ}|{_LOCAL})$", "", text)
    for intent, pattern in _PATTERNS:
        match = re.fullmatch(pattern, text)
        if match:
            return intent, match[1] if match.lastindex else ""
    return "unknown", ""


def _resolve(req: GoalRequest, reference: str) -> str | None:
    if reference in ("", "它", "这台", "那台", "打印机"):
        if req.context and any(c.target_id == req.context.target_id for c in req.candidates):
            return req.context.target_id
        return None
    # An explicit name always takes precedence over an earlier selection.
    suffixes = ("", "那台", "这台", "打印机", "那台打印机", "这台打印机")
    matches = [c.target_id for c in req.candidates
               if reference.startswith(c.alias) and reference[len(c.alias):] in suffixes]
    return matches[0] if len(matches) == 1 else None


def _rules(req: GoalRequest) -> GoalDraft:
    if len({c.target_id for c in req.candidates}) != len(req.candidates):
        raise ValueError("duplicate candidate ID")
    text = re.sub(r"[\s，,。？！?!]", "", req.utterance)
    intent, reference = _parse(text)
    # A bare room name can answer a clarification or change the selected room.
    if intent == "unknown" and any(text == c.alias for c in req.candidates):
        intent, reference = "follow_up", text
    target = previous = question = None
    if intent == "unknown":
        question = "what_goal"
    elif intent == "explain":
        question = "what_to_explain"
    elif intent != "learn":
        target = _resolve(req, reference)
        if target is None and intent != "change":
            question = "which_device"
        if intent == "follow_up":
            prior = req.context
            if prior and prior.intent and prior.question and (target or prior.target_id is None):
                intent = prior.intent
                if prior.target_id in (None, target):
                    previous = prior.question
            elif target:
                question = "what_goal"

    limits = Constraints(
        local_only=req.constraints.local_only or bool(re.search(_LOCAL, text)),
        no_new_read=req.constraints.no_new_read or intent == "history"
        or bool(re.search(rf"{_NO_READ}|(?:只|仅)解释", text)),
    )
    outcome = "clarify" if question else _OUTCOMES[intent]
    if outcome == "verify_current" and limits.no_new_read:
        outcome = "unknown"
    return GoalDraft(v=1, utterance=req.utterance, intent=intent, target_id=target,
                     previous_question=previous, clarification=question,
                     expected_outcome=outcome, constraints=limits)


def interpret(req: GoalRequest, *, route: Literal["rules", "mock"] = "rules",
              mock_reply: dict | None = None) -> GoalDraft:
    """Replay an untrusted fixture only if it agrees with the entire local draft."""
    expected = _rules(req)
    if route == "rules" and mock_reply is None:
        return expected
    if route != "mock" or not isinstance(mock_reply, dict):
        raise ValueError("expected local rules or an explicit mock reply")
    reply = GoalDraft.model_validate(mock_reply)
    if reply != expected:
        raise ValueError("mock reply conflicts with the local goal")
    return reply


_PRINTERS = (Candidate(target_id="P1", alias="书房"), Candidate(target_id="P2", alias="客厅"))


def preview(text: str) -> str:
    """Show the draft for the two fictional printers without supplying evidence."""
    draft = interpret(GoalRequest(utterance=text, candidates=_PRINTERS))
    messages = {
        "which_device": "你指的是书房还是客厅的打印机？",
        "what_to_explain": "你想让我解释哪段内容？",
        "what_goal": "你想了解什么？",
        "explain_cause": "想查明原因。还没有证据，原因未知。",
        "verify_current": "想确认当前状态。需要新证据，当前状态未知。",
        "explain_history": "只解释上次的结果。请提供那次记录。",
        "assess_need": "想判断是否需要重启。不会执行重启。",
        "out_of_scope": "重启超出只读范围，不会执行。",
        "explain_concept": "想了解手册里的概念。手册不能证明当前状态。",
        "unknown": "当前状态未知。",
    }
    name = next((c.alias + "打印机 · " for c in _PRINTERS if c.target_id == draft.target_id), "")
    limits = ("只在本机处理，不外发。" if draft.constraints.local_only else "")
    if draft.constraints.no_new_read:
        limits += "不读取新数据。"
    return "[模拟] " + name + limits + messages[draft.clarification or draft.expected_outcome]


def demo():
    """Only this fixed example pairs the goal with an existing simulated observation."""
    print(preview("又打不出来了"))
    sample = GoalRequest(utterance="书房打印机怎么又停了", candidates=_PRINTERS)
    draft = interpret(sample)
    if draft.target_id == "P1" and draft.expected_outcome == "explain_cause":
        print("[模拟] 书房打印机 · 使用预置证据解释停机原因")
        req = models.Request(task_id="demo-goal", route="rules", deadline=int(time.time()) + 30,
                             evidence=dict(evidence_id="sample-01", state="stopped", reason="no_paper"))
        print(models.explain(req).display())


def main(args: list[str]):
    if not args:
        demo()
        return
    try:
        print(preview(" ".join(args)))
    except ValidationError:
        raise SystemExit("请输入一条非空问题，最多 512 个字符。") from None


if __name__ == "__main__":
    main(sys.argv[1:])
