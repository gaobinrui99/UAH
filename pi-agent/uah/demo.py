"""A0 local replay and interactive simulation. No transport or device registry."""
from __future__ import annotations

import json
import sys
import time

from . import models, views
from .context import ContextStore, Evidence, Scope
from .knowledge import Index
from .knowledge.samples import PASSAGES, query
from .planner import MockCatalog, Planner
from .views import Reading, View, note


_REQUEST = ("又打不出来了", "书房")
_CHECK = (*_REQUEST, "查一次")
SCENES = {
    "normal": (*_REQUEST, "先不查", "继续", "查一次", "查看依据", "补好了", "重新检查"),
    "history": (*_CHECK, "只看历史"),
    "duplicate": ("又打不出来了", "不确定", "门边", "查一次"),
    "missing": _CHECK,
    "timeout": (*_CHECK, "补好了", "重新检查"),
    "model_timeout": _CHECK,
    "cancel": (*_REQUEST, "取消", "继续"),
}
TITLES = dict(normal="补纸与复测", history="只看历史", duplicate="两台同名", missing="缺少原因",
              timeout="设备查询超时", model_timeout="解释模型超时", cancel="取消检查")


class Guide:
    """A short, single-user session on a fixed simulation clock with one linked retest."""
    def __init__(self, index: Index, scene="normal"):
        self.index = index
        self.scene = scene
        self.names = ("窗边", "门边") if scene == "duplicate" else ("书房", "客厅")
        self.devices = dict(zip(("P1", "P2"), self.names))
        ids = tuple(self.devices)
        self.catalog = MockCatalog(registered=ids, status_sources=ids, may_suggest=True)
        self.now = 14 * 3600 + 22 * 60
        self.store = ContextStore(clock=lambda: self.now)
        self.records: list[Reading] = []
        self.reads = 0
        self.parent = None
        self.feedback = None
        self.paused = self.cancelled = self.finished = False
        self._needs_label = False
        self._begin("initial")

    def _begin(self, task):
        self.scope = Scope(subject_id="alice", session_id="demo", task_id=task)
        candidates = tuple(dict(target_id=k, alias=v) for k, v in self.devices.items())
        self.store.start(self.scope, candidates)
        self.planner = Planner(self.scope, self.store, self.index, clock=lambda: self.now)
        self.plan = None

    @property
    def name(self):
        alias = self.devices.get(self.plan.target_id, "") if self.plan else ""
        return ("书房" + alias) if alias and self.scene == "duplicate" else alias

    def _apply(self, event):
        state = self.store.read(self.scope)
        self.store.apply(self.scope, state.revision, event)
        self.plan = self.planner.draft(self.catalog)

    def _manual(self):
        req = query("缺纸", subject_id=self.scope.subject_id)
        return next((c for c in self.index.search(req).hits if c.chunk_id == "c02"), None)

    def _current(self):
        if not self.plan or not self.plan.evidence:
            return None
        return next((r for r in self.records if r.ref == self.plan.evidence), None)

    def _show(self):
        reading = self._current()
        if reading:
            if self.plan.intent == "history":
                return views.report(self.plan, self.name, reading)
            req = models.Request(task_id=self.scope.task_id, deadline=int(time.time()) + 30,
                                 route="mock", evidence=dict(evidence_id=reading.ref.evidence_id,
                                 state=reading.state, reason=reading.paper or "unknown"))
            mode = "timeout" if self.scene == "model_timeout" else "ok"
            result = models.explain(req, scenario=mode)
            return views.report(self.plan, self.name, reading, explanation=result,
                                manual=self._manual() if reading.paper == "no_paper" else None)
        return views.proposal(self.plan, self.name, duplicate=self.scene == "duplicate")

    def _source(self):
        record = self._current()
        if not record:
            return note("依据", "本轮还没有可引用的状态记录。")
        rows = [("来源", f"{self.name}打印机的模拟状态回执，{record.facts}。")]
        if record.paper == "no_paper":
            ref = self._manual()
            if ref:
                rows.append(("手册", views.cite(ref)))
                rows.append(("原文", ref.text))
        return View(tuple(rows))

    def _confirm(self, *, retest=False):
        prior = self._current() if retest else None
        if retest:
            if not prior or self.plan.intent == "history" or self.plan.constraints.no_new_read:
                return note("提示", "没有可复测的本次记录，未查询。")
        elif not self.plan or self.plan.path != "suggest_read":
            return note("提示", "当前没有待确认的读取建议，未查询。")
        try:
            self.planner.review(self.plan, self.catalog)
        except ValueError:
            self.plan = self.planner.draft(self.catalog)
            return note("已停止", "目标、资料、许可或期限已变化，未查询。请重新确认目标。")

        if retest:
            target = prior.ref.target_id
            self.parent = self.scope
            self.now += 6 * 60
            self._begin("recheck")
            self._apply("只在本机查" + self.devices[target])
            if self.plan.path != "suggest_read" or self.plan.target_id != target:
                self.finished = True
                return note("已停止", "复测条件不满足，未查询。")
            self.planner.review(self.plan, self.catalog)
            self.finished = True

        # This is the sole source of synthetic observations. Neither user text
        # nor a manual passage supplies the status or paper field.
        self.reads += 1
        if retest and self.scene == "timeout":
            return views.timeout(prior)
        ref = Evidence(scope=self.scope, revision=self.plan.revision, target_id=self.plan.target_id,
                       evidence_id=f"E{self.reads}", observed_at=self.now, expires_at=self.now + 300)
        paper = None if self.scene == "missing" else "no_paper"
        sample = Reading(ref=ref, state="idle" if retest else "stopped",
                         paper="clear" if retest else paper)
        self._apply(ref)
        self.records.append(sample)
        if retest:
            return views.report(self.plan, self.name, sample, previous=prior)
        return self._show()

    def reply(self, text: str) -> View:
        if not text.strip(" \t\r\n。！？?!，,") or len(text) > 512:
            return note("提示", "请用一句简短的中文描述问题。")
        text = text.strip().rstrip("。！!")
        if self.cancelled or text in ("取消", "取消检查", "结束"):
            self.planner.cancel()
            self.cancelled = True
            return note("已取消", "本轮已取消，不再生成步骤或查询设备。")
        if text in ("查看依据", "展开来源"):
            return self._source()
        if self.finished:
            return note("已结束", "本轮复测已结束，未再次查询。")
        if text in ("暂停", "先不查", "暂不检查"):
            self.paused = True
            return note("已暂停", "已保留当前问题，不会查询。继续后仍需单独确认。", "继续", "取消")
        if self.paused and text != "继续":
            return note("已暂停", "未查询，也没有更改目标。", "继续", "取消")
        for alias in self.names:
            if text in ("选" + alias, alias + "那台", alias + "的", alias + "的那台"):
                text = alias
        if text == "不确定" or self._needs_label:
            self.paused = False
            self._needs_label = text not in self.names
            if self._needs_label:
                return note("选择", f"请看机身标签，能认出是{self.names[0]}还是{self.names[1]}吗？", *self.names)
        if text == "继续":
            self.paused = False
            if not self.plan:
                return note("目标", "你想了解什么？")
            self.plan = self.planner.draft(self.catalog)
            return self._show()
        if text in ("查一次", "读一次状态", "确认查询", "确认", "同意"):
            return self._confirm()
        if text in ("重新检查", "模拟复测", "复测", "再查一次"):
            return self._confirm(retest=True)
        if text in ("补好了", "补纸了", "我已经补纸了", "纸盒有纸"):
            sample = self._current()
            if not sample or self.plan.intent == "history" or sample.paper != "no_paper":
                return note("提示", "这条反馈不能代替设备状态，未查询。")
            self.feedback = (sample.ref, text)
            return View((("反馈", f"你说“{text}”。这条反馈已记下，还没有新读数。"),
                         ("确认", f"要对同一台{self.name}打印机再模拟查一次吗？")),
                        ("重新检查", "暂停", "取消"))
        if text in ("只看历史", "只看上次", "只看上次记录"):
            text = "只看上次的结果"
        if self.scene == "duplicate" and text in ("书房", "选书房", "书房那台"):
            return note("选择", "两台都叫书房。机身标签是窗边还是门边？", *self.names)
        self._apply(text)
        return self._show()


def replay(index: Index, scene: str):
    guide = Guide(index, scene)
    return [(text, guide.reply(text)) for text in SCENES[scene]]


def main(args):
    with Index(PASSAGES) as index:
        if args == ["--json"]:
            output = {key: dict(title=TITLES[key], turns=[
                dict(user=t, rows=v.rows, choices=v.choices) for t, v in replay(index, key)])
                for key in SCENES}
            print(json.dumps(output, ensure_ascii=False, indent=None))
            return
        if args == ["--chat"]:
            print("UAH · 本地模拟。试着说“又打不出来了”。输入“重新开始”或“退出”。")
            guide = Guide(index)
            while True:
                try:
                    text = input("你 > ")
                except (EOFError, KeyboardInterrupt):
                    break
                if text.strip() == "退出":
                    break
                if text.strip() == "重新开始":
                    guide = Guide(index)
                    print("[模拟] 已开始新对话。")
                else:
                    print(guide.reply(text).display())
            return
        if args and args[0] not in SCENES:
            raise SystemExit("可选场景 " + " / ".join(SCENES))
        for text, view in replay(index, args[0] if args else "normal"):
            print(f"\n你 · {text}\n{view.display()}")


if __name__ == "__main__":
    main(sys.argv[1:])
