"""规则写了「不许」，就得有出路：同事反馈过只学到「不在聊天里要密码」的 AI 来回说同一句，办不下去。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest

from odo import rulecard

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "persona", "skill", "odo-persona")


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


class WayOut(unittest.TestCase):
    def test_short_password_rule_says_how(self):
        """每轮都带的那份短规则，只有它时也知道该怎么要、别人发来了怎么办"""
        line = next(x for x in read(ROOT, "deploy", "codex-home", "AGENTS.md").splitlines() if "账号密码" in x)
        self.assertIn("secret-card", line)
        self.assertIn("主动发来的照收", line)
        self.assertIn("卡发不出去", line)

    def test_every_chat_opens_with_the_fallback(self):
        for agent in ("reply", "group", "todo"):
            out = rulecard.lines(agent)
            text = out if isinstance(out, str) else "\n".join(out)
            self.assertIn("停下问主人", text, agent)

    def test_fallback_does_not_bypass_permission(self):
        """换条路不包括权限、审批、守卫拦下的"""
        self.assertIn("权限、审批、守卫拦下的不找别的路", read(ROOT, "codex", "手册.md"))
        self.assertIn("权限、审批、安全挡住的不找别的路", read(SKILL, "voice.md"))

    def test_persona_replacements(self):
        """拟人层没有代码，靠功能的做法都要写换成什么"""
        table = read(SKILL, "formats.md").split("## 没有这样功能，换成什么")[1]
        for need in ("密码卡", "按钮", "定时", "表情", "已读", "撤回"):
            self.assertIn(need, table)

    def test_install_check_matches_the_table(self):
        """安装时自检的每一样，表里都有替代做法；表里有的，自检也都查"""
        def first_column(text):
            rows = [x for x in text.splitlines() if x.startswith("| ")]
            return [r.split("|")[1].strip() for r in rows if "---" not in r][1:]
        table = first_column(read(SKILL, "formats.md").split("## 没有这样功能，换成什么")[1])
        guide = read(ROOT, "persona", "INSTALL_FOR_AI.md").split("### 自检：有哪些功能")[1].split("\n## 1.")[0]
        check = first_column(guide)
        self.assertEqual(sorted(x.split("、")[0] for x in table), sorted(x.split("、")[0] for x in check))
        self.assertIn("缺功能不等于删规则", guide)

    def test_persona_cases_cover_being_stuck(self):
        ids = [c["id"] for c in json.loads(read(SKILL, "cases.json"))]
        self.assertGreaterEqual(sum(i.startswith("stuck-") for i in ids), 5)


if __name__ == "__main__":
    unittest.main()
