"""bitable-split：多维表一格里几个选项拆成几行。假飞书沿用 test_userbitable 的。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
from contextlib import redirect_stdout

import test_userbitable as t
from odo import cardrestyle, confirmtitle, drain, feishu, policy, store, userbitable
from odo.__main__ import main

ME, OTHER, APP, TABLE = t.ME, t.OTHER, t.APP, t.TABLE
EXTRA = [
    {"field_id": "s1", "field_name": "SPU", "type": 4, "property": {"options": [{"name": x} for x in ("AA1", "BB2", "CC3", "DD4")]}},
    {"field_id": "s2", "field_name": "主页", "type": 15},
    {"field_id": "s3", "field_name": "昵称", "type": 1},
    {"field_id": "s4", "field_name": "截图", "type": 17},
]
LINK = {"link": "https://example.com/@a?x=1", "text": "主页 A"}


class Fake(t.FakeFeishu):
    def __init__(self):
        super().__init__()
        self.records = {
            "rec1": {"KOL": "小满", "昵称": "Man\nMan\n\n", "主页": LINK, "SPU": ["AA1", "BB2"], "需发货": "已发货", "发货时间": 1796054400000,
                     "负责人": [{"id": ME, "name": "某人"}], "修改时间": 1, "汇总": "2026-12"},
            "rec2": {"KOL": "阿柚", "SPU": ["CC3", "AA1", "DD4"], "需发货": "需发货", "修改时间": 1},
            "rec3": {"KOL": "周也", "SPU": ["BB2"], "需发货": "需发货", "修改时间": 1},
        }


class SplitTest(t.Base):
    def setUp(self):
        super().setUp()
        n = len(t.FIELDS)
        t.FIELDS.extend(EXTRA)
        self.addCleanup(lambda: t.FIELDS.__delitem__(slice(n, None)))
        self.fake = Fake()
        feishu._client = self.fake
        t.give_token(t.ADD_ALL)

    def split(self, records=("rec1", "rec2"), field="SPU", **kw):
        kw.setdefault("settle", 0)
        return userbitable.user_bitable_split(ME, APP, TABLE, list(records), field, "一格两款分开放", "test.split", "Odo 是测试身份", **kw)

    def confirm(self, r):
        t.click(r["confirm_message_id"], ME, "确认拆行")
        return t.wait_status(r["id"], userbitable.FINAL)

    def calls(self, tail):
        return [c for c in self.fake.calls if c[1].endswith("/records/" + tail)]

    def new_rows(self):
        return {k: v for k, v in self.fake.records.items() if k.startswith("recnew")}

    def test_一张卡_点了才写_其他列照原行(self):
        before = json.loads(json.dumps(self.fake.records))
        r = self.split()
        self.assertEqual(r["status"], "waiting_confirm", r)
        self.assertEqual(self.fake.records, before)
        card = self.fake.card_text()
        for w in ("把小满、阿柚按「SPU」拆成 5 行？", "AA1 ｜ BB2", "CC3 ｜ AA1 ｜ DD4", "一格两款分开放", "其他 6 列照原行"):
            self.assertIn(w, card)
        t.click(r["confirm_message_id"], OTHER, "确认拆行")
        self.assertEqual(userbitable.get_write(r["id"])["status"], "waiting_confirm")
        r = self.confirm(r)
        self.assertEqual((r["status"], r["ok_count"]), ("done", 2), r)
        rec = self.fake.records
        self.assertEqual([rec[x]["SPU"] for x in ("rec1", "rec2", "rec3")], [["AA1"], ["CC3"], ["BB2"]])
        self.assertEqual(rec["rec3"], before["rec3"])
        new = list(self.new_rows().values())
        self.assertEqual([x["SPU"] for x in new], [["BB2"], ["AA1"], ["DD4"]])
        self.assertEqual({k: new[0][k] for k in ("KOL", "昵称", "主页", "需发货", "发货时间", "负责人")},
                         {"KOL": "小满", "昵称": "Man\nMan\n\n", "主页": LINK, "需发货": "已发货", "发货时间": 1796054400000, "负责人": [{"id": ME}]})
        self.assertNotIn("昵称", new[1])      # 原行空着的，新行也空着
        self.assertNotIn("汇总", new[0])      # 公式列表里自己算
        order = [c[1].rsplit("/", 1)[1] for c in self.fake.calls if c[1].endswith(("batch_create", "batch_update"))]
        self.assertEqual(order, ["batch_create", "batch_update"])
        self.assertEqual(self.calls("batch_update")[0][2]["records"], [{"record_id": "rec1", "fields": {"SPU": ["AA1"]}},
                                                                       {"record_id": "rec2", "fields": {"SPU": ["CC3"]}}])
        self.assertEqual(len(self.fake.sent), 1)      # 结果写回原卡
        self.assertIn("2 行拆成 5 行了", self.fake.card_text())
        self.assertEqual(r["result"]["side_effects"], [])

    def test_她先手动拆好的不再加(self):
        """Odo 告诉过她急用可以复制整行再各留一款：复制行留了第二款、原行还没改"""
        self.fake.records["rec9"] = dict(self.fake.records["rec1"], SPU=["BB2"], 修改时间=5)
        r = self.split(["rec1"])
        self.assertIn("BB2，不再加", self.fake.card_text())
        r = self.confirm(r)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(self.new_rows(), {})
        self.assertEqual((self.fake.records["rec1"]["SPU"], self.fake.records["rec9"]["SPU"]), (["AA1"], ["BB2"]))

    def test_复制行留的是第一款_原行就留第二款(self):
        self.fake.records["rec9"] = dict(self.fake.records["rec1"], SPU=["AA1"])
        self.confirm(self.split(["rec1"]))
        self.assertEqual(self.fake.records["rec1"]["SPU"], ["BB2"])
        self.assertEqual(self.new_rows(), {})

    def test_整行复制了还没改_不拆_说明原因(self):
        self.fake.records["rec9"] = dict(self.fake.records["rec1"])
        r = self.split(["rec1"])
        self.assertEqual(r["status"], "done")
        self.assertIn("一模一样", r["error"])
        self.assertEqual(self.fake.sent, [])
        r = self.split()      # 别的行照拆，卡上写明这行没拆
        self.assertIn("这几行先不拆", self.fake.card_text())
        self.confirm(r)
        self.assertEqual(self.fake.records["rec1"]["SPU"], ["AA1", "BB2"])
        self.assertEqual(self.fake.records["rec2"]["SPU"], ["CC3"])

    def test_发卡后她手动拆了(self):
        r = self.split(["rec1"])
        self.fake.records["rec9"] = dict(self.fake.records["rec1"], SPU=["BB2"])
        self.fake.records["rec1"]["SPU"] = ["AA1"]
        r = self.confirm(r)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual((self.new_rows(), self.calls("batch_update")), ({}, []))

    def test_发卡后换了款_不动这一行_别的照拆(self):
        r = self.split()
        self.fake.records["rec1"]["SPU"] = ["AA1", "DD4"]
        r = self.confirm(r)
        self.assertEqual(r["status"], "partial", r)
        self.assertEqual(self.fake.records["rec1"]["SPU"], ["AA1", "DD4"])
        self.assertEqual(self.fake.records["rec2"]["SPU"], ["CC3"])
        self.assertEqual({x["KOL"] for x in self.new_rows().values()}, {"阿柚"})
        self.assertIn("拆好 1 行，1 行要看一下", self.fake.card_text())
        self.assertIn("你确认时是 AA1、BB2，我去拆的时候是 AA1、DD4", self.fake.card_text())

    def test_发卡后补了别的列_新行也带上(self):
        r = self.split(["rec2"])
        self.fake.records["rec2"]["昵称"] = "Yo"
        self.assertEqual(self.confirm(r)["status"], "done")
        self.assertEqual([x["昵称"] for x in self.new_rows().values()], ["Yo", "Yo"])

    def test_新行对不上_原行不动(self):
        self.fake.drop_new = {"主页"}
        r = self.confirm(self.split(["rec1"]))
        self.assertEqual(r["status"], "partial", r)
        self.assertEqual(r["result"]["mismatch"][0]["field"], "主页")
        self.assertEqual(self.fake.records["rec1"]["SPU"], ["AA1", "BB2"])
        self.assertEqual(self.calls("batch_update"), [])

    def test_加完新行断了_重发接着做_不加第二遍(self):
        r = self.split(["rec1"])
        self.fake.errors["batch_update"] = 1254291
        r = self.confirm(r)
        self.assertEqual(r["status"], "failed")
        self.assertIn("新行已经加了 1 行", r["error"])
        self.assertIn("没有拆完", self.fake.card_text())
        self.assertNotIn("重发", self.fake.card_text())
        self.assertEqual(self.confirm(self.split(["rec1"]))["status"], "done")
        self.assertEqual(len(self.calls("batch_create")), 1)
        self.assertEqual((self.fake.records["rec1"]["SPU"], len(self.new_rows())), (["AA1"], 1))

    def test_重启打断_接着拆完_没记下新行编号也不重复(self):
        r = self.split(["rec1"])
        plan = userbitable.get_write(r["id"])["plan"]
        self.fake.records["recnew9"] = json.loads(json.dumps(plan["rows"][0]["adds"][0]["fields"]))
        self.fake.records["recnew9"]["修改时间"] = 1
        store.db().execute("UPDATE user_writes SET status='running', confirmed_at=1 WHERE id=?", (r["id"],))
        store.db().commit()
        userbitable.recover()
        r = userbitable.get_write(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(self.calls("batch_create"), [])
        self.assertEqual(self.fake.records["rec1"]["SPU"], ["AA1"])

    def test_授权中途失效_重新授权后接着做(self):
        r = self.split(["rec1"])
        self.fake.errors["batch_get"] = 99991679
        t.click(r["confirm_message_id"], ME, "确认拆行")
        self.assertEqual(t.wait_status(r["id"], ["waiting_auth"])["status"], "waiting_auth")
        userbitable.resume(ME)
        self.assertEqual(t.wait_status(r["id"], userbitable.FINAL)["status"], "done")
        self.assertEqual((len(self.calls("batch_create")), self.fake.records["rec1"]["SPU"]), (1, ["AA1"]))

    def test_复制不了的列_文字里的人和链接_停下(self):
        self.fake.records["rec1"]["截图"] = [{"file_token": "x", "name": "a.png"}]
        r = self.split()
        self.assertEqual(r["status"], "failed")
        self.assertIn("截图", r["error"])
        self.assertEqual((self.fake.sent, self.calls("batch_create")), ([], []))
        for seg, bad in (([{"type": "mention", "text": "@小满"}], True), ([{"type": "url", "text": "点这里", "link": "https://a.com/b"}], True),
                         ([{"type": "url", "text": "https://a.com/b", "link": "https://a.com/b"}], False),
                         ([{"type": "url", "text": "a@b.com", "link": "mailto:a@b.com"}, {"type": "text", "text": "\n二"}], False)):
            if bad:
                self.assertRaises(userbitable.WriteError, userbitable._copy_value, seg, 1, "备注")
            else:
                self.assertEqual(userbitable._copy_value(seg, 1, "备注"), "".join(x["text"] for x in seg))

    def test_只有一款_不是多选_没这列_写错编号(self):
        r = self.split(["rec3"])
        self.assertEqual((r["status"], self.fake.sent), ("done", []))
        self.assertIn("没有要处理的", r["error"])
        self.assertIn("不是多选", self.split(field="KOL")["error"])
        self.assertIn("没有这个字段", self.split(field="没这列")["error"])
        for bad in ([], ["abc"], ["rec1", "rec1"]):
            self.assertRaises(ValueError, self.split, bad)

    def test_没有加行权限先授权_取消不动(self):
        t.give_token(t.ALL)
        r = self.split()
        self.assertEqual(r["status"], "waiting_auth")
        self.assertIn("按「SPU」拆开", self.fake.card_text())
        t.give_token(t.ADD_ALL)
        r = self.split()
        t.click(r["confirm_message_id"], ME, "先不拆")
        self.assertEqual(t.wait_status(r["id"], userbitable.FINAL)["status"], "cancelled")
        self.assertEqual((self.calls("batch_create"), self.calls("batch_update")), ([], []))

    def run_cmd(self, *more):
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["bitable-split", "--user", ME, "--app", APP, "--table", TABLE, "--field", "SPU", "--record", "rec1", "--record", "rec2",
                  "--reason", "分开放", "--flow", "test.split", "--identity", "Odo 是测试身份", *more])
        return json.loads(buf.getvalue())

    def test_命令_先看不写(self):
        out = self.run_cmd("--dry-run")
        self.assertEqual([len(r["adds"]) for r in out["plan"]["rows"]], [1, 2])
        self.assertEqual((self.fake.sent, store.db().execute("SELECT COUNT(*) FROM user_writes").fetchone()[0]), ([], 0))
        self.assertEqual(self.run_cmd()["status"], "waiting_confirm")

    def test_登记点和标题(self):
        self.assertEqual(policy.TOOL_TIER["bitable-split"], "business")
        self.assertIn("bitable-split", drain.TABLE_CMDS)
        self.assertEqual(confirmtitle.split(["a", "b", "c", "d", "e"], "SPU", 10), "把 5 行按「SPU」拆成 10 行？")
        self.confirm(self.split(["rec1"]))
        n = len(self.fake.sent)
        for _, _, go in cardrestyle.bitable_cards(0):
            self.assertTrue(go())
        self.assertEqual(len(self.fake.sent), n)
        self.assertIn("1 行拆成 2 行了", self.fake.card_text())



if __name__ == "__main__":
    import unittest
    unittest.main()
