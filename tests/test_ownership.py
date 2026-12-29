"""派单前核实这单归他（ownership.gate）：防的是把 A 的单的进展「顺手」发给没参与的 B。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import time
import types
import unittest
from unittest import mock

from odo import ownership, runs, store  # noqa: E402

ORDER = "BX-1024"


def put(mid, cid, text, t, sid):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": "user"},
                          "body": {"content": json.dumps({"text": text})}})


def sent(cid, text, t):
    store.log_send(receive_id=cid, receive_id_type="chat_id", msg_type="text", content=json.dumps({"text": text}),
                   message_id=f"om_s{t}", chat_id=cid, sent_at=t, flow="t")


def args(to, text, intent=None):
    return types.SimpleNamespace(cmd="send-note", to=to, text=text, intent=intent, flow="oms.ship", to_type="chat_id")


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "chats", "todos", "todo_logs", "users"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("DELETE FROM agent_events")
        self.now = int(time.time())
        self.yc, self.he, self.grp = "oc_yc", "oc_he", "oc_grp"
        store.register_chat(self.yc, "event", "p2p", "ou_yc")
        store.register_chat(self.he, "event", "p2p", "ou_he")
        store.register_chat(self.grp, "event", "group")
        store.upsert_user("ou_yc", "阿澄")
        store.upsert_user("ou_he", "小禾（Hazel）")
        store.upsert_user("ou_zhou", "老周（Zed）")
        store.register_chat("oc_zhou", "event", "p2p", "ou_zhou")
        self.run = "r_own_1"
        runs.db().execute("INSERT INTO agent_runs(id, chat_id, message_id, started_at, status) VALUES(?,?,?,?, 'running')",
                          (self.run, "oc_yash", "om_y1", self.now - 60))
        for p in (mock.patch.dict(os.environ, {"ODO_RUN": self.run, "ODO_OWNER": "codex",
                                               "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),):
            p.start()
            self.addCleanup(p.stop)

    def gate(self, to, text, intent=None):
        try:
            ownership.gate(args(to, text, intent), text)
        except SystemExit as e:
            return e.code
        return 0

    def test_unrelated_person_blocked_once_then_allowed(self):
        text = f"{ORDER} 的两件配件已经请木子分到二号仓啦，调货这边我盯着～"
        self.assertEqual(self.gate(self.yc, text), 6)
        err = store.db().execute("SELECT error FROM sends WHERE error LIKE 'ownership:%'").fetchone()
        self.assertEqual(err["error"], f"ownership: unlinked {ORDER}")
        self.assertEqual(self.gate(self.yc, text), 0, "核实过、再发一次放行")

    def test_said_not_mine_blocks_until_they_bring_it_up(self):
        sent(self.yc, f"{ORDER} 的两件配件已经请木子分到二号仓啦", self.now - 600)
        put("om_no", self.yc, "不不不 这不是我的单", self.now - 540, "ou_yc")
        text = f"{ORDER} 的配件调到啦，麻烦在原单补上 A100-PJ12、B200-PJ31 各 1 件"
        self.assertEqual(self.gate(self.yc, text), 6)
        self.assertEqual(self.gate(self.yc, text), 6, "她说过不归她：再发也拦")
        self.assertEqual(self.gate(self.yc, f"{ORDER} 那条是我发错了", intent="correction"), 0, "认错不拦")
        put("om_yes", self.yc, f"{ORDER} 现在转给我跟了，你发我吧", self.now - 30, "ou_yc")
        self.assertEqual(self.gate(self.yc, text), 0, "她自己又提了这单就放行")

    def test_person_who_mentioned_the_order_passes(self):
        put("om_c", self.he, f"{ORDER} 帮我加两件配件", self.now - 300, "ou_he")
        self.assertEqual(self.gate(self.he, f"{ORDER} 两件配件调到啦"), 0)

    def test_order_in_their_todo_passes(self):
        store.db().execute("INSERT INTO todos(title, for_open_id, chat_id, status, created_at) VALUES(?,?,?,?,?)",
                           (f"西班牙包裹 {ORDER}", "ou_he", self.he, "open", self.now - 900))
        self.assertEqual(self.gate(self.he, f"{ORDER} 两件配件调到啦"), 0)

    def test_named_in_a_todo_with_the_order_passes(self):
        tid = store.db().execute("INSERT INTO todos(title, for_open_id, chat_id, status, created_at) VALUES(?,?,?,?,?)",
                                 ("样品寄送", "ou_he", self.he, "open", self.now - 900)).lastrowid
        store.db().execute("INSERT INTO todo_logs(todo_id, at, kind, text) VALUES(?,?,?,?)",
                           (tid, self.now - 800, "note", "申请单 CG-2031 等老周审批"))
        self.assertEqual(self.gate("oc_zhou", "小禾的申请 CG-2031 到你这儿啦，有空帮忙看下"), 0)

    def test_run_acting_as_them_passes(self):
        runs.db().execute("INSERT INTO agent_events(run_id, at, type, tool, args) VALUES(?,?,?,?,?)",
                          (self.run, self.now - 30, "tool.call", "orders", f"orders --user ou_he --code {ORDER}"))
        self.assertEqual(self.gate(self.he, f"{ORDER} 两件配件调到啦"), 0)

    def test_run_for_them_passes(self):
        runs.db().execute("UPDATE agent_runs SET chat_id=? WHERE id=?", (self.yc, self.run))
        self.assertEqual(self.gate(self.yc, f"{ORDER} 你问的这单配件调到啦"), 0)

    def test_skips_owner_group_and_tracking_numbers(self):
        self.assertEqual(self.gate("oc_owner", f"{ORDER} 审批过啦"), 0)
        self.assertEqual(self.gate(self.grp, f"{ORDER} 审批过啦"), 0)
        self.assertEqual(self.gate(self.yc, "快递 773100713205615 签收啦，A100-PJ12 也到了"), 0)

    def test_approval_chase_relaxed_but_denial_still_blocks(self):
        self.assertEqual(self.gate("oc_zhou", "小唐的申请 CG-2032 还在等你审批，有空帮忙看下"), 0)
        a = args("oc_zhou", "CG-2032 到你这儿了吗")
        a.flow = "oms.approval_chase"
        try:
            ownership.gate(a, a.text)
        except SystemExit:
            self.fail("approval 的 flow 不该拦")
        sent(self.yc, f"{ORDER} 的配件调到啦", self.now - 600)
        put("om_no", self.yc, "这不是我的单", self.now - 540, "ou_yc")
        self.assertEqual(self.gate(self.yc, f"{ORDER} 还在等你审批"), 6, "说过不是他的，催审批也拦")

    def test_warehouse_relaxed_but_denial_still_blocks(self):
        from odo import people
        store.db().executescript(people.SCHEMA)
        store.db().execute("DELETE FROM people")
        self.addCleanup(store.db().execute, "DELETE FROM people")
        store.db().execute("INSERT INTO people(open_id, name, directory) VALUES(?,?,?)",
                           ("ou_yc", "阿澄", json.dumps({"departments": ["仓储部"], "job_title": "仓库副主管"})))
        self.assertEqual(self.gate(self.yc, f"销售单号出来啦，{ORDER}，麻烦六件装一箱"), 0)
        sent(self.yc, f"{ORDER} 麻烦装一箱", self.now - 600)
        put("om_no", self.yc, "这不是我的单", self.now - 540, "ou_yc")
        self.assertEqual(self.gate(self.yc, f"{ORDER} 外箱量好了吗"), 6, "仓库说过不是他的也拦")

    def test_logistics_relaxed(self):
        from odo import people
        store.db().executescript(people.SCHEMA)
        store.db().execute("DELETE FROM people")
        self.addCleanup(store.db().execute, "DELETE FROM people")
        store.db().execute("INSERT INTO people(open_id, name, directory) VALUES(?,?,?)",
                           ("ou_yc", "阿澄", json.dumps({"departments": ["物流组"], "job_title": "物流专员"})))
        self.assertEqual(self.gate(self.yc, f"{ORDER} 这票寄西班牙，UPS 渠道能走吗"), 0)
        store.db().execute("UPDATE people SET directory=? WHERE open_id='ou_yc'",
                           (json.dumps({"departments": ["商务跟单组"], "job_title": "商务跟单"}),))
        self.assertEqual(self.gate(self.yc, f"{ORDER} 这票寄西班牙，UPS 渠道能走吗"), 6, "商务跟单不算物流")
        store.db().execute("UPDATE people SET directory=? WHERE open_id='ou_yc'",
                           (json.dumps({"departments": ["电商组"], "job_title": "海外客服"}),))
        self.assertEqual(self.gate(self.yc, "CG-2040 两个方案都去二号仓"), 6, "客服不放宽")
        for dept, title in (("计划部", "商品计划"), ("售后组", "售后退供员"), ("品质部", "质检员")):
            store.db().execute("UPDATE people SET directory=? WHERE open_id='ou_yc'",
                               (json.dumps({"departments": [dept], "job_title": title}),))
            self.assertEqual(self.gate(self.yc, f"CG-205{len(dept)} 麻烦看下这单"), 0, f"{dept}放宽")

    def test_only_codex(self):
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_x"}):
            self.assertEqual(self.gate(self.yc, f"{ORDER} 配件调到啦"), 0)


if __name__ == "__main__":
    unittest.main()


class RefusedTest(OwnershipTest):
    """他说过做不了、又请他做同一件事：先拦一次（免得他答了「改不了」之后又被请去协调同一件事）"""
    ORDER = "EX-7731"

    def setUp(self):
        super().setUp()
        self.vt = "oc_vt"
        store.register_chat(self.vt, "event", "p2p", "ou_vt")
        store.upsert_user("ou_vt", "小唐（Tango）")
        sent(self.vt, f"{self.ORDER}_1 得在 12 月送到，麻烦优先帮忙把报关材质按实改到 20 字以内哈", self.now - 3600)
        put("om_vt_no", self.vt, "材质我们修改不了", self.now - 3500, "ou_vt")
        real = ownership._is_service_role   # 他是物流，单号归属那道不核；别人照旧
        p = mock.patch.object(ownership, "_is_service_role", side_effect=lambda opens: "ou_vt" in opens or real(opens))
        p.start()
        self.addCleanup(p.stop)

    def test_same_thing_again_blocked_once(self):
        text = f"海外急件拆成了 {self.ORDER}_1_1_2，能帮忙协调原填写人按实改短吗？"
        self.assertEqual(self.gate(self.vt, text), 6)
        err = store.db().execute("SELECT error FROM sends WHERE error LIKE 'ownership:%'").fetchone()
        self.assertEqual(err["error"], "ownership: refused om_vt_no")
        self.assertEqual(self.gate(self.vt, text), 0, "看过了、问的确实是别的：再发放行")

    def test_no_order_but_same_thing_blocked(self):
        self.assertEqual(self.gate(self.vt, "小禾说换你帮忙协调，材质还是请原填写人改～"), 6)

    def test_other_matter_not_blocked(self):
        self.assertEqual(self.gate(self.vt, "曼谷这票 EX-7740 走空运，最晚哪天交寄来得及呀？"), 0)

    def test_not_an_ask_or_correction_not_blocked(self):
        self.assertEqual(self.gate(self.vt, "不好意思呀，刚才重复问你了。材质这事不用你再帮忙啦"), 0)
        self.assertEqual(self.gate(self.vt, "材质那条是我问错了，能当没看到吗？", intent="correction"), 0)

    def test_refusal_not_answering_odo_or_too_old_not_blocked(self):
        store.db().execute("DELETE FROM sends")
        self.assertEqual(self.gate(self.vt, "材质能帮忙改短吗？"), 0, "机器人之前没找过他，他那句不是在回机器人")
        sent(self.vt, "材质能帮忙改短吗？", self.now - 30 * 3600)
        put("om_vt_old", self.vt, "改不了", self.now - 30 * 3600 + 60, "ou_vt")
        store.db().execute("DELETE FROM messages WHERE message_id='om_vt_no'")
        self.assertEqual(self.gate(self.vt, "材质能帮忙改短吗？"), 0, "一天以前说的不管")
