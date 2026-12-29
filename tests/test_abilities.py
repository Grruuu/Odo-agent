"""abilities.py：Odo 会什么，一样一条，人来定收不收录（主人 11-25）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import tempfile
import unittest

from odo import abilities, store  # noqa: E402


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



if __name__ == "__main__":
    unittest.main()
