"""以本人身份翻会话（userscan.py）：不发网络请求。

主人 11-24：让 Odo 主动翻同事的会话找潜在待办，结果只给她本人。翻错会话、记不下审计、把原文存进库里都不行。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest
from unittest import mock

from odo import store, userauth, userscan  # noqa: E402

ME = "ou_amy"


def hit(cid, iso, frm, p2p=True):
    return {"meta_data": {"chat_id": cid, "create_time": iso, "from_id": frm, "is_p2p_chat": p2p}}


def item(mid, t, sid, text, mentions=()):
    return {"message_id": mid, "create_time": str(t), "sender": {"id": sid}, "msg_type": "text",
            "body": {"content": json.dumps({"text": text})}, "mentions": [{"id": m} for m in mentions]}


class ScanTest(unittest.TestCase):
    def test_scan_groups_by_chat_and_logs(self):
        hits = [hit("oc_a", "2026-11-24T10:00:00Z", "ou_may"), hit("oc_b", "2026-11-24T11:00:00Z", ME, False),
                hit("oc_a", "2026-11-24T09:00:00Z", ME)]
        pages = {"oc_a": [item("om_2", 1795600000000, "ou_may", "我明天有空看一下吧"), item("om_1", 1795590000000, ME, "May 帮我看下样品")],
                 "oc_b": [item("om_3", 1795610000000, "ou_laozhou", "@小禾 这单你跟一下", [ME])]}

        def ureq(token, method, path, step, params=None, **kw):
            return {"items": pages[params["container_id"]], "has_more": False}

        with mock.patch.object(userscan, "_token", return_value="t"), \
             mock.patch.object(userauth, "_search", return_value=hits), \
             mock.patch.object(userauth, "_ureq", side_effect=ureq), \
             mock.patch.object(userauth, "_who", side_effect=lambda s: {"ou_may": "May", "ou_laozhou": "老周"}.get(s, s)), \
             mock.patch.object(userauth, "_chat_name", side_effect=lambda cid, p2p, me, senders: cid):
            r = userscan.scan(ME, "找待办", "crm.todo_scan", "Odo 是服务社媒运营的 AI 助手", hours=24, end=1795620000)
        self.assertEqual(r["status"], "done")
        self.assertEqual([c["chat_id"] for c in r["chats"]], ["oc_b", "oc_a"])  # 最近有动静的在前
        a = r["chats"][1]
        self.assertEqual([m["who"] for m in a["messages"]], ["本人", "May"])  # 时间正序
        self.assertFalse(a["last_from_me"])
        self.assertTrue(r["chats"][0]["messages"][0]["at_me"])
        row = store.db().execute("SELECT * FROM user_queries WHERE id=?", (r["id"],)).fetchone()
        self.assertEqual(row["status"], "done")
        self.assertTrue(json.loads(row["filters"])["scan"])
        self.assertNotIn("样品", row["result"] or "")  # 库里只存条数，不存原文

    def test_no_auth(self):
        with mock.patch.object(userscan, "_token", return_value=None):
            r = userscan.scan(ME, "找待办", "crm.todo_scan", "Odo")
        self.assertEqual(r["status"], "no_auth")


class GapsTest(unittest.TestCase):
    """周审计 #26：待办扫描进容器跑脚本补消息，就因为扫描不说哪里没读全"""

    def _run(self, **kw):
        def ureq(token, method, path, step, params=None, **k):
            if path.startswith("/im/v1/messages/"):
                mid = path.rsplit("/", 1)[1]
                return {"items": [dict(item(mid, 1795500000000, "ou_may", "上一条原话"), chat_id="oc_a")]}
            cid = params["container_id"]
            rows = [item(f"om_{cid}_{i}", 1795600000000 - i * 1000, "ou_may", f"第{i}条") for i in range(3)]
            rows[0]["parent_id"] = "om_old"
            rows[0]["chat_type"] = "group"
            return {"items": rows, "has_more": True, "page_token": "p2"}
        with mock.patch.object(userscan, "_token", return_value="t"), \
             mock.patch.object(userauth, "_ureq", side_effect=ureq), \
             mock.patch.object(userauth, "_who", side_effect=lambda s: s), \
             mock.patch.object(userauth, "_chat_name", side_effect=lambda cid, p2p, me, senders: cid), \
             mock.patch.object(userauth, "_search", return_value=kw.pop("hits", [])) as search:
            return userscan.scan(ME, "补查", "f", "Odo", end=1795620000, **kw), search

    def test_explicit_chats_search_only_those_chats_and_flag_truncation(self):
        r, search = self._run(chat_ids=["oc_a"], per_chat=2)
        self.assertEqual(search.call_args[0][2]["chat_ids"], ["oc_a"])   # #67：补查也要拿搜索命中来对
        c = r["chats"][0]
        self.assertEqual(c["chat_id"], "oc_a")
        self.assertEqual(c["type"], "群聊")
        self.assertEqual(len(c["messages"]), 2)
        self.assertIn("没读全", c)
        self.assertEqual(r["replied"]["om_old"]["text"], "上一条原话")

    def test_too_many_chats_listed(self):
        hits = [hit(f"oc_{i}", f"2026-11-24T1{i}:00:00Z", "ou_may", False) for i in range(3)]
        r, _ = self._run(hits=hits, max_chats=1, per_chat=50)
        self.assertEqual(len(r["chats"]), 1)
        skipped = r["漏了"][0]["没读的会话"]
        self.assertEqual(len(skipped), 2)

    def test_fetch_messages(self):
        def ureq(token, method, path, step, params=None, **k):
            if path.endswith("om_gone"):
                raise userscan.FeishuError("读消息", 230002, "not found")
            return {"items": [dict(item("om_ok", 1795500000000, ME, "原文"), chat_id="oc_a")]}
        with mock.patch.object(userscan, "_token", return_value="t"), \
             mock.patch.object(userauth, "_ureq", side_effect=ureq), \
             mock.patch.object(userauth, "_who", side_effect=lambda s: s):
            r = userscan.fetch_messages(ME, ["om_ok", "om_gone", "om_ok"], "补查", "f", "Odo")
        self.assertEqual([m["message_id"] for m in r["messages"]], ["om_ok"])
        self.assertEqual(r["messages"][0]["who"], "本人")
        self.assertEqual(r["没取到"][0]["message_id"], "om_gone")
        row = store.db().execute("SELECT result FROM user_queries WHERE id=?", (r["id"],)).fetchone()
        self.assertNotIn("原文", row[0])


