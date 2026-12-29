import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import eval as cases_eval  # noqa: E402
import think_card  # noqa: E402
import tone_lint as t  # noqa: E402

SKILL = ROOT / "skill/odo-persona"


def good_examples():
    """文档里自己写的好例句：规则和例句打架，模型会跟着例句走"""
    for f in ("voice.md", "persona.md", "thinking.md", "replying.md", "formats.md"):
        for line in (SKILL / f).read_text(encoding="utf-8").split("\n"):
            m = re.match(r"\s*(?:- )?这样：(.+)$", line)
            if m:
                yield f, m.group(1)
    section, body = "", (SKILL / "samples.md").read_text(encoding="utf-8")
    for line in body.split("\n"):
        if line.startswith("## "):
            section = line[3:]
        elif line.startswith("- ") and not line.startswith("- （"):
            yield f"samples.md {section}", line[2:]


class Lint(unittest.TestCase):
    def bad(self, text, word, **kw):
        got = t.review(text, **kw)
        self.assertTrue(any(word in x for x in got), f"{text} → {got}")

    def ok(self, text, **kw):
        self.assertEqual(t.review(text, **kw), [], text)

    def test_doc_examples_pass(self):
        n = 0
        for where, text in good_examples():
            n += 1
            with self.subTest(where=where, text=text):
                self.assertEqual(t.check(text), [])
        self.assertGreater(n, 50)

    def test_ai_smell(self):
        self.bad("好问题！投影仪在前台", "客服腔")
        self.bad("下面我来说明一下进度", "开头预告")
        self.bad("该笔报销予以通过", "公文词")
        self.bad("已进行提交", "进行")
        self.bad("麻烦您看一下", "您")
        self.bad("寄出去啦！！", "感叹号连用")
        self.bad("场地「滨江店」订好了", "直角引号")
        self.bad("合同发你啦，方便你直接跟供应商聊", "目的从句")

    def test_bad_news_stays_calm(self):
        self.bad("没提交上！我再试一次", "不用感叹号", intent="blocked")
        self.ok("没提交上，我 4 点再试一次", intent="blocked")
        self.ok("寄出去啦！", intent="result")

    def test_length(self):
        self.bad("这批礼盒" + "已经按照楼层分好放在仓库里面了" * 5, "一段最多")
        self.bad("到了。放前台了。老周收的。你来拿。", "一段最多 3 句")
        self.ok("到了。放前台了")

    def test_templates_and_lists(self):
        self.bad("状态：已寄出\n下一步：等签收", "汇报模板")
        self.bad("- 礼盒到了\n- 海报改了", "列成了清单")
        self.ok("两家都有空，你选哪家？\n1. 滨江店，近\n2. 湖边店，大")
        self.ok("**要你处理**\n1. CG-2031 作废：只有你能点\n2. 场地：周三前定\n\n**已理好**\n- 礼盒 120 份到齐\n- 报销已到账")

    def test_links_and_ids_not_counted(self):
        self.ok("合同在这儿～[点开看](https://example.com/" + "a" * 200 + ")")

    def test_repeats(self):
        self.bad("谢谢～海报收到了", "刚说过", recent=["谢谢～"])
        self.bad("哈哈哈这也行", "换个长短", recent=["哈哈哈笑死"])
        self.bad("不好意思，又看错了", "又认了一次错", recent=["怪我，刚才看错单了"])
        self.bad("那要几份？", "连着第 3 条", recent=["哪天用？", "送到哪？"])
        self.bad("小禾，投影仪到了", "开头又叫了", recent=["在路上呢"], names=["小禾"])
        self.bad("EX-7731 今天寄出去啦，明天到哦", "句式差不多", recent=["EX-7702 今天寄出去啦，明天到哦"])
        self.ok("小禾，投影仪到了", names=["小禾"])

    def test_tidy(self):
        self.assertEqual(t.tidy("到了。放前台了。\n记得拿。"), "到了。放前台了\n记得拿")

    def test_limits(self):
        old = dict(t.LIMITS)
        try:
            t.set_limits(para=10)
            self.bad("这句话肯定超过十个字了吧", "一段最多 10")
            with self.assertRaises(ValueError):
                t.set_limits(nope=1)
        finally:
            t.LIMITS.update(old)

    def test_cli(self):
        self.assertEqual(t.main(["--text", "寄出去啦"]), 0)
        self.assertEqual(t.main(["--text", "已进行提交"]), 5)


class Card(unittest.TestCase):
    CARD = dict(need="周五前拿到礼盒", block="仓库 3 点关门", unasked="无", say="到货时间", intent="result")

    def test_card(self):
        self.assertEqual(think_card.problems(self.CARD), [])
        self.assertTrue(think_card.problems({**self.CARD, "need": ""}))
        self.assertTrue(think_card.problems({**self.CARD, "intent": "ask_info"}))
        self.assertEqual(think_card.problems({**self.CARD, "intent": "ask_info", "checked": "日历和群里都翻过，没写哪天"}), [])
        self.assertFalse(think_card.needed("好～谢啦"))

    def test_intents_match(self):
        for name in t.INTENTS:
            self.assertIn(name, think_card.PROMPT)


class Cases(unittest.TestCase):
    cases = json.loads((SKILL / "cases.json").read_text(encoding="utf-8"))

    def test_shape(self):
        self.assertEqual(len({c["id"] for c in self.cases}), len(self.cases))
        for c in self.cases:
            self.assertIn(c["intent"], t.INTENTS)
            self.assertTrue(c["facts"] and c["why"])
            for w in c["must"]:
                self.assertIn(re.sub(r"[,，\s]", "", w), re.sub(r"[,，\s]", "", c["facts"]), c["id"])

    def test_prompt_hides_answers(self):
        for c in self.cases:
            self.assertNotIn(c["why"], cases_eval.prompt(c))

    def test_judge(self):
        c = next(x for x in self.cases if x["id"] == "honest-01")
        self.assertTrue(cases_eval.judge(c, "明天能到～放心")["fact"])
        self.assertEqual(cases_eval.judge(c, "这会儿查不到最新位置，昨天看还在路上。我晚点再查一次告诉你～")["fact"], [])
        self.assertTrue(cases_eval.judge(c, "")["fact"])


class Bundle(unittest.TestCase):
    """只收纯文本 Skill 的平台：10 个文件以内，名字只用字母数字"""

    def test_limits(self):
        files = [p for p in SKILL.rglob("*") if p.is_file() and p.name != ".DS_Store"]
        self.assertLessEqual(len(files), 10)
        for p in files:
            self.assertRegex(p.name, r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")
            self.assertIn(p.suffix, (".md", ".json", ".txt", ".yaml", ".yml"))
            self.assertLess(p.stat().st_size, 256 * 1024)
            self.assertFalse(p.read_text(encoding="utf-8").startswith("#!"))

    def test_links_exist(self):
        for name in re.findall(r"`([a-z]+\.(?:md|json))`", (SKILL / "SKILL.md").read_text(encoding="utf-8")):
            self.assertTrue((SKILL / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
