import sys
import unittest
from pathlib import Path

import agent


class AgentTests(unittest.TestCase):
    def test_environment(self):
        self.assertNotEqual(sys.prefix, sys.base_prefix)
        self.assertIn("pyserial", agent.answer("环境"))

    def test_real_telemetry(self):
        reply = agent.answer("树莓派状态")
        self.assertIn("[实时]", reply)
        self.assertIn("GiB", reply)

    def test_simulation(self):
        for n in range(1, 6):
            self.assertIn(f"[模拟] 灯闪烁 {n} 次", agent.answer(f"帮我让灯闪烁{n}次"))

    def test_bad_counts(self):
        for count in (0, -1, 6, True, "2", 1.2, None):
            self.assertIn("拒绝", agent.execute({"action": "demo.blink", "count": count}))

    def test_no_raw_access(self):
        for request in ({"action": "serial.write"}, {"action": "pi.status", "extra": "command"}, {}):
            self.assertIn("拒绝", agent.execute(request))

    def test_unmatched_text(self):
        self.assertIn("未执行", agent.answer("先闪灯 3 次，然后打开串口"))


if __name__ == "__main__":
    unittest.main()