def mhit(mid, cid, t, frm="ou_may"):
    iso = userscan.datetime.fromtimestamp(t / 1000, userscan.userauth.CN).isoformat()
    return {"meta_data": {"message_id": mid, "chat_id": cid, "create_time": iso, "from_id": frm, "is_p2p_chat": False}}


class ReconcileTest(unittest.TestCase):
    """群聊搜索命中比返回的原文多，却显示 done、断点照推。用构造消息核对：
    重复命中、会话列表漏原文（话题内的回复）、撤回、补读失败、重跑"""
    T = 1795618200000   # 时间段里
    END = 1795620000

    def setUp(self):
        store.db().execute("DELETE FROM meta")
        store.db().commit()
        self.listed = {"oc_g": [item("om_1", self.T, "ou_may", "群里主消息"), item("om_2", self.T + 1000, ME, "我来看")]}
        self.single = {}   # 按 ID 单条读：消息 / 异常

    def ureq(self, token, method, path, step, params=None, **k):
        if path.startswith("/im/v1/messages/"):
            v = self.single[path.rsplit("/", 1)[1]]
            if isinstance(v, Exception):
                raise v
            return {"items": [v]}
        return {"items": list(reversed(self.listed.get(params["container_id"], []))), "has_more": False}

    def scan(self, hits, **kw):
        with mock.patch.object(userscan, "_token", return_value="t"), \
             mock.patch.object(userauth, "_ureq", side_effect=self.ureq), \
             mock.patch.object(userauth, "_who", side_effect=lambda s: s), \
             mock.patch.object(userauth, "_chat_name", side_effect=lambda cid, p2p, me, senders: cid), \
             mock.patch.object(userauth, "_search", return_value=hits):
            return userscan.scan(ME, "整理待办", "oms.todo_scan", "Odo", start=self.END - 3600, end=self.END, **kw)

    def thread_reply(self, mid="om_3", t=None):
        return dict(item(mid, t or self.T + 2000, "ou_may", "话题里：明天前给报价"), chat_id="oc_g", thread_id="omt_1")

    def hits(self):
        return [mhit("om_1", "oc_g", self.T), mhit("om_1", "oc_g", self.T),   # 翻页重复命中
                mhit("om_2", "oc_g", self.T + 1000, ME), mhit("om_3", "oc_g", self.T + 2000),
                mhit("om_4", "oc_g", self.T + 3000), mhit("om_5", "oc_g", self.T + 4000), mhit("om_6", "oc_g", self.T + 5000)]

    def test_fill_recall_unavailable_and_transient(self):
        self.single = {"om_3": self.thread_reply(),
                       "om_4": dict(item("om_4", self.T + 3000, "ou_may", ""), chat_id="oc_g", deleted=True),
                       "om_5": userscan.FeishuError("读消息", 230110, "deleted"),
                       "om_6": userscan.FeishuError("读消息", 500, "<html>")}
        r = self.scan(self.hits())
        self.assertEqual(r["status"], "partial")
        c = r["chats"][0]
        self.assertEqual(c["messages_in_range"], 6)   # 去重后
        self.assertEqual([m["message_id"] for m in c["messages"]], ["om_1", "om_2", "om_3"])   # 补回来的按时间插进去
        self.assertTrue(c["messages"][2]["话题内"])
        self.assertEqual(r["核对"], {"搜到": 6, "重复命中": 1, "补读回来": 1, "已撤回": 1, "看不到": 1, "没核实": 1})
        self.assertEqual(r["未核实"][0]["chat_id"], "oc_g")
        self.assertEqual(r["未核实"][0]["条数"], 1)
        self.assertTrue(r["可推进到"].endswith("+08:00"))
        self.assertEqual(userscan.hold_until(ME), (self.T + 5000) // 1000)
        row = store.db().execute("SELECT * FROM user_queries WHERE id=?", (r["id"],)).fetchone()
        audit = json.loads(row["result"])
        self.assertEqual((audit["filled"], audit["unverified"], audit["partial"]), (1, 1, True))
        blob = " ".join(str(row[k]) for k in row.keys()) + json.dumps(store.get_meta(userscan._hold_key(ME)))
        self.assertNotRegex(blob, r"om_\d")         # 审计和卡点里没有消息 ID
        self.assertNotIn("报价", blob)               # 也没有正文

        # 重跑：这回读到了 → done，卡点解开
        self.single["om_6"] = dict(item("om_6", self.T + 5000, "ou_may", "再催一下"), chat_id="oc_g")
        r = self.scan(self.hits())
        self.assertEqual(r["status"], "done")
        self.assertNotIn("可推进到", r)
        self.assertIsNone(userscan.hold_until(ME))
        self.assertEqual([m["message_id"] for m in r["chats"][0]["messages"]][-1], "om_6")

    def test_chat_rescan_clears_only_that_chat(self):
        self.single = {"om_3": userscan.FeishuError("读消息", 99991400, "rate limit")}
        hits = [mhit("om_1", "oc_g", self.T), mhit("om_3", "oc_g", self.T + 2000)]
        self.assertEqual(self.scan(hits)["status"], "partial")
        store.set_meta(userscan._hold_key(ME), {**userscan.holds(ME), "oc_other": self.END - 60})
        self.single["om_3"] = self.thread_reply()
        r = self.scan(hits, chat_ids=["oc_g"])
        self.assertEqual(r["status"], "done")
        self.assertEqual(userscan.holds(ME), {"oc_other": self.END - 60})   # 别的会话的卡点还在
        self.assertIn("可推进到", r)

    def test_no_gap_stays_done(self):
        r = self.scan([mhit("om_1", "oc_g", self.T), mhit("om_2", "oc_g", self.T + 1000, ME)])
        self.assertEqual(r["status"], "done")
        self.assertNotIn("核对", r)
        self.assertIsNone(userscan.hold_until(ME))

    def test_unread_chats_hold_the_window(self):
        hits = [mhit("om_1", "oc_g", self.T), mhit("om_9", "oc_x", self.T - 60000)]
        r = self.scan(hits, max_chats=1)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(userscan.holds(ME), {"oc_x": (self.T - 60000) // 1000})


    def test_old_hold_in_same_chat_does_not_mask_new_one(self):
        old = self.END - 120 * 86400   # 别的任务扫 4 个月前留下的
        store.set_meta(userscan._hold_key(ME), {"oc_g": old})
        self.single = {"om_3": userscan.FeishuError("读消息", 99991400, "rate limit")}
        hits = [mhit("om_1", "oc_g", self.T), mhit("om_3", "oc_g", self.T + 2000)]
        r = self.scan(hits)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(userscan.hold_until(ME), old)
        new = (self.T + 2000) // 1000
        self.assertEqual(userscan.hold_until(ME, since=self.END - 3600), new)   # 这段里的新卡点还在
        from datetime import datetime
        self.assertEqual(r["可推进到"], datetime.fromtimestamp(new - 1, userauth.CN).isoformat(timespec="seconds"))   # 不是 4 个月前
        self.single["om_3"] = self.thread_reply()
        self.assertEqual(self.scan(hits)["status"], "done")
        self.assertEqual(userscan.holds(ME), {"oc_g": old})   # 只解开这段里的，旧的照留
        self.assertIsNone(userscan.hold_until(ME, since=self.END - 3600))


class RecoverTest(unittest.TestCase):
    def test_interrupted_scan_is_not_rerun_as_search(self):
        cur = store.db().execute("""INSERT INTO user_queries(open_id, query, filters, reason, flow, identity, status, created_at)
                                    VALUES(?, '', ?, 'r', 'f', 'i', 'running', 1)""", (ME, json.dumps({"scan": True})))
        store.db().commit()
        with mock.patch.object(userauth, "_search") as search, mock.patch.object(userauth, "_send_result_card") as card:
            userauth.recover()
        search.assert_not_called()
        card.assert_not_called()
        self.assertEqual(store.db().execute("SELECT status FROM user_queries WHERE id=?", (cur.lastrowid,)).fetchone()[0], "failed")


class ScopeDescTest(unittest.TestCase):
    def test_timestamps_shown_as_beijing_time(self):
        # 翻会话存秒级时间戳；授权卡片上原样印成「1795434233」，人看不懂
        d = userauth._scope_desc("", {"start": 1795434233, "end": "1795520633"})
        self.assertNotIn("1795434233", d)
        self.assertIn("时间 11-23 19:43 ～ 11-24 19:43", d)

    def test_date_strings_kept(self):
        self.assertIn("时间 2026-11-01 ～ 现在", userauth._scope_desc("报销", {"start": "2026-11-01"}))



class SearchDefaultTest(unittest.TestCase):
    def test_search_does_not_auto_send_raw_results(self):
        # 「查到 10 条相关消息」+ 原文整包发出去像机器，默认等流程写结论
        with mock.patch.object(userauth, "valid_token", return_value="t"), \
                mock.patch.object(userauth, "relay_enabled", return_value=False), \
                mock.patch.object(userauth, "_search", return_value=[]), \
                mock.patch.object(userauth, "_send_result_card") as card:
            r = userauth.user_search(ME, "报销", "r", "f", "i")
        card.assert_not_called()
        self.assertEqual(r["status"], "done")
        self.assertFalse(r["filters"]["auto_send"])


if __name__ == "__main__":
    unittest.main()
