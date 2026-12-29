"""本人聊天待办表：用内存里的假飞书跑建表、一天一页、去重、跨日接续、标红、核对。

    python3 -m unittest tests.test_chattodo -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import os
import re
import tempfile
import unittest

os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
from odo import chattodo, store, usersheet  # noqa: E402

ME = "ou_fifi"


class FakeFeishu:
    def __init__(self):
        self.books = {}
        self.calls = []
        self.default_link = "tenant_readable"
        self.lose_write = False

    def _cells(self, ref):
        m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
        c = 0
        for ch in m.group(1):
            c = c * 26 + ord(ch) - 64
        return int(m.group(2)), c

    def _sheet(self, obj, sid):
        return self.books[obj]["sheets"][sid]

    def __call__(self, token, method, path, step, **kw):
        self.calls.append((method, path))
        js, params = kw.get("json") or {}, kw.get("params") or {}
        if path == "/sheets/v3/spreadsheets" and method == "POST":
            obj = f"sht{len(self.books) + 1}"
            self.books[obj] = {"pub": {"link_share_entity": self.default_link, "external_access_entity": "open"},
                               "members": [{"member_id": ME}], "sheets": {"s0": {"title": "Sheet1", "cells": {}, "rows": 200, "styles": {}}},
                               "formats": []}
            return {"spreadsheet": {"spreadsheet_token": obj, "url": f"https://x.feishu.cn/sheets/{obj}"}}
        obj = path.split("/")[4] if path.startswith("/drive") else path.split("/")[4]
        b = self.books[obj]
        if "/permissions/" in path and path.endswith("/public"):
            if method == "PATCH":
                b["pub"].update(js)
            return {"permission_public": dict(b["pub"])}
        if path.endswith("/members"):
            return {"items": b["members"]}
        if path.endswith("/sheets/query"):
            return {"sheets": [{"sheet_id": k, "title": v["title"], "grid_properties": {"row_count": v["rows"]}}
                               for k, v in b["sheets"].items()]}
        if path.endswith("/sheets_batch_update"):
            req = js["requests"][0]
            if "addSheet" in req:
                self.seq = getattr(self, "seq", 0) + 1
                sid = f"s{self.seq}"
                b["sheets"][sid] = {"title": req["addSheet"]["properties"]["title"], "cells": {}, "rows": 200, "styles": {}}
                return {"replies": [{"addSheet": {"properties": {"sheetId": sid}}}]}
            del b["sheets"][req["deleteSheet"]["sheetId"]]
            return {}
        if path.endswith("/values_batch_update"):
            if self.lose_write:
                return {}
            for vr in js["valueRanges"]:
                sid, rng = vr["range"].split("!")
                r0, c0 = self._cells(rng.split(":")[0])
                for i, row in enumerate(vr["values"]):
                    for j, v in enumerate(row):
                        self._sheet(obj, sid)["cells"][(r0 + i, c0 + j)] = v
            return {}
        if "/values/" in path:
            sid, rng = path.split("/values/")[1].split("!")
            (r1, c1), (r2, c2) = [self._cells(x) for x in rng.split(":")]
            cells = self._sheet(obj, sid)["cells"]
            last = max([r for r, _ in cells] + [0])
            vals = [[cells.get((r, c)) for c in range(c1, c2 + 1)] for r in range(r1, min(r2, last) + 1)]
            return {"valueRange": {"values": vals}}
        if path.endswith("/dimension_range"):
            if method == "POST":
                self._sheet(obj, js["dimension"]["sheetId"])["rows"] += js["dimension"]["length"]
            return {}
        if path.endswith("/condition_formats/batch_create"):
            b["formats"] += js["sheet_condition_formats"]
            return {}
        if path.endswith("/condition_formats"):
            return {"sheet_condition_formats": [f for f in b["formats"] if f["sheet_id"] == params["sheet_ids"]]}
        if path.endswith("/styles_batch_update"):
            n = 0
            for d in js["data"]:
                for rg in d["ranges"]:
                    sid, a = rg.split("!")
                    (r1, _), (r2, _) = [self._cells(x) for x in a.split(":")]
                    for r in range(r1, r2 + 1):
                        self._sheet(obj, sid)["styles"][r] = d["style"]["foreColor"]
                    n += r2 - r1 + 1
            return {"totalUpdatedRows": n}
        raise AssertionError(f"没模拟的接口 {method} {path}")


def item(key, done="否", summary="要报价", replied="是"):
    return {"key": key, "source": "张三", "summary": summary, "replied": replied, "done": done, "follow_up": "等回复"}


class ChatTodoTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta")
        store.db().execute("DELETE FROM user_writes")
        store.db().commit()
        self.fs = FakeFeishu()
        self._orig = (chattodo._api, usersheet._token, chattodo._token)
        chattodo._api = self.fs
        chattodo._token = lambda *a, **k: "tok"

    def tearDown(self):
        chattodo._api, usersheet._token, chattodo._token = self._orig

    def run_sync(self, items, day="2026-11-27", **kw):
        return chattodo.sync(ME, items, "小禾要求整理个人待办", "oms.todo_scan", day=day, settle=0, **kw)

    def book(self):
        return self.fs.books[chattodo.state(ME)["obj"]]

    def test_first_run_creates_private_sheet_and_paints(self):
        r = self.run_sync([item("a"), item("b", done="是"), item("c", done="待确认")], scanned_until="2026-11-27T14:00:00+08:00")
        self.assertEqual(r["status"], "done", r)
        self.assertTrue(r["new_spreadsheet"])
        self.assertEqual(r["access"]["link_share"], "closed")
        self.assertTrue(r["access"]["private"])
        self.assertEqual((r["added"], r["rows_today"], r["open_today"]), (3, 3, 2))
        sheets = self.book()["sheets"]
        self.assertEqual([v["title"] for v in sheets.values()], ["11-27"])   # 空白 Sheet1 删了
        sh = list(sheets.values())[0]
        self.assertEqual([sh["cells"][(1, c)] for c in range(1, 7)], chattodo.HEADER)
        self.assertFalse(any("否" in h for h in chattodo.HEADER))   # 条件格式挂整列，表头带「否」会变红
        self.assertEqual(sh["styles"], {2: chattodo.RED, 3: chattodo.NORMAL, 4: chattodo.RED})
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-11-27T14:00:00+08:00")

    def test_rerun_dedupes_and_updates(self):
        self.run_sync([item("a"), item("b")])
        r = self.run_sync([item("a"), item("b", done="是"), item("c")])
        self.assertEqual((r["added"], r["updated"], r["unchanged"], r["rows_today"]), (1, 1, 1, 3))
        self.assertFalse(r["new_spreadsheet"])
        self.assertEqual(len(self.fs.books), 1)
        sh = list(self.book()["sheets"].values())[0]
        self.assertEqual(sh["styles"][3], chattodo.NORMAL)

    def test_next_day_carries_open_items_and_keeps_snapshot(self):
        self.run_sync([item("a"), item("b", done="是")])
        r = self.run_sync([item("c")], day="2026-11-28")
        self.assertEqual(r["status"], "done", r)
        self.assertEqual((r["carried"], r["added"], r["rows_today"]), (1, 1, 2))
        titles = sorted(v["title"] for v in self.book()["sheets"].values())
        self.assertEqual(titles, ["11-27", "11-28"])
        st = chattodo.state(ME)
        old = self.book()["sheets"][st["days"]["2026-11-27"]]
        self.assertEqual(old["cells"][(3, 6)], "b")   # 前一天快照原样

    def test_carried_item_closed_next_day_updates_in_place(self):
        self.run_sync([item("a")])
        r = self.run_sync([item("a", done="是")], day="2026-11-28")
        self.assertEqual((r["carried"], r["added"], r["updated"], r["open_today"]), (1, 0, 1, 0))

    def test_not_private_after_create_fails(self):
        orig = FakeFeishu.__call__

        def no_close(fs, token, method, path, step, **kw):
            if method == "PATCH":
                return {}
            return orig(fs, token, method, path, step, **kw)
        FakeFeishu.__call__ = no_close
        try:
            with self.assertRaises(usersheet.SheetError):
                self.run_sync([item("a")])
        finally:
            FakeFeishu.__call__ = orig
        self.assertFalse(chattodo.state(ME).get("obj"))

    def test_lost_write_reports_failed_and_keeps_cursor(self):
        self.run_sync([item("a")], scanned_until="T1")
        self.fs.lose_write = True
        r = self.run_sync([item("b")], scanned_until="T2")
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["mismatched_keys"], ["b"])
        self.assertEqual(chattodo.status(ME)["scanned_until"], "T1")

    def test_scanned_until_stops_at_userscan_hold(self):   # 有没核实的消息，断点不能跨过去
        from odo import userscan
        hold = 1795758000   # 11-27 13:40 北京时间
        store.set_meta(userscan._hold_key(ME), {"oc_g": hold})
        r = self.run_sync([item("a")], scanned_until="2026-11-27T14:00:00+08:00")
        self.assertEqual(r["status"], "done")
        self.assertIn("held", r)
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-11-27T13:39:59+08:00")
        self.assertEqual(chattodo.status(ME)["hold_from"], "2026-11-27T13:40:00+08:00")
        r = self.run_sync([item("a")], scanned_until="2026-11-27T13:00:00+08:00")   # 已提交的断点不往回退
        self.assertNotIn("held", r)
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-11-27T13:39:59+08:00")

    def test_scanned_until_before_hold_advances(self):
        from odo import userscan
        store.set_meta(userscan._hold_key(ME), {"oc_g": 1795758000})   # 11-27 13:40
        r = self.run_sync([item("a")], scanned_until="2026-11-27T13:00:00+08:00")
        self.assertNotIn("held", r)
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-11-27T13:00:00+08:00")

    def test_hold_before_committed_cursor_is_ignored(self):   # 别的任务扫历史留下的卡点不拦清单
        from odo import userscan
        self.run_sync([item("a")], scanned_until="2026-12-09T16:11:28+08:00")
        aug9 = 1786204800   # 2026-08-09 00:00 北京时间
        store.set_meta(userscan._hold_key(ME), {"oc_a": aug9, "oc_b": aug9})
        self.assertNotIn("hold_from", chattodo.status(ME))
        r = self.run_sync([item("a")], scanned_until="2026-12-09T20:00:00+08:00")
        self.assertEqual(r["status"], "done")
        self.assertNotIn("held", r)
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-12-09T20:00:00+08:00")
        self.assertEqual(userscan.holds(ME), {"oc_a": aug9, "oc_b": aug9})   # 别的任务的卡点照留

    def test_hold_inside_window_still_blocks_and_never_rewinds(self):
        from odo import userscan
        self.run_sync([item("a")], scanned_until="2026-12-09T16:11:28+08:00")
        aug9, dec9_18 = 1786204800, 1796810400   # 08-09 00:00、12-09 18:00 北京时间
        store.set_meta(userscan._hold_key(ME), {"oc_a": [aug9, dec9_18]})   # 同一个会话：旧卡点没盖掉新卡点
        self.assertEqual(chattodo.status(ME)["hold_from"], "2026-12-09T18:00:00+08:00")
        r = self.run_sync([item("a")], scanned_until="2026-12-09T20:00:00+08:00")
        self.assertIn("held", r)
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-12-09T17:59:59+08:00")
        store.set_meta(userscan._hold_key(ME), {"oc_a": [aug9, dec9_18]})   # 卡点就在断点后一秒：原地不动，也不往回退
        r = self.run_sync([item("a")], scanned_until="2026-12-09T20:00:00+08:00")
        self.assertEqual(chattodo.status(ME)["scanned_until"], "2026-12-09T17:59:59+08:00")

    def test_audit_has_no_content(self):
        self.run_sync([item("a", summary="机密的聊天内容")])
        rows = store.db().execute("SELECT updates, result, table_name FROM user_writes").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("机密", "".join(str(x) for x in rows[0]))

    def test_validation(self):
        with self.assertRaises(usersheet.SheetError):
            chattodo.normalize([item("a"), item("a")])
        with self.assertRaises(usersheet.SheetError):
            chattodo.normalize([item("a", done="也许")])
        with self.assertRaises(usersheet.SheetError):
            chattodo.normalize([{"key": "x", "source": "", "summary": "s"}])
        self.assertEqual(chattodo.normalize([item("a", done="")])[0][3], "待确认")

    def test_dry_run_writes_nothing(self):
        r = self.run_sync([item("a")], dry_run=True)
        self.assertEqual(r["status"], "dry_run")
        self.assertEqual(self.fs.calls, [])

    def test_read_returns_rows_but_query_log_only_counts(self):
        store.db().execute("DELETE FROM user_queries")
        self.run_sync([item("a", summary="机密的聊天内容"), item("b", done="是")])
        r = chattodo.read(ME, "小禾要求整理个人待办", "oms.todo_scan", day="2026-11-27")
        self.assertEqual((r["status"], r["count"], r["open"]), ("done", 2, 1))
        self.assertEqual([x["key"] for x in r["rows"]], ["a", "b"])
        self.assertEqual(r["rows"][0]["summary"], "机密的聊天内容")
        q = store.db().execute("SELECT * FROM user_queries").fetchall()
        self.assertEqual(len(q), 1)
        self.assertEqual((q[0]["status"], q[0]["result_count"]), ("done", 2))
        self.assertNotIn("机密", "".join(str(x) for x in tuple(q[0])))

    def test_read_missing_day(self):
        self.run_sync([item("a")])
        r = chattodo.read(ME, "r", "f", day="2026-11-28")
        self.assertEqual((r["status"], r["rows"], r["days"]), ("no_day", [], ["2026-11-27"]))

    def test_generic_read_refuses_chat_todo_sheet(self):
        from odo import knowledge
        self.run_sync([item("a")])
        obj = chattodo.state(ME)["obj"]
        self.assertEqual(chattodo.sheet_owner(obj), ME)
        self.assertIsNone(chattodo.sheet_owner("other"))
        with self.assertRaises(ValueError) as cm:
            knowledge.read(ME, "r", "f", "签名", type="sheet", token=obj)
        self.assertIn("chat-todo", str(cm.exception))
        with self.assertRaises(ValueError):
            knowledge.read(ME, "r", "f", "签名", url=f"https://x.feishu.cn/sheets/{obj}")


if __name__ == "__main__":
    unittest.main()
