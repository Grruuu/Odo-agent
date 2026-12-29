"""sheet-copy：整本复制电子表格、只换文件名。假飞书：应用看得到的和本人看得到的分开。

    python3 -m unittest tests.test_sheetcopy -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import copy
import re
import unittest
from unittest import mock

import requests

from odo import config, policy, sheetcopy, store, userauth  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402
from odo.usersheet import NeedAuth, SheetError  # noqa: E402

ME, SRC, OM = "ou_me", "shtSRC", "om_ask"
URL = f"https://x.feishu.cn/sheets/{SRC}?sheet=s1"


def book(title):
    return {"title": title, "owner": ME, "perm": {ME: "full_access", "app": "edit"}, "public": "tenant_readable", "folder": None, "at": 0,
            "tabs": [{"title": "汇总", "rows": [["月", "额"], ["1月", "=SUM(明细!B1:B2)"]], "merges": [(0, 0, 0, 1)]},
                     {"title": "明细", "rows": [["a", 1], ["b", {"type": "embed-image", "fileToken": "ft0", "text": ""}]], "merges": []}]}


class Feishu:
    """perm：谁能看 / 改；who 是 app 或某个人"""
    def __init__(self):
        self.books = {SRC: book("陈 2027-预估")}
        self.calls, self.n, self.fail = [], 0, {}     # fail[(步骤, 第几次)] = 异常；after 表示做完才出错
        self.after, self.spoil = set(), None

    def call(self, who, method, path, step, params=None, json=None, **kw):
        self.calls.append((who, step))
        nth = sum(1 for c in self.calls if c[1] == step)
        boom = self.fail.get((step, nth))
        if boom and (step, nth) not in self.after:
            raise boom
        r = self.do(who, method, path, params or {}, json or {})
        if boom:
            raise boom
        return r

    def do(self, who, method, path, params, body):
        if path.endswith("/root_folder/meta"):
            return {"token": f"root_{who}"}
        if path == "/drive/v1/files":
            return {"files": [{"token": t, "name": b["title"], "type": "sheet", "url": f"u/{t}", "created_time": str(b["at"])}
                              for t, b in self.books.items() if b["folder"] == params["folder_token"]]}
        tok = re.search(r"(sht\w+)", path).group(1)
        b = self.books[tok]
        if who not in b["perm"]:
            raise FeishuError("x", 1063002, "Permission denied")
        if path.endswith("/copy"):
            self.n += 1
            new = f"shtN{self.n}"
            c = copy.deepcopy(b)
            c.update(title=body["name"], perm={who: "full_access"}, folder=body["folder_token"], at=store.now())
            c["tabs"][1]["rows"][1][1]["fileToken"] = new
            if self.spoil:
                self.spoil(c)
            self.books[new] = c
            return {"file": {"token": new, "url": f"u/{new}", "name": body["name"]}}
        if path.endswith("/members/auth"):
            return {"auth_result": b["perm"][who] in ("edit", "full_access")}
        if path.endswith("/transfer_owner"):
            assert params["remove_old_owner"] == "true"
            b["perm"] = {body["member_id"]: "full_access"}
            return {}
        if path.endswith("/members"):
            return {"items": [{"member_id": k, "perm": v} for k, v in b["perm"].items()]}
        if path.endswith("/public"):
            if method == "PATCH":
                b["public"] = body["link_share_entity"]
            return {"permission_public": {"link_share_entity": b["public"], "external_access_entity": "closed"}}
        if path.endswith("/sheets/query"):
            return {"sheets": [{"sheet_id": f"s{i}", "title": t["title"], "grid_properties": {"row_count": len(t["rows"]), "column_count": 2},
                                "merges": [dict(zip(("start_row_index", "start_column_index", "end_row_index", "end_column_index"), m))
                                           for m in t["merges"]]} for i, t in enumerate(b["tabs"])]}
        m = re.search(r"/values/s(\d+)!", path)
        if m:
            return {"valueRange": {"values": copy.deepcopy(b["tabs"][int(m.group(1))]["rows"])}}
        return {"spreadsheet": {"title": b["title"]}}


class SheetCopyTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta WHERE key LIKE 'sheet_copy:%'")
        store.db().execute("DELETE FROM user_writes")
        store.db().commit()
        self.fs, self.token, self.enough, self.cards = Feishu(), "tok", True, []
        for p in (mock.patch.object(sheetcopy, "_as_app", lambda: lambda *a, **k: self.fs.call("app", *a, **k)),
                  mock.patch.object(userauth, "_ureq", lambda tok, *a, **k: self.fs.call(ME, *a, **k)),
                  mock.patch.object(userauth, "valid_token", lambda oid: self.token),
                  mock.patch.object(userauth, "scopes_ok", lambda oid, scope: self.enough),
                  mock.patch.object(userauth, "send_auth_card", lambda *a, **k: self.cards.append(k) or "om_card"),
                  mock.patch.object(sheetcopy.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def run_copy(self, names=("马 2027-预估", "李 2027-预估", "李 2027-预估"), message=OM, **k):
        return sheetcopy.copy_sheets(ME, URL, list(names), message, "原话", "odo.test", **k)

    def copies(self):
        return {t: b for t, b in self.fs.books.items() if t != SRC}

    def test_copies_as_app_and_hands_over(self):
        before = copy.deepcopy(self.fs.books[SRC])
        self.enough = False   # 他没授过复制的权限也不用授权
        r = self.run_copy()
        self.assertEqual((r["status"], r["as"], r["done"], r["formulas"], r["merges"]), ("done", "app", 3, 1, 1))
        self.assertEqual(r["same_name"], ["李 2027-预估"])
        self.assertEqual(len({c["url"] for c in r["copies"]}), 3)
        self.assertEqual([b["title"] for b in self.copies().values()], ["马 2027-预估", "李 2027-预估", "李 2027-预估"])
        for b in self.copies().values():
            self.assertEqual((b["perm"], b["public"]), ({ME: "full_access"}, "closed"))
        self.assertEqual(self.fs.books[SRC], before)
        self.assertEqual(self.cards, [])
        self.assertEqual(store.db().execute("SELECT status, ok_count FROM user_writes").fetchone()[:], ("done", 3))

    def test_rerun_makes_nothing_new_but_new_message_does(self):
        a = self.run_copy()
        b = self.run_copy()
        self.assertEqual([c["url"] for c in a["copies"]], [c["url"] for c in b["copies"]])
        self.assertEqual(len(self.copies()), 3)
        self.run_copy(names=["李 2027-预估"], message="om_again")
        self.assertEqual(len(self.copies()), 4)

    def test_lost_response_stops_then_finds_it(self):
        self.fs.fail[("复制表格", 2)] = requests.Timeout("t")
        self.fs.after.add(("复制表格", 2))   # 飞书其实建出来了，只是没等到回话
        r = self.run_copy()
        self.assertEqual([c["status"] for c in r["copies"]], ["done", "unknown"])
        r = self.run_copy()
        self.assertEqual((r["status"], len(self.copies())), ("done", 3))

    def test_lost_response_not_created(self):
        self.fs.fail[("复制表格", 1)] = FeishuError("复制表格", 502, "bad gateway")
        self.assertEqual(self.run_copy(["马"])["copies"][0]["status"], "unknown")
        self.assertEqual(self.run_copy(["马"])["copies"][0]["status"], "unknown")   # 刚过一会儿：再等等，不急着重建
        self.assertEqual(self.copies(), {})
        now = store.now()
        with mock.patch.object(store, "now", lambda: now + sheetcopy.SETTLE + 1):
            self.assertEqual(self.run_copy(["马"])["status"], "done")
        self.assertEqual(len(self.copies()), 1)

    def test_transfer_response_lost(self):
        self.fs.fail[("把副本转给本人", 1)] = requests.Timeout("t")
        self.fs.after.add(("把副本转给本人", 1))
        self.assertEqual(self.run_copy(["马"])["status"], "failed")
        self.assertEqual(self.run_copy(["马"])["status"], "done")
        self.assertEqual(len(self.copies()), 1)

    def test_refused_can_be_retried_and_busy_waits(self):
        self.fs.fail[("复制表格", 1)] = FeishuError("复制表格", 1061045, "retry")
        self.fs.fail[("复制表格", 2)] = FeishuError("复制表格", 1061004, "forbidden")
        self.assertEqual(self.run_copy(["马"])["copies"][0]["status"], "failed")
        self.assertEqual(self.run_copy(["马"])["status"], "done")

    def test_waits_while_feishu_is_processing(self):
        """第 1 份刚复制完，读分页报 ContentMeta is processing"""
        busy = FeishuError("读表格分页", 601124041, "ContentMeta is processing")
        self.fs.fail.update({("读表格分页", n): busy for n in (2, 3)})   # 第 1 次读的是原表
        r = self.run_copy(["马"])
        self.assertEqual((r["status"], len(self.copies())), ("done", 1))

    def test_processing_too_long_fails_then_rerun_finishes(self):
        busy = FeishuError("读表格分页", 601124041, "ContentMeta is processing")
        self.fs.fail.update({("读表格分页", n): busy for n in range(2, 12)})
        self.assertEqual(self.run_copy(["马"])["status"], "failed")
        self.assertEqual(self.run_copy(["马"])["status"], "done")
        self.assertEqual(len(self.copies()), 1)

    def test_mismatch_is_not_handed_over(self):
        self.fs.spoil = lambda c: c["tabs"][0]["rows"][1].__setitem__(1, 3)   # 公式变成了数
        r = self.run_copy(["马"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("「汇总」内容或公式不一样", r["copies"][0]["error"])
        self.assertEqual(list(self.copies().values())[0]["perm"], {"app": "full_access"})

    def test_viewer_goes_by_his_own_identity(self):
        self.fs.books[SRC]["perm"][ME] = "view"   # 只能看的人不借应用的编辑权限
        r = self.run_copy(["马"])
        self.assertEqual((r["status"], r["as"]), ("done", "user"))
        self.assertNotIn(("app", "复制表格"), self.fs.calls)
        self.assertNotIn((ME, "把副本转给本人"), self.fs.calls)

    def test_app_without_access_asks_for_auth_once_needed(self):
        del self.fs.books[SRC]["perm"]["app"]
        self.enough = False
        self.assertEqual(self.run_copy(dry_run=True)["as"], "user")
        self.assertEqual(self.cards, [])
        with self.assertRaises(NeedAuth):
            self.run_copy()
        self.assertEqual(self.cards[0]["scope"], sheetcopy.SHEET_COPY_SCOPES)
        self.assertEqual(self.copies(), {})

    def test_handover_takes_effect_late(self):
        """实测：刚转完读协作者，应用还在里面，几秒后才没"""
        real, seen = sheetcopy._sheet_access, []
        def late(tok, obj, oid):
            seen.append(obj)
            return {"private": False, "others": 1} if len(seen) <= 3 else real(tok, obj, oid)
        with mock.patch.object(sheetcopy, "_sheet_access", late):
            r = self.run_copy()
        self.assertEqual((r["status"], [c["private"] for c in r["copies"]]), ("done", [True] * 3))
        self.assertNotIn("error", r["copies"][0])

    def test_never_private_is_reported_and_rechecked(self):
        with mock.patch.object(sheetcopy, "_sheet_access", lambda *a: {"private": False, "others": 1}):
            r = self.run_copy(["马"])
        self.assertEqual((r["status"], r["copies"][0]["private"]), ("failed", False))
        self.assertEqual(self.run_copy(["马"])["status"], "done")
        self.assertEqual(len(self.copies()), 1)

    def test_no_token_says_not_read_back(self):
        self.token = None
        c = self.run_copy(["马"])["copies"][0]
        self.assertEqual((c["status"], c["private"]), ("done", None))
        self.assertIn("没能读回", c["note"])

    def test_dry_run_and_bad_input(self):
        r = self.run_copy(dry_run=True)
        self.assertEqual((r["status"], r["tabs"], self.copies()), ("dry_run", ["汇总", "明细"], {}))
        for kw in ({"names": []}, {"names": [" "]}, {"names": ["长" * 90]}, {"names": ["马"], "message": "x"}):
            with self.assertRaises(SheetError):
                self.run_copy(**kw)
        with self.assertRaises(SheetError):
            sheetcopy.copy_sheets(ME, "https://x.feishu.cn/docx/abc", ["马"], OM, "r", "f")

    def test_scopes_and_tier(self):
        for s in ("docs:document:copy", "drive:drive.metadata:readonly"):
            self.assertIn(s, config.FULL_SCOPES.split())
        self.assertEqual(policy.TOOL_TIER["sheet-copy"], "business")


if __name__ == "__main__":
    unittest.main()
