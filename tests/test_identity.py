"""Odo 只有一个身份（主人 12-01）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import glob
import re
import unittest

from odo import identity, systems  # noqa: E402

ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))


class IdentityTest(unittest.TestCase):
    def test_旧身份统一换掉_别的不动(self):
        for old in ("Odo 是服务社媒运营的 AI 助手", "Odo 是服务发货和物流的 AI 助手", "Odo 是主人的 AI 助手", "Odo 是主人的 AI 助手"):
            self.assertEqual(identity.foot(old), identity.FOOT)
        self.assertEqual(identity.foot("Odo 是服务社媒运营的 AI 助手，这次替小禾问"), identity.FOOT + "，这次替小禾问")
        for keep in (None, "", "替小禾问", identity.FOOT):
            self.assertEqual(identity.foot(keep), keep)

    def test_说明是_AI(self):
        self.assertIn("我是 AI", identity.INTRO)

    def test_系统清单不再各带身份(self):
        self.assertTrue(all("identity" not in s for s in systems.all_systems().values()))

    def test_代码里不再写死旧身份(self):
        bad = [p for p in glob.glob(_os.path.join(ROOT, "odo", "*.py")) if _os.path.basename(p) != "identity.py"
               and re.search(r"Odo 是\s*\S{0,12}\s*\S{0,12}的 AI 助手", open(p, encoding="utf-8").read())]
        self.assertEqual(bad, [])
