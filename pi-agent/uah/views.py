"""Chinese guided views for the A0 offline simulation."""
from __future__ import annotations

from dataclasses import dataclass
from time import gmtime, strftime
from typing import Literal

from . import models
from .context import Evidence
from .contracts import Plan
from .knowledge import Citation
from .settings import Strict


@dataclass(frozen=True)
class View:
    rows: tuple[tuple[str, str], ...]
    choices: tuple[str, ...] = ()

    def display(self) -> str:
        lines = [f"{label} · {text}" for label, text in self.rows]
        if self.choices:
            lines.append("可选 · " + " / ".join(self.choices))
        return "[模拟] " + "\n       ".join(lines)


class Reading(Strict):
    ref: Evidence
    state: Literal["stopped", "idle"]
    paper: Literal["no_paper", "clear"] | None

    @property
    def stamp(self):
        return strftime("%H:%M", gmtime(self.ref.observed_at))

    @property
    def facts(self):
        status = "已停止" if self.state == "stopped" else "空闲"
        reason = {"no_paper": "提示缺纸", "clear": "未报告缺纸", None: "原因未知"}[self.paper]
        return f"{self.stamp}（{self.ref.evidence_id}）报告{status}，{reason}"


def note(label, text, *choices):
    return View(((label, text),), choices)


def cite(ref: Citation):
    return f"{ref.source} · {ref.knowledge_id}@{ref.version} / {ref.section} / {ref.chunk_id}"


def proposal(plan: Plan, name: str, *, duplicate=False) -> View:
    if plan.question == "which_device":
        goal = "你想找出为什么没出纸。" if plan.intent == "diagnose" else "需要先选定一台打印机。"
        if duplicate:
            prompt = "两台都叫书房。请看机身标签，是窗边还是门边那台？"
            choices = ("窗边", "门边", "不确定")
        else:
            prompt = "你指的是书房还是客厅的打印机？"
            choices = ("书房", "客厅", "不确定")
        return View((("目标", goal), ("选择", prompt)), choices)
    if plan.path == "clarify":
        return note("待确认", plan.summary)
    if plan.intent == "learn" and plan.citations:
        ref = plan.citations[0]
        return View((("手册", ref.text), ("出处", cite(ref))))
    if plan.path != "suggest_read":
        return note("说明", plan.summary)

    step = next(s for s in plan.steps if s.tool == "read_status")
    return View((
        ("已知", f"已选{name}打印机。它现在的状态还未知。"),
        ("理由", "先问打印机自己，它可能直接报告停机原因。"),
        ("方法", f"只查一次状态和原因，最多等 {step.timeout_s} 秒。模拟查询不接触真实设备。"),
        ("影响", "实机查询可能唤醒设备，不会打印或改设置。历史记录只能说明当时的情况。"),
        ("确认", f"要模拟查询一次{name}打印机吗？"),
    ), ("查一次", "只看历史", "先不查", "取消"))


def report(plan: Plan, name: str, reading: Reading, *, previous: Reading | None = None,
           explanation: models.Result | None = None, manual: Citation | None = None) -> View:
    ref = reading.ref
    if plan.evidence != ref or plan.target_id != ref.target_id or plan.scope != ref.scope:
        raise ValueError("reading does not belong to this plan")
    if plan.intent == "history":
        return View((("历史", f"{name}打印机在 {reading.facts}。"),
                     ("未知", "这里只回看了上次记录，当前状态未知。")))
    if previous is not None:
        if (previous.ref.target_id != ref.target_id or previous.ref.scope.subject_id != plan.scope.subject_id
                or previous.ref.scope.session_id != plan.scope.session_id
                or previous.ref.observed_at >= ref.observed_at):
            raise ValueError("invalid comparison")
        rows = [("上次", previous.facts + "。"), ("复测", f"{name}打印机在 {reading.facts}。")]
        if previous.paper == "no_paper" and reading.paper == "clear":
            rows.append(("变化", "缺纸提示已消失。"))
        rows.append(("未知", "未实际打印，仍无法确认能否正常出纸。"))
        return View(tuple(rows), ("查看依据",))

    rows = [("事实", f"查询成功。{name}打印机在 {reading.facts}。")]
    if explanation:
        if (explanation.facts.evidence_id != ref.evidence_id
                or explanation.explanation.task_id != plan.scope.task_id
                or explanation.facts.state != reading.state):
            raise ValueError("explanation does not match observation")
        if explanation.record.error:
            rows.append(("来源", f"{explanation.record.error}，改用本地规则解释。设备查询已成功。"))
    if (reading.paper == "no_paper" and reading.state == "stopped" and explanation
            and explanation.explanation.inference == "paper_possible" and manual):
        rows.extend((
            ("推断", "缺纸可能是这次停机的原因。"),
            ("未知", "还没有确认纸盒里是否真的没纸，也没有试过打印。"),
            ("建议", "先看打印机选中的纸盒。若已有纸，请核对面板提示。"),
        ))
        return View(tuple(rows), ("补好了", "纸盒有纸", "查看依据", "暂停"))
    rows.append(("未知", "无法确定停机原因。可以先看面板显示了什么。"))
    return View(tuple(rows), ("查看依据", "重新检查"))


def timeout(previous: Reading) -> View:
    return View((("复测", "这次查询超时，没有收到新状态。是否恢复仍未知。"),
                 ("上次", previous.facts + "，仅供回看。"),
                 ("建议", "可以先看打印机面板，稍后再查。不会自动重试。")))
