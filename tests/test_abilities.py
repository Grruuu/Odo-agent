"""abilities.py：Odo 会什么，一样一条，人来定收不收录（主人 11-25）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import re
import shutil
import tempfile
import unittest

from odo import abilities, store  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUBCOMMANDS = {"book-many", "swap-room", "add-rooms"}      # 写成「meeting book-many」的子命令，正文里省了前半截


def _kw(**over):
    kw = dict(slug="sample-ship", title="样品发货", summary="从飞书需发货行到ERP发出", scope="crm", source="dev",
              body="照 crm-sample-shipping 手册做", commands="erp-orders,bitable-update", flows="crm.sample_%")
    kw.update(over)
    return kw


class AbilityTest(unittest.TestCase):
    def setUp(self):
        c = abilities._db()
        c.execute("DELETE FROM abilities")
        c.execute("DELETE FROM ability_logs")

    def test_add_is_active_and_propose_waits(self):
        a = abilities.add(**_kw())
        p = abilities.propose(**_kw(slug="brief-outline", title="拍摄 brief 先对大纲", source="learned",
                                    why="小禾：等确认完细节再出最终版"))
        self.assertEqual(abilities.get(a)["status"], "active")
        self.assertEqual(abilities.get(p)["status"], "candidate")
        self.assertEqual([x["status"] for x in abilities.listing()], ["candidate", "active"])

    def test_propose_needs_why(self):
        with self.assertRaises(abilities.AbilityError):
            abilities.propose(**_kw(why=""))

    def test_transitions(self):
        p = abilities.propose(**_kw(why="原话"))
        with self.assertRaises(abilities.AbilityError):
            abilities.decide(p, "retire")  # 待确认的不能直接取消收录
        abilities.decide(p, "accept")
        abilities.decide(p, "retire", "用不上了")
        self.assertEqual(abilities.get(p)["status"], "retired")
        abilities.decide(p, "restore")
        self.assertEqual(abilities.get(p)["status"], "active")
        kinds = [l["kind"] for l in abilities._row(abilities.get(p))["logs"]]
        self.assertEqual(kinds, ["propose", "accept", "retire", "restore"])

    def test_duplicate_and_bad_scope(self):
        abilities.add(**_kw())
        with self.assertRaises(abilities.AbilityError):
            abilities.add(**_kw())
        with self.assertRaises(abilities.AbilityError):
            abilities.add(**_kw(slug="x-y", title="别的", scope="mars"))

    def test_improve_and_usage(self):
        a = abilities.add(**_kw())
        abilities.improve(a, "以后先查日本组视图", "主人：可以呀")
        store.db().execute("INSERT INTO sends (sent_at, flow, message_id) VALUES (?, 'crm.sample_new', 'om_x')", (store.now(),))
        row = abilities._row(abilities.get(a))
        self.assertEqual(row["improves"], 1)
        self.assertEqual(row["usage"]["n30"], 1)

    def test_export_only_active(self):
        a = abilities.add(**_kw())
        p = abilities.propose(**_kw(slug="brief-outline", title="拍摄 brief", why="原话"))
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "odo-stale"))
            os.makedirs(os.path.join(d, "other-skill"))
            n = abilities.export_local(abilities.listing(), d)
            self.assertEqual(sorted(os.listdir(d)), ["odo-sample-ship", "other-skill"])
            self.assertEqual(n, 2)
            text = open(os.path.join(d, "odo-sample-ship", "SKILL.md"), encoding="utf-8").read()
            self.assertIn("name: odo-sample-ship", text)
            self.assertEqual(abilities.export_local(abilities.listing(), d), 0)  # 没变就不动
            abilities.decide(p, "accept")
            abilities.decide(a, "retire")
            abilities.export_local(abilities.listing(), d)
            self.assertEqual(sorted(os.listdir(d)), ["odo-brief-outline", "other-skill"])

    def test_person_ability(self):
        """个人能力（主人 11-25）：要写是谁的；本人确认；不写成公共技能；按人取；转公共后进公共池"""
        with self.assertRaises(abilities.AbilityError):
            abilities.propose(**_kw(scope="person", why="原话"))  # 没写是谁的
        p = abilities.propose(**_kw(slug="product-research", title="新品调研", scope="person", source="learned", why="小雨原话",
                                    person_name="张小雨（Zoe）", person_open_id="ou_zoe"))
        row = abilities._row(abilities.get(p))
        self.assertEqual(row["scope_text"], "个人 · 张小雨（Zoe）")
        self.assertEqual([x["id"] for x in abilities.for_person(["ou_zoe"])], [p])
        self.assertEqual([x["id"] for x in abilities.for_person(["Zoe"])], [p])
        self.assertEqual(abilities.for_person(["ou_other", "Vera"]), [])
        abilities.decide(p, "accept", "Zoe：对")
        with tempfile.TemporaryDirectory() as d:
            abilities.export_local(abilities.listing(), d)
            self.assertEqual(os.listdir(d), [])  # 个人能力不进公共技能
            with self.assertRaises(abilities.AbilityError):
                abilities.hint(p, "person", "别人也用")
            abilities.hint(p, "crm", "Vera 也在做新品调研")
            self.assertEqual(abilities.get(p)["promote_scope"], "crm")
            abilities.promote(p, "crm")
            r = abilities.get(p)
            self.assertEqual((r["scope"], r["for_name"], r["person_name"], r["promote_scope"]), ("crm", "张小雨（Zoe）", None, None))
            abilities.export_local(abilities.listing(), d)
            self.assertEqual(os.listdir(d), ["odo-product-research"])
        with self.assertRaises(abilities.AbilityError):
            abilities.promote(p, "global")  # 已经是公共的
        kinds = [l["kind"] for l in abilities._row(abilities.get(p))["logs"]]
        self.assertEqual(kinds, ["propose", "accept", "hint", "promote"])

    def test_unhint_sticks(self):
        """主人点「不转」（12-04）：清掉建议，之后每周复看不能再挂回来"""
        p = abilities.add(**_kw(slug="weekly-sales", title="周报", scope="person", person_name="小唐"))
        with self.assertRaises(abilities.AbilityError):
            abilities.unhint(p)  # 没建议
        abilities.hint(p, "global", "May 也要")
        abilities.unhint(p, "共用部分写进查数口径")
        r = abilities.get(p)
        self.assertEqual((r["promote_scope"], r["promote_why"]), (None, None))
        with self.assertRaises(abilities.AbilityError) as cm:
            abilities.hint(p, "global", "又有人要")
        self.assertIn("不转公共", str(cm.exception))



class SeedTest(unittest.TestCase):
    """自带的通用能力：新装就有，升级跟着走，主人动过的不碰"""
    def setUp(self):
        c = abilities._db()
        c.execute("DELETE FROM abilities")
        c.execute("DELETE FROM ability_logs")

    def folder(self, **cards):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for slug, body in cards.items():
            with open(os.path.join(d, slug + ".md"), "w", encoding="utf-8") as f:
                f.write(f"---\ntitle: 标题{slug}\nsummary: 什么时候用：{slug}\ncommands: todo\nfiles: codex/handbook.md\n---\n{body}\n")
        return d

    def test_cards_point_at_real_things(self):
        from odo.__main__ import build_parser
        import argparse
        have = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
        cards = abilities.seeds()
        self.assertGreaterEqual(len(cards), 20)
        self.assertEqual(len({c["title"] for c in cards}), len(cards))
        for c in cards:
            self.assertRegex(c["slug"], abilities.SLUG_RE)
            for x in c["commands"].split(","):
                self.assertIn(x, have, c["slug"])
            for x in c["files"].split(","):
                self.assertTrue(os.path.exists(os.path.join(ROOT, x)), f"{c['slug']}：{x}")
            for cmd in re.findall(r"`([a-z]+(?:-[a-z]+)*)[ `]", c["body"]):     # 正文里点名的命令也得真有
                if "-" in cmd and cmd not in SUBCOMMANDS:
                    self.assertIn(cmd, have, c["slug"])

    def test_new_install_then_again(self):
        n = abilities.seed()
        self.assertEqual(n["new"], len(abilities.seeds()))
        self.assertEqual({r["status"] for r in abilities.listing()}, {"active"})
        self.assertEqual(abilities.seed(), {"new": 0, "updated": 0, "kept": n["new"]})
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(abilities.export_local(abilities.listing(), d), n["new"])

    def test_upgrade_only_untouched(self):
        abilities.seed(self.folder(a1="旧", b1="旧", c1="旧"))
        abilities.edit("b1", body="主人改过的")
        abilities.decide("c1", "retire")
        abilities.improve("a1", "以后先查一遍")          # 记优化不算改过正文
        self.assertEqual(abilities.seed(self.folder(a1="新", b1="新", c1="新", d1="新")), {"new": 1, "updated": 1, "kept": 2})
        self.assertEqual([abilities.get(k)["body"] for k in ("a1", "b1", "c1", "d1")], ["新", "主人改过的", "旧", "新"])
        self.assertEqual(abilities.get("c1")["status"], "retired")

    def test_same_title_is_his_own(self):
        abilities.add(**_kw(slug="mine", title="标题a1"))
        self.assertEqual(abilities.seed(self.folder(a1="新"))["kept"], 1)
        self.assertEqual(abilities.get("mine")["body"], _kw()["body"])


if __name__ == "__main__":
    unittest.main()
