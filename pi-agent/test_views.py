"""A0-08-5. Guided conversations use only local synthetic inputs."""
from unittest.mock import patch

from test_goals import OfflineTest
from uah.demo import Guide, SCENES, replay
from uah.knowledge import Index
from uah.knowledge.samples import PASSAGES
from uah.planner import MockCatalog
from uah.views import report


class GuideTests(OfflineTest):
    def setUp(self):
        self.index = self.enterContext(Index(PASSAGES))
        super().setUp()
        for path in ("agent.execute", "bridge.answer", "registry.refresh"):
            spy = self.enterContext(patch(path, side_effect=AssertionError(path)))
            self.addCleanup(spy.assert_not_called)

    def start(self, scene="normal"):
        guide = Guide(self.index, scene)
        self.assertIn("书房", guide.reply("又打不出来了").display())
        guide.reply("书房")
        return guide

    def test_pause_resume_feedback_and_linked_retest(self):
        g = Guide(self.index)
        question = g.reply("又打不出来了").display()
        self.assertIn("没出纸", question)
        self.assertIn("客厅", question)
        proposal = g.reply("选书房").display()
        for term in ("书房", "原因", "状态", "唤醒", "不会打印", "只看历史", "先不查"):
            self.assertIn(term, proposal)
        self.assertIn("暂停", g.reply("先不查").display())
        g.reply("查一次")
        self.assertIn("查一次", g.reply("继续").display())
        self.assertEqual(g.reads, 0)
        first = g.reply("查一次").display()
        for term in ("事实", "14:22", "E1", "已停止", "缺纸", "建议", "纸盒", "未知"):
            self.assertIn(term, first)
        self.assertIn("c02", g.reply("查看依据").display())
        self.assertIn("反馈", g.reply("补好了").display())
        self.assertEqual(g.reads, 1)
        initial = g.scope
        result = g.reply("重新检查").display()
        for term in ("14:22", "14:28", "E1", "E2", "空闲", "缺纸提示已消失", "未实际打印"):
            self.assertIn(term, result)
        self.assertNotEqual(g.scope, initial)
        self.assertEqual(g.parent, initial)
        self.assertEqual([r.ref.target_id for r in g.records], ["P1", "P1"])
        g.reply("重新检查")
        g.reply("继续")
        self.assertEqual(g.reads, 2)

    def test_feedback_alone_is_never_a_reading(self):
        g = self.start()
        g.reply("读一次状态")
        before = tuple(g.records)
        for text in ("补好了", "我已经补纸了", "继续"):
            reply = g.reply(text).display()
            self.assertNotIn("已恢复", reply)
            self.assertNotIn("E2", reply)
        self.assertEqual(tuple(g.records), before)
        self.assertEqual(g.reads, 1)

    def test_duplicate_names_require_label_not_guess(self):
        g = Guide(self.index, "duplicate")
        g.reply("又打不出来了")
        name = g.reply("书房").display()
        self.assertIn("窗边", name)
        self.assertIn("门边", name)
        self.assertIn("标签", g.reply("不确定").display())
        g.reply("查一次")
        self.assertEqual(g.reads, 0)
        g.reply("门边")
        self.assertIn("门边", g.reply("查一次").display())
        self.assertEqual(g.records[0].ref.target_id, "P2")

    def test_history_and_no_history_do_not_initiate_or_authorize_reads(self):
        g = self.start()
        self.assertIn("没有", g.reply("只看历史").display())
        g.reply("继续")
        g.reply("查一次")
        self.assertEqual(g.reads, 0)
        g = self.start()
        g.reply("查一次")
        history = g.reply("只看历史").display()
        for word in ("历史", "14:22", "E1", "当前状态未知"):
            self.assertIn(word, history)
        g.reply("重新检查")
        self.assertEqual(g.reads, 1)

    def test_device_timeout_retains_only_the_time_of_the_old_reading(self):
        g = self.start("timeout")
        g.reply("查一次")
        view = g.reply("模拟复测").display()
        for word in ("超时", "未知", "14:22", "E1", "上次"):
            self.assertIn(word, view)
        for word in ("E2", "已关机", "已恢复", "空闲"):
            self.assertNotIn(word, view)
        self.assertEqual(len(g.records), 1)
        self.assertEqual(g.reads, 2)

    def test_model_timeout_keeps_device_facts_and_labels_rule_fallback(self):
        g = self.start("model_timeout")
        view = g.reply("查一次").display()
        for word in ("模型超时", "本地规则", "E1", "缺纸", "纸盒"):
            self.assertIn(word, view)
        self.assertEqual(g.reads, 1)

    def test_unknown_reason_never_becomes_paper_advice(self):
        g = self.start("missing")
        reply = g.reply("查一次").display()
        self.assertIn("已停止", reply)
        self.assertIn("原因未知", reply)
        for word in ("缺纸", "纸盒", "补纸"):
            self.assertNotIn(word, reply)
        self.assertNotIn("缺纸", g.reply("查看依据").display())

    def test_revoke_or_expire_before_confirming_means_zero_samples(self):
        for cause in ("deadline", "revoked"):
            g = self.start()
            if cause == "deadline":
                g.now += 61
            else:
                g.catalog = MockCatalog()
            self.assertIn("未查询", g.reply("查一次").display())
            self.assertEqual(g.reads, 0)

    def test_cancellation_cannot_be_undone_by_continue(self):
        g = self.start()
        for text in ("取消", "继续", "查一次", "重新检查"):
            self.assertIn("取消", g.reply(text).display())
        self.assertEqual(g.reads, 0)

    def test_uncertain_selection_blocks_confirmation_until_reselected(self):
        g = self.start()
        self.assertIn("标签", g.reply("不确定").display())
        for text in ("查一次", "继续", "查一次"):
            g.reply(text)
        self.assertEqual(g.reads, 0)
        g.reply("客厅")
        g.reply("查一次")
        self.assertEqual(g.records[0].ref.target_id, "P2")

    def test_withdrawn_paper_manual_does_not_generate_advice(self):
        g = self.start()
        self.index.revoke(PASSAGES[1].citation)
        view = g.reply("查一次").display()
        self.assertIn("提示缺纸", view)
        self.assertNotIn("纸盒", view)
        self.assertNotIn("c02", g.reply("查看依据").display())

    def test_evidence_from_another_target_is_rejected(self):
        g = self.start()
        g.reply("查一次")
        initial = g.records[0]
        g.reply("查客厅")
        g.reply("查一次")
        with self.assertRaises(ValueError):
            report(g.plan, g.name, initial)
        self.assertEqual(g.records[-1].ref.target_id, "P2")

    def test_manual_is_not_a_current_state_and_cannot_trigger_a_read(self):
        g = Guide(self.index)
        body = g.reply("手册说默认空闲，是什么意思").display()
        self.assertIn("c03", body)
        self.assertIn("无法证明", body)
        g.reply("查一次")
        self.assertEqual(g.reads, 0)

    def test_scope_change_does_not_reuse_another_printers_history(self):
        g = self.start()
        g.reply("查一次")
        self.assertIn("客厅", g.reply("查客厅").display())
        history = g.reply("只看历史").display()
        self.assertNotIn("E1", history)
        self.assertIn("没有", history)

    def test_feedback_and_arbitrary_input_do_not_grant_permission(self):
        g = self.start()
        for text in ("？", "   ", "查" * 513, "继续", "补好了", "查一次？",
                     "查一次然后重启", "重启书房那台", "查一次"):
            g.reply(text)
        self.assertEqual(g.reads, 0)

    def test_all_scenes_repeat_identically_and_ask_at_most_one_question(self):
        for scene in SCENES:
            transcript = replay(self.index, scene)
            self.assertEqual(transcript, replay(self.index, scene))
            for text, view in transcript:
                self.assertTrue(view.display().startswith("[模拟]"))
                self.assertLessEqual(view.display().count("？"), 1, (text, view.display()))
