"""以本人身份填电子表格、按 TK 订单号补跟踪号：用内存里的假表格跑。

    python3 -m unittest tests.test_usersheet -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import os
import re
import tempfile
import time
import unittest

os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
from odo import store, usersheet  # noqa: E402

ME = "ou_cathy"
RECENT = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3 * 86400))


class FakeSheet:
    """A1 起的格子；_get/_put 按 A1 区间读写"""
    def __init__(self, rows):
        self.rows = [list(r) for r in rows]
        self.puts = []

    def _rc(self, ref):
        m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        return int(m.group(2)), col

    def get(self, token, obj, rng):
        a, b = rng.split("!")[1].split(":")
        (r1, c1), (r2, c2) = self._rc(a), self._rc(b)
        out = []
        for r in range(r1, r2 + 1):
            row = self.rows[r - 1] if r - 1 < len(self.rows) else []
            out.append([row[c - 1] if c - 1 < len(row) else None for c in range(c1, c2 + 1)])
        return out

    def put(self, token, obj, ranges):
        for x in ranges:
            r, c = self._rc(x["range"].split("!")[1].split(":")[0])
            while len(self.rows[r - 1]) < c:
                self.rows[r - 1].append(None)
            self.rows[r - 1][c - 1] = x["values"][0][0]
            self.puts.append((r, c, x["values"][0][0]))

    def meta(self, token, obj, sheet_id):
        return {"title": "德国、法国客户-木子", "rows": len(self.rows), "cols": max(len(r) for r in self.rows), "frozen": 1}


class Base(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta")
        store.db().commit()
        self.sheet = FakeSheet([
            ["客户ID", "国家", "订单号", "物流跟踪号", "送达时间"],
            ["camana.56", "法国", "576886753584060731", "6G61731226503", "04/28/2026"],
            ["new.kol", "德国", "576900000000000001", None, None],
            ["two.kol", "德国", "576900000000000002", "", ""],
            ["mine", "法国", "576900000000000003", "ALREADY", None],
            ["no.order", "德国", None, None, None],
            ["pending", "法国", "576900000000000004", None, None],
        ])
        self.orig = (usersheet._token, usersheet._meta, usersheet._get, usersheet._put, usersheet.time.sleep)
        usersheet._token = lambda *a, **k: "tok"
        usersheet._meta = self.sheet.meta
        usersheet._get = self.sheet.get
        usersheet._put = self.sheet.put
        usersheet.time.sleep = lambda s: None

    def tearDown(self):
        (usersheet._token, usersheet._meta, usersheet._get, usersheet._put, usersheet.time.sleep) = self.orig


class FillTest(Base):
    def test_fills_blank_only_and_reads_back(self):
        r = usersheet.fill(ME, "obj", "s1", "订单号", "物流跟踪号",
                           [{"key": "576900000000000001", "value": "6G1"}, {"key": "576900000000000003", "value": "OTHER"},
                            {"key": "576886753584060731", "value": "6G61731226503"}, {"key": "999", "value": "x"}],
                           "补跟踪号", "crm.tk_tracking")
        self.assertEqual([w["row"] for w in r["written"]], [3])
        self.assertEqual(self.sheet.rows[2][3], "6G1")
        self.assertEqual(r["conflicts"], [{"row": 5, "key": "576900000000000003", "old": "ALREADY", "new": "OTHER"}])
        self.assertEqual(self.sheet.rows[4][3], "ALREADY")
        self.assertEqual([s["row"] for s in r["same"]], [2])
        self.assertEqual(r["missing_keys"], ["999"])
        row = store.db().execute("SELECT * FROM user_writes ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((row["open_id"], row["table_id"], row["ok_count"], row["status"]), (ME, "s1", 1, "done"))

    def test_dry_run_writes_nothing(self):
        r = usersheet.fill(ME, "obj", "s1", "订单号", "物流跟踪号", [{"key": "576900000000000001", "value": "6G1"}],
                           "补跟踪号", "crm.tk_tracking", dry_run=True)
        self.assertEqual(len(r["planned"]), 1)
        self.assertEqual(self.sheet.puts, [])

    def test_missing_header(self):
        with self.assertRaises(usersheet.SheetError):
            usersheet.fill(ME, "obj", "s1", "订单号", "不存在的列", [], "x", "f")


class AuthTest(unittest.TestCase):
    def test_auth_card_once_a_day(self):
        sent = []
        orig = (usersheet.userauth.valid_token, usersheet.userauth.token_scopes, usersheet.userauth.send_auth_card)
        usersheet.userauth.valid_token = lambda o: "tok"
        usersheet.userauth.token_scopes = lambda o: {"sheets:spreadsheet:read"}
        usersheet.userauth.send_auth_card = lambda *a, **k: sent.append(a)
        try:
            for _ in range(3):
                with self.assertRaises(usersheet.NeedAuth):
                    usersheet._token("ou_x", "补跟踪号", "f")
            self.assertEqual(len(sent), 1)
            usersheet.userauth.token_scopes = lambda o: {"sheets:spreadsheet"}
            self.assertEqual(usersheet._token("ou_x", "补跟踪号", "f"), "tok")
        finally:
            usersheet.userauth.valid_token, usersheet.userauth.token_scopes, usersheet.userauth.send_auth_card = orig


class PrivateSheetAndCopyTest(unittest.TestCase):
    def test_write_private_spreadsheet_creates_locks_writes_and_verifies(self):
        from unittest import mock
        state = {"sheets": {"default_s": "Sheet1"}, "cells": {}}

        def fake_ureq(token, method, path, what, params=None, json=None):
            if path == "/sheets/v3/spreadsheets" and method == "POST":
                return {"spreadsheet": {"spreadsheet_token": "sht_new", "url": "https://feishu.cn/sheets/sht_new"}}
            if path == "/drive/v2/permissions/sht_new/public" and method == "PATCH":
                return {}
            if path == "/drive/v2/permissions/sht_new/public" and method == "GET":
                return {"permission_public": {"link_share_entity": "closed", "external_access_entity": "closed"}}
            if path == "/drive/v1/permissions/sht_new/members" and method == "GET":
                return {"items": [{"member_id": "ou_fifi"}]}
            if path == "/sheets/v3/spreadsheets/sht_new/sheets/query":
                return {"sheets": [{"sheet_id": sid, "title": t} for sid, t in state["sheets"].items()]}
            if path == "/sheets/v2/spreadsheets/sht_new/sheets_batch_update":
                req = json["requests"][0]
                if "addSheet" in req:
                    sid = f"sid_{len(state['sheets'])}"
                    state["sheets"][sid] = req["addSheet"]["properties"]["title"]
                    return {"replies": [{"addSheet": {"properties": {"sheetId": sid}}}]}
                if "deleteSheet" in req:
                    state["sheets"].pop(req["deleteSheet"]["sheetId"], None)
                return {"replies": [{}]}
            if path == "/sheets/v2/spreadsheets/sht_new/style":
                return {}
            raise AssertionError(f"unexpected {method} {path}")

        def fake_put(token, obj, vr):
            for item in vr:
                state["cells"][item["range"]] = item["values"]

        def fake_get(token, obj, rng):
            sid = rng.split("!")[0]
            for k, v in state["cells"].items():
                if k.startswith(sid + "!"):
                    return [v[0]] if rng.endswith("1") else [v[-1]]
            return []

        with mock.patch.object(usersheet, "_token", return_value="tok"), \
             mock.patch.object(usersheet.userauth, "_ureq", side_effect=fake_ureq), \
             mock.patch.object(usersheet, "_put", side_effect=fake_put), \
             mock.patch.object(usersheet, "_get", side_effect=fake_get):
            r = usersheet.write_private_spreadsheet(
                "ou_fifi", "ERP周报 2026-11-29",
                [{"title": "八人汇总", "rows": [["负责人", "销量"], ["木子", 120]]}],
                "周报", "oms.sales_weekly")
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["created"])
        self.assertTrue(r["private"])
        self.assertEqual(r["sheets"][0]["verified"], True)
        self.assertNotIn("default_s", state["sheets"])

    def test_copy_column_fills_blanks_only(self):
        from unittest import mock
        src_data = {"订单号": ["1001", "1002", "1003"], "物流跟踪号": ["TK1", "TK2", ""]}
        filled = []
        with mock.patch.object(usersheet, "_token", return_value="tok"), \
             mock.patch.object(usersheet, "read_columns", return_value=(3, 2, {}, src_data)), \
             mock.patch.object(usersheet, "fill", side_effect=lambda *a, **k: (filled.append(a[5]), {"written": a[5]})[1]):
            r = usersheet.copy_column("ou_cathy", "src_tok", "s1", "dst_tok", "s2", "订单号", "物流跟踪号", "同步跟踪号", "f")
        self.assertEqual(r["source_pairs"], 2)
        self.assertEqual(filled[0], [{"key": "1001", "value": "TK1"}, {"key": "1002", "value": "TK2"}])


if __name__ == "__main__":
    unittest.main()
