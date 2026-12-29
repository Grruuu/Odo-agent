"""bitable-read 只读多维表格查询命令单测（不连飞书）。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import bitableread  # noqa: E402


class BitableReadTest(unittest.TestCase):
    def test_no_token_sends_auth_card(self):
        with mock.patch.dict(_os.environ, {"ODO_DRY_RUN": ""}), \
             mock.patch.object(bitableread, "valid_token", return_value=None), \
             mock.patch.object(bitableread, "send_auth_card", return_value="om_card") as card:
            with self.assertRaises(bitableread.BitableReadError) as e:
                bitableread.read_schema("ou_nobody", "app1", "tbl1")
        self.assertIn("已给他发了授权卡", str(e.exception))
        self.assertEqual(card.call_args[0][0], "ou_nobody")

    def test_missing_scope_sends_auth_card(self):
        from types import SimpleNamespace
        from odo.feishu import FeishuError
        args = SimpleNamespace(user="ou_1", app="app1", table="tbl1", view="vew1", url=None, where=None,
                               record=None, schema=False, fields=None, keyword=None, limit=5)
        err = FeishuError("以用户身份读多维表格", 99991679, "need base:record:retrieve")
        with mock.patch.dict(_os.environ, {"ODO_DRY_RUN": ""}), \
             mock.patch.object(bitableread, "valid_token", return_value="tok_1"), \
             mock.patch.object(bitableread, "_ureq", side_effect=err), \
             mock.patch.object(bitableread, "send_auth_card", return_value="om_card") as card:
            with self.assertRaises(bitableread.BitableReadError) as e:
                bitableread.main(args)
        self.assertIn("已给他发了授权卡", str(e.exception))
        self.assertEqual(card.call_args[0][0], "ou_1")
        self.assertIn("base:record:retrieve", card.call_args[1]["scope"])
        # 授过权只缺「查询记录」：卡片和报错都说清为什么又要点
        self.assertIn("之前授过权", "".join(card.call_args[0][2]))
        self.assertIn("直接读某一行不需要", str(e.exception))

    def test_job_session_skips_without_card(self):
        from odo.userauth import AuthCardSkipped
        skip = AuthCardSkipped("send_auth_card", None, "x")
        with mock.patch.dict(_os.environ, {"ODO_DRY_RUN": ""}), \
             mock.patch.object(bitableread, "valid_token", return_value=None), \
             mock.patch.object(bitableread, "send_auth_card", side_effect=skip):
            with self.assertRaises(bitableread.BitableReadError) as e:
                bitableread.read_schema("ou_nobody", "app1", "tbl1")
        self.assertIn("跳过", str(e.exception))
        self.assertNotIn("发了授权卡", str(e.exception))

    def test_cli_error_exits_cleanly(self):
        """bitable-read 出错时报一句错退出，不因 main() 里别处的局部 import 崩成 UnboundLocalError"""
        import io
        from odo import __main__ as cli
        err = io.StringIO()
        with mock.patch.dict(_os.environ, {"ODO_LOCAL": "1"}), mock.patch.object(_sys, "stderr", err), \
             mock.patch.object(bitableread, "main", side_effect=bitableread.BitableReadError("读不了")):
            with self.assertRaises(SystemExit) as e:
                cli.main(["bitable-read", "--app", "app1", "--table", "tbl1"])
        self.assertEqual(e.exception.code, 1)
        self.assertIn("读不了", err.getvalue())

    def test_other_feishu_error_no_card(self):
        from types import SimpleNamespace
        from odo.feishu import FeishuError
        args = SimpleNamespace(user="ou_1", app="app1", table="tbl1", view=None, url=None, where=None,
                               record=None, schema=False, fields=None, keyword=None, limit=5)
        with mock.patch.object(bitableread, "valid_token", return_value="tok_1"), \
             mock.patch.object(bitableread, "_ureq", side_effect=FeishuError("读", 91403, "no perm")), \
             mock.patch.object(bitableread, "send_auth_card") as card:
            with self.assertRaises(FeishuError):
                bitableread.main(args)
        card.assert_not_called()

    def test_wrong_field_name_lists_real_fields(self):
        """字段名写错：报错里列出这张表有的字段，不发授权卡"""
        from types import SimpleNamespace
        from odo.feishu import FeishuError
        args = SimpleNamespace(user="ou_1", app="app1", table="tbl1", view=None, url=None, where=["负责人~王"],
                               record=None, schema=False, fields="客户,运单号,视频连接", keyword=None, limit=5)
        schema = {"fields": [{"name": "客户"}, {"name": "Tracking Number"}, {"name": "视频链接"}, {"name": "负责人"}]}
        with mock.patch.object(bitableread, "read_records", side_effect=FeishuError("以用户身份读多维表格", 1254045, "FieldNameNotFound")), \
             mock.patch.object(bitableread, "read_schema", return_value=schema), \
             mock.patch.object(bitableread, "send_auth_card") as card:
            with self.assertRaises(bitableread.BitableReadError) as cm:
                bitableread.main(args)
        msg = str(cm.exception)
        self.assertIn("表里没有这个字段：运单号、视频连接。", msg)
        self.assertIn("客户、Tracking Number、视频链接、负责人", msg)
        card.assert_not_called()
        with mock.patch.object(bitableread, "read_records", side_effect=FeishuError("读", 1254045, "FieldNameNotFound")), \
             mock.patch.object(bitableread, "read_schema", side_effect=FeishuError("读字段", 91403, "no perm")):
            with self.assertRaises(bitableread.BitableReadError) as cm:
                bitableread.main(args)
        self.assertIn("--schema", str(cm.exception))

    def test_read_schema(self):
        fake_fields = [
            {"field_id": "fld1", "field_name": "客户", "type": 1},
            {"field_id": "fld2", "field_name": "重点项目", "type": 4, "property": {"options": [{"name": "AU05"}, {"name": "TC002"}]}},
        ]
        with mock.patch.object(bitableread, "valid_token", return_value="tok_1"), \
             mock.patch.object(bitableread, "list_fields", return_value=fake_fields):
            res = bitableread.read_schema("ou_1", "app1", "tbl1")
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["fields"][1]["options"], ["AU05", "TC002"])

    def test_read_records_by_keyword_and_by_ids(self):
        fake_resp = {
            "items": [
                {"record_id": "rec1", "fields": {"客户": [{"text": "Chris"}], "SKU": "AA-101"}},
                {"record_id": "rec2", "fields": {"客户": [{"text": "Ben"}], "SKU": "CC-303"}},
            ],
            "has_more": False,
        }
        with mock.patch.object(bitableread, "valid_token", return_value="tok_1"), \
             mock.patch.object(bitableread, "_ureq", return_value=fake_resp):
            res = bitableread.read_records("ou_1", "app1", "tbl1", keyword="ben")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["records"][0]["record_id"], "rec2")

        with mock.patch.object(bitableread, "valid_token", return_value="tok_1"), \
             mock.patch.object(bitableread, "batch_get", return_value=({"rec1": {"客户": "Chris", "SKU": "AA-101"}}, ["rec9"], [])):
            res2 = bitableread.read_records("ou_1", "app1", "tbl1", record_ids=["rec1", "rec9"], field_names=["SKU"])
        self.assertEqual(res2["records"], [{"record_id": "rec1", "fields": {"SKU": "AA-101"}}])
        self.assertEqual(res2["absent"], ["rec9"])


class CreatorTest(unittest.TestCase):
    """谁录的这一行：飞书自己记的创建人，表里没有这一列也给"""
    REC = {"record_id": "rec1", "created_by": {"id": "ou_a", "name": "小周"}, "created_time": 1797996600000,
           "fields": {"负责人": "小林", "链接": "x"}}

    def read(self, resp, **kw):
        seen = {}

        def fake(tok, method, path, step, **k):
            seen.update(k["json"])
            return resp
        with mock.patch.object(bitableread, "valid_token", return_value="t"), mock.patch.object(bitableread, "_ureq", fake), \
             mock.patch("odo.userbitable._ureq", fake):
            return bitableread.read_records("ou_1", "app", "tbl", **kw), seen

    def test_search_with_creator(self):
        r, seen = self.read({"items": [self.REC, {"record_id": "rec2", "fields": {}}], "has_more": False},
                            field_names=["链接"], with_creator=True)
        self.assertTrue(seen["automatic_fields"])
        self.assertEqual(r["records"][0], {"record_id": "rec1", "创建人": {"name": "小周", "open_id": "ou_a"},
                                           "创建时间": "2026-12-23 11:30:00", "fields": {"链接": "x"}})
        self.assertIsNone(r["records"][1]["创建人"])
        self.assertIsNone(r["records"][1]["创建时间"])

    def test_by_record_id(self):
        r, seen = self.read({"records": [self.REC]}, record_ids=["rec1"], with_creator=True)
        self.assertTrue(seen["automatic_fields"])
        self.assertEqual(r["records"][0]["创建人"]["open_id"], "ou_a")

    def test_default_unchanged(self):
        for resp, kw in (({"items": [self.REC], "has_more": False}, {}), ({"records": [self.REC]}, {"record_ids": ["rec1"]})):
            r, seen = self.read(resp, **kw)
            self.assertNotIn("automatic_fields", seen)
            self.assertEqual(set(r["records"][0]), {"record_id", "fields"})


class ShortcutColumnsTest(unittest.TestCase):
    """字段捷径带出来的列接口读不到：要说出来，别让人当成空格子"""
    FIELDS = [{"field_id": "f1", "field_name": "红人昵称", "type": 1, "is_extend": False},
              {"field_id": "f2", "field_name": "社媒全量数据获取", "type": 25, "is_extend": False},
              {"field_id": "f3", "field_name": "播放数", "type": 1, "is_extend": True}]
    RESP = {"items": [{"record_id": "rec1", "fields": {"红人昵称": "Nori"}}], "has_more": False}

    def run_main(self, fields=None, where=None, schema=False, field_list=None):
        import json
        from types import SimpleNamespace
        args = SimpleNamespace(user="ou_1", app="app1", table="tbl1", view=None, url=None, where=where, record=None,
                               schema=schema, fields=fields, keyword=None, limit=5)
        got = {"side_effect": field_list} if isinstance(field_list, Exception) else {"return_value": field_list or self.FIELDS}
        with mock.patch.object(bitableread, "valid_token", return_value="t"), \
             mock.patch.object(bitableread, "_ureq", return_value=self.RESP), \
             mock.patch.object(bitableread, "list_fields", **got):
            return json.loads(bitableread.main(args))

    def test_schema_marks(self):
        r = self.run_main(schema=True)
        self.assertEqual([f["name"] for f in r["fields"] if f.get("字段捷径带出")], ["播放数"])
        self.assertIn("社媒全量数据获取", r["读不到的列"])

    def test_records_note(self):
        self.assertIn("播放数", self.run_main()["读不到的列"])
        self.assertIn("播放数", self.run_main(fields="红人昵称,播放数")["读不到的列"])
        self.assertIn("播放数", self.run_main(where=["播放数=12"])["读不到的列"])
        self.assertIn("播放数", self.run_main(fields="红人昵称", where=["播放数=12"])["读不到的列"])

    def test_no_note_when_not_concerned(self):
        self.assertNotIn("读不到的列", self.run_main(fields="红人昵称"))
        self.assertNotIn("读不到的列", self.run_main(field_list=self.FIELDS[:1]))

    def test_note_failure_does_not_break_read(self):
        from odo.feishu import FeishuError
        r = self.run_main(field_list=FeishuError("读字段", 91403, "no perm"))
        self.assertEqual(r["count"], 1)
        self.assertNotIn("读不到的列", r)


class WhereAndUrlTest(unittest.TestCase):
    RESP = {"items": [
        {"record_id": "rec1", "fields": {"运营": [{"name": "Ben Li", "id": "ou_h"}], "发货单号": "FH-A1", "SKU": "BB-202"}},
        {"record_id": "rec2", "fields": {"运营": [{"name": "Zoe", "id": "ou_c"}], "发货单号": "FH-B2", "SKU": "BB-202"}},
        {"record_id": "rec3", "fields": {"运营": [{"name": "Ben Li", "id": "ou_h"}], "发货单号": "", "SKU": "CC-303"}},
    ], "has_more": False}

    def test_parse_where(self):
        self.assertEqual(bitableread.parse_where(["运营 = Ben Li", "单号~FH-"]), [("运营", "=", "Ben Li"), ("单号", "~", "FH-")])
        with self.assertRaises(bitableread.BitableReadError):
            bitableread.parse_where(["只有字段"])

    def test_where_person_and_contains_and_field_trim(self):
        seen = {}

        def fake(tok, method, path, step, **kw):
            seen.update(kw["json"])
            return self.RESP
        with mock.patch.object(bitableread, "valid_token", return_value="t"), mock.patch.object(bitableread, "_ureq", fake):
            res = bitableread.read_records("ou_1", "app", "tbl", field_names=["SKU"],
                                           where=bitableread.parse_where(["运营=ben li", "发货单号~FH-"]))
        self.assertEqual([r["record_id"] for r in res["records"]], ["rec1"])
        self.assertEqual(res["records"][0]["fields"], {"SKU": "BB-202"})
        self.assertEqual(seen["field_names"], ["SKU", "运营", "发货单号"])

    def test_where_matches_formula_column(self):
        f = {"Views": {"type": 2, "value": [54763]}, "平台": {"type": 1, "value": [{"type": "text", "text": "小红书"}]}}
        self.assertTrue(bitableread.matches(f, [("Views", "=", "54763"), ("平台", "=", "小红书")]))
        self.assertFalse(bitableread.matches(f, [("Views", "=", "547")]))

    def test_resolve_base_url(self):
        url = "https://x.feishu.cn/base/AppTok123?table=tblA&view=vewB"
        self.assertEqual(bitableread.resolve_url("ou_1", url), ("AppTok123", "tblA", "vewB"))

    def test_resolve_url_without_table(self):
        one = [{"table_id": "tblOnly", "name": "视频"}]
        with mock.patch.object(bitableread, "list_tables", return_value=one):
            self.assertEqual(bitableread.resolve_url("ou_1", "https://x.feishu.cn/base/AppTok123"), ("AppTok123", "tblOnly", None))
        two = one + [{"table_id": "tblB", "name": "汇总"}]
        with mock.patch.object(bitableread, "list_tables", return_value=two):
            with self.assertRaises(bitableread.BitableReadError) as e:
                bitableread.resolve_url("ou_1", "https://x.feishu.cn/base/AppTok123")
        self.assertIn("--table tblB", str(e.exception))

    def test_resolve_url_needs_title(self):
        with self.assertRaises(bitableread.BitableReadError) as e:
            bitableread.resolve_url("ou_1", "https://x.feishu.cn/wiki/Wk1?table=tblA")
        self.assertIn("--title", str(e.exception))

    def test_resolve_wiki_url(self):
        from odo import knowledge
        with mock.patch.object(bitableread, "valid_token", return_value="t"), \
             mock.patch.object(knowledge, "_wiki_target", return_value=("bitable", "AppReal")):
            self.assertEqual(bitableread.resolve_url("ou_1", "https://x.feishu.cn/wiki/Wk1?table=tblA", "推广表"),
                             ("AppReal", "tblA", None))


if __name__ == "__main__":
    unittest.main()
