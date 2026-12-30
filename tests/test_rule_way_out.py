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
        self.assertIn("权限、审批、守卫拦下的不找别的路", read(ROOT, "codex", "handbook.md"))
        self.assertIn("权限、审批、安全挡住的不找别的路", read(SKILL, "voice.md"))

    def test_persona_replacements(self):
        """拟人层没有代码，靠功能的做法都要写换成什么"""
        table = read(SKILL, "formats.md").split("## 没有这样功能，换成什么")[1]
        for need in ("密码卡", "按钮", "主动找别人", "定时", "表情", "已读", "撤回"):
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

    def test_owner_giving_his_own_password_has_a_way(self):
        """给密码的就是主人自己时，不能只写「请他直接给主人」"""
        row = next(x for x in read(SKILL, "formats.md").splitlines() if x.startswith("| 发密码卡"))
        self.assertIn("主人自己的", row)
        self.assertIn("主人自己的", read(ROOT, "deploy", "codex-home", "AGENTS.md"))

    def test_install_example_is_copied_word_for_word(self):
        """安装说明要求原样抄，它自己的例子也得跟表里一字不差"""
        table = read(SKILL, "formats.md").split("## 没有这样功能，换成什么")[1]
        rows = {r.split("|")[1].strip(): r.split("|")[3].strip() for r in table.splitlines() if r.startswith("| ")}
        example = read(ROOT, "persona", "INSTALL_FOR_AI.md").split("## 我没有的功能")[1].split("```")[0]
        lines = [x[2:].split("：", 1) for x in example.splitlines() if x.startswith("- ")]
        self.assertGreaterEqual(len(lines), 3)
        for name, way in lines:
            want = next(v for k, v in rows.items() if k.startswith(name))
            self.assertEqual(way.replace("老周", "主人"), want)

    def test_update_guide_covers_every_file(self):
        """更新时换哪些、留哪些，规则和工具每个文件都要写到；以后加了新文件，这里会提醒"""
        guide = read(ROOT, "persona", "INSTALL_FOR_AI.md").split("\n## 更新到最新")[1]
        for d in (SKILL, os.path.join(ROOT, "persona", "tools")):
            for f in os.listdir(d):
                if f.endswith((".md", ".json", ".py")):
                    self.assertIn("`" + f + "`", guide)
        readme = read(ROOT, "README.md")
        self.assertIn("SETUP_FOR_AI.md「更新到最新」", readme)
        self.assertIn("persona/INSTALL_FOR_AI.md「更新到最新」", readme)
        self.assertIn("\n## 更新到最新", read(ROOT, "SETUP_FOR_AI.md"))

    def test_persona_cases_cover_being_stuck(self):
        ids = [c["id"] for c in json.loads(read(SKILL, "cases.json"))]
        self.assertGreaterEqual(sum(i.startswith("stuck-") for i in ids), 7)


if __name__ == "__main__":
    unittest.main()
