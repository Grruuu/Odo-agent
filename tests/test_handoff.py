"""Claude 会话不直接对同事说话，交给 Codex 发（send.py guard_claude + todos.handoff）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import os
import unittest
from unittest import mock

from odo import codexreply, owner, send, store, todos  # noqa: E402

_ids = itertools.count(1)


class FakeClient:
    def __init__(self):
        self.sent = []

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append(to)
        return {"message_id": f"om_h{next(_ids)}", "chat_id": to}


class ClaudeGuardTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeClient()
        for p in (mock.patch.object(send, "client", return_value=self.fake),
                  mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                  mock.patch.dict(os.environ, {"FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                  *(mock.patch.object(send, f, False) for f in ("_guard_repeats", "_pace"))):  # 命令行会打开这几个全局开关，跑完要还原，不然后面的测试文件会被拦
            p.start()
            self.addCleanup(p.stop)
        send.guard_claude(True)
        self.addCleanup(send.guard_claude, False)

    def _as(self, who):
        p = mock.patch.dict(os.environ, {"ODO_OWNER": who} if who else {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        if not who:
            for k in ("ODO_OWNER", "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
                os.environ.pop(k, None)

    def test_is_claude(self):
        self.assertTrue(owner.is_claude("local_7ba726f3-62af-4467-8472-5f1446920647"))
        self.assertTrue(owner.is_claude("8ac6998f-c3e4-4f6d-b8ff-0d7ec234f5fe"))
        self.assertFalse(owner.is_claude("codex"))
        self.assertFalse(owner.is_claude(""))

    def test_claude_to_colleague_blocked_and_logged(self):
        self._as("local_7ba726f3-62af-4467-8472-5f1446920647")
        with self.assertRaises(send.ClaudeSend) as e:
            send.send_note("oc_lila", "小禾，你的 OMS 账号已经开通好了", "oms.me_onboard.reply")
        self.assertIn("odo handoff", str(e.exception))
        self.assertEqual(self.fake.sent, [])
        err = store.db().execute("SELECT error FROM sends WHERE receive_id='oc_lila' ORDER BY id DESC").fetchone()["error"]
        self.assertTrue(err.startswith("claude:"))

    def test_claude_to_owner_codex_and_backend_go_through(self):
        self._as("local_abc")
        send.send_note("oc_owner", "主人，测试", "odo.test")
        self._as("codex")
        send.send_note("oc_lila", "小禾，账号开通好啦", "oms.reply")
        self._as(None)
        send.send_note("oc_lila2", "CRM 后台通知", "crm.notice")
        self.assertEqual(self.fake.sent, ["oc_owner", "oc_lila", "oc_lila2"])

    def test_other_codex_chat_blocked_but_reply_daemon_not(self):
        """Codex 应用里别的对话直接给同事发，语气和代回两样——别的 Codex 对话也交给代回发"""
        self._as(None)
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "01a1e841-31e1-7493-a38e-ef37c69c57e7"}):
            self.assertEqual(owner.current(), "codex-app:01a1e841-31e1-7493-a38e-ef37c69c57e7")
            self.assertTrue(owner.is_side())
            self.assertFalse(owner.is_claude())
            with self.assertRaises(send.ClaudeSend):
                send.send_note("oc_ning", "阿宁，麻烦在登记表新增一列", "crm.x")
            send.send_note("oc_owner", "主人，测试", "odo.test")  # 给主人本人照发
            with mock.patch.dict(os.environ, {"ODO_OWNER": "codex"}):  # 代回进程、Codex 任务带 ODO_OWNER=codex
                self.assertFalse(owner.is_side())
                send.send_note("oc_ning", "加好了跟我说一声就行", "oms.reply")
        self.assertEqual(self.fake.sent, ["oc_owner", "oc_ning"])

    def _taken(self, **meta):
        store.register_chat("oc_zhou", "test", chat_mode="p2p", peer_open_id="ou_zhou")
        store.set_meta("takeover:oc_zhou", {"owner": "claude", "until": store.now() + 3600, **meta})
        self.addCleanup(store.set_meta, "takeover:oc_zhou", {})

    def test_long_term_takeover_chat_still_open_to_claude(self):
        """长期接管给 Claude 的私聊（odo takeover list），接管它的 Claude 会话照常能回；没有别的直接发的例外"""
        self._taken()
        self._as("local_abc")
        send.send_note("oc_zhou", "老周，图发你了", "odo.reply")
        send.send_note("ou_zhou", "老周，还有一张", "odo.reply", to_type="open_id")   # 按 open_id 发也认得是他的私聊
        self.assertEqual(self.fake.sent, ["oc_zhou", "ou_zhou"])
        with self.assertRaises(send.ClaudeSend):   # 没接管的同事照样拦
            send.send_note("oc_lila", "小禾，账号开通好了", "oms.reply")
        self.assertEqual(self.fake.sent, ["oc_zhou", "ou_zhou"])

    def test_takeover_exception_only_claude_only_while_it_lasts(self):
        self._taken()
        self._as(None)
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "01a1e841-31e1-7493-a38e-ef37c69c57e7"}):
            with self.assertRaises(send.ClaudeSend):   # 接管给的是 Claude，Codex 应用里别的对话不算
                send.send_note("oc_zhou", "老周，查到了", "odo.reply")
        self._as("local_abc")
        self._taken(until=store.now() - 1)   # 接管到期：还给 Codex，Claude 不能再直接发
        with self.assertRaises(send.ClaudeSend):
            send.send_note("oc_zhou", "老周，图发你了", "odo.reply")
        for old in ("claude-auto", "dev"):   # 已删掉的两种临时接管：库里的旧记录不放行
            self._taken(owner=old)
            with self.assertRaises(send.ClaudeSend):
                send.send_note("oc_zhou", "老周，图发你了", "odo.reply")
        self._taken(owner="someone-else")   # 接管给别的会话的也不放行
        with self.assertRaises(send.ClaudeSend):
            send.send_note("oc_zhou", "老周，图发你了", "odo.reply")
        self.assertEqual(self.fake.sent, [])

    def _cli(self, *argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from odo.__main__ import main
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_cli_no_way_around_for_claude(self):
        """命令行上没有绕过去的办法了：--as-claude 没了，在本仓库文件夹里开的会话也一样拦（退出码 3，提示改用转交）"""
        send.guard_claude(False)   # 由命令行自己打开，不靠 setUp
        self._as("local_abc")
        note = ("send-note", "--to", "oc_lila", "--text", "小禾，账号开通好了", "--flow", "oms.reply", "--style-ok")
        with mock.patch("os.getcwd", return_value=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), \
                mock.patch.dict(os.environ, {"ODO_DEV_SESSION": "1"}):
            code, _, err = self._cli(*note)
        self.assertEqual(code, 3)
        self.assertIn("odo handoff", err)
        self.assertNotIn("as-claude", err)
        self.assertNotIn("handback", err)
        code, _, err = self._cli(*note, "--as-claude")
        self.assertEqual(code, 2)   # 参数已经不存在
        self.assertEqual(self._cli("handback", "--to", "oc_lila")[0], 2)   # 交还命令也没了
        self.assertEqual(self.fake.sent, [])
        self.assertIsNone(store.get_meta("takeover:oc_lila") or None)   # 没发出去，也不再自动占住私聊

    def test_cli_owner_and_takeover_go_through(self):
        send.guard_claude(False)
        self._taken()
        self._as("local_abc")
        code, out, err = self._cli("send-note", "--to", "oc_owner", "--text", "主人，测试", "--flow", "odo.test", "--style-ok")
        self.assertEqual((code, err), (0, ""))
        code, out, err = self._cli("send-note", "--to", "oc_zhou", "--text", "老周，图发你了", "--flow", "odo.reply", "--style-ok")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("note", out)   # 不再提醒「办完交还」
        self.assertEqual(self.fake.sent, ["oc_owner", "oc_zhou"])
        self.assertEqual(store.get_meta("takeover:oc_zhou")["owner"], "claude")   # 长期接管的记录没被动

    def test_side_send_no_longer_takes_the_chat(self):
        """以前 Claude 会话发出一条就自动占住那个私聊、Codex 不回（claude-auto）；现在发给主人、发给长期接管的都不留这种记录"""
        from odo import pending
        store.register_chat("oc_owner", "test", chat_mode="p2p", peer_open_id="ou_owner")
        self._as("local_abc")
        send.send_note("oc_owner", "主人，测试", "odo.test")
        self.assertIsNone(pending.takeover_owner("oc_owner"))
        self.assertFalse(hasattr(store, "side_pause"))
        self.assertFalse(hasattr(owner, "is_odo_dev"))


class HandoffTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM todos")
        store.db().execute("DELETE FROM todo_logs")

    def test_handoff_is_due_now_and_picked_off_hours(self):
        t0 = store.now() - 60
        tid, merged, due_at = todos.handoff("小禾（Hazel）", "OMS 账号开通好了、新渠道能选了", "账号放进华东区域；新渠道空运/海运能选",
                                            to="oc_lila", message_id="om_q", system="oms", now=t0)
        self.assertFalse(merged)
        self.assertEqual(due_at, t0)  # 默认马上发，不攒（主人 12-01）
        normal = todos.add("别的事", "阿澄", "仓库", store.now() - 60, "发了", goal="g", deliver_to="阿澄")
        only = [t["id"] for t in todos.due(handoff_only=True)]
        self.assertEqual(only, [tid])
        self.assertEqual([t["id"] for t in todos.due(no_handoff=True)], [normal])  # 普通在办那条道不拿转交
        self.assertEqual({t["id"] for t in todos.due()}, {tid, normal})
        t = todos.due(handoff_only=True)[0]
        self.assertEqual(t["chat_id"], "oc_lila")
        p = codexreply.build_todo_prompt(t)
        self.assertIn("【转交】", p)
        self.assertIn("新渠道空运/海运能选", p)
        self.assertIn(f"todo done {tid}", p)
        self.assertIn("digest --person", p)

    def test_handoff_needs_text(self):
        with self.assertRaises(todos.TodoError):
            todos.handoff("小禾（Hazel）", "开通好了", "  ")

    def _sent(self, to="oc_lila", name="小禾（Hazel）", at=None):
        """给他发过一件转交，at 那一刻办完"""
        tid = todos.handoff(name, "前一件", "x", to=to, now=at)[0]
        todos.close(tid, "已告诉他")
        store.db().execute("UPDATE todos SET closed_at=? WHERE id=?", (at, tid))
        store.db().commit()
        return tid

    def test_just_told_and_silent_waits_a_bit(self):
        """半小时内刚发过、他还没回，才攒（免得半小时里连着收到好几条）"""
        now = store.now()
        self._sent(at=now - 300)
        self.assertEqual(todos.handoff("Hazel", "又一件", "y", to="oc_lila", now=now)[2], now + 600)
        self.assertEqual(todos.due(handoff_only=True), [])

    def test_wait_capped_at_half_hour_after_last(self):
        now = store.now()
        self._sent(at=now - 1500)
        self.assertEqual(todos.handoff("Hazel", "又一件", "y", to="oc_lila", now=now)[2], now + 300)

    def test_told_long_ago_or_someone_else_goes_now(self):
        now = store.now()
        self._sent(at=now - 1900)
        self._sent(to="oc_muzi", name="木子（Moss）", at=now - 60)
        self.assertEqual(todos.handoff("Hazel", "又一件", "y", to="oc_lila", now=now)[2], now)

    def test_he_replied_goes_now(self):
        now = store.now()
        self._sent(at=now - 300)
        with mock.patch.object(todos, "_last_response", return_value=now - 100):
            self.assertEqual(todos.handoff("Hazel", "又一件", "y", to="oc_lila", now=now)[2], now)

    def test_urgent_ignores_just_told(self):
        now = store.now()
        self._sent(at=now - 300)
        self.assertEqual(todos.handoff("Hazel", "主人说不等", "y", to="oc_lila", now=now, urgent=True)[2], now)

    def test_urgent_pulls_waiting_one_forward(self):
        now = store.now()
        self._sent(at=now - 300)
        a, _, due = todos.handoff("Hazel", "二", "y", to="oc_lila", now=now)
        b, merged, due2 = todos.handoff("Hazel", "三", "z", to="oc_lila", now=now + 60, urgent=True)
        self.assertEqual((a, merged, due, due2), (b, True, now + 600, now + 60))

    def test_urgent_to_group_still_merges(self):
        """群里 --now 也先合并：10 分钟内刚转交过、群里没人接话就攒一下，并进还没发的"""
        now = store.now()
        store.db().execute("INSERT OR REPLACE INTO chats (chat_id, chat_mode, name) VALUES ('oc_proj', 'group', '项目群')")
        self._sent(to="oc_proj", name="项目群", at=now - 120)
        a, merged, due = todos.handoff("项目群", "表格", "y", to="oc_proj", now=now, urgent=True)
        self.assertEqual((merged, due), (False, now + 480))
        b, merged, _ = todos.handoff("项目群", "再问阿宁", "z", to="oc_proj", now=now + 60, urgent=True)
        self.assertEqual((a, merged), (b, True))
        todos.close(a, "已告诉")
        store.db().execute("UPDATE todos SET closed_at=? WHERE id=?", (now + 480, a))
        self.assertEqual(todos.handoff("项目群", "隔了一阵", "w", to="oc_proj", now=now + 1200, urgent=True)[2], now + 1200)

    def test_put_off_on_purpose_not_merged(self):
        """特意排到明早的那件，新的不陪它等"""
        now = store.now()
        a = todos.handoff("Hazel", "等发版", "x", to="oc_lila", now=now)[0]
        todos.note(a, "明早再说", next_at=now + 50000)
        b, merged, due = todos.handoff("Hazel", "这件现在能说", "y", to="oc_lila", now=now)
        self.assertFalse(merged)
        self.assertNotEqual(a, b)
        self.assertEqual(due, now)

    def test_same_person_merged_not_pushed_later(self):
        """同一个人没发出去的转交并成一件、一次说完（免得十分钟里被三个转交各说一条）；
        并进来的不把时间往后推"""
        t0 = store.now() - 3600
        a, m1, d1 = todos.handoff("木子（Moss）", "能替你作废了", "用法……", to="oc_muzi", now=t0)
        b, m2, d2 = todos.handoff("Moss", "待发修好了", "刷新就能看到", to="oc_muzi", now=t0 + 300)
        c, m3, d3 = todos.handoff("木子（Moss）", "还能代删旧单", "列出单号", to="oc_muzi", now=t0 + 1500)
        self.assertEqual((a, b, c), (a, a, a))
        self.assertEqual((m1, m2, m3), (False, True, True))
        self.assertEqual((d1, d2, d3), (t0, t0, t0))
        logs = " ".join(x["text"] for x in todos.logs(a))
        for k in ("用法", "刷新就能看到", "列出单号"):
            self.assertIn(k, logs)
        self.assertEqual(len(todos.due(handoff_only=True)), 1)

    def test_other_person_or_claimed_not_merged(self):
        t0 = store.now() - 3600
        a = todos.handoff("木子（Moss）", "一", "x", to="oc_muzi", now=t0)[0]
        b = todos.handoff("小禾（Hazel）", "二", "y", to="oc_lila", now=t0)[0]
        self.assertNotEqual(a, b)
        todos.due(claim=True, now=t0 + 700)  # Codex 正在发 a
        c, _, due = todos.handoff("木子（Moss）", "三", "z", to="oc_muzi", now=t0 + 710)
        self.assertNotIn(c, (a, b))
        self.assertEqual(due, t0 + 710 + 600)  # 正在给他发一件，别紧接着又来一条


class HandoffLaneTest(unittest.TestCase):
    """转交单独一条通道：普通在办没跑完也照发（主人 12-01）"""
    def setUp(self):
        import threading
        self.cr = codexreply
        codexreply._last_handoff = codexreply._last_todo = 0.0
        codexreply._todo_thread = None
        codexreply._handoff_ids.clear()
        self.gate, self.calls, self.order = threading.Event(), [], []
        self.addCleanup(self.gate.set)
        for p in (mock.patch.object(codexreply, "busy_cooling", return_value=False),
                  mock.patch.object(codexreply, "commit_notes"),
                  mock.patch.object(codexreply, "in_work_hours", return_value=True),
                  mock.patch.object(codexreply, "odo", self._odo),
                  mock.patch.object(codexreply, "run_person", self._run)):
            p.start()
            self.addCleanup(p.stop)
        self.normal = [{"id": 1, "title": "核实签收", "for_name": "阿澄", "chat_id": "oc_c", "next_at": 1}]
        self.hand = [{"id": 2, "title": "转交：能办了", "for_name": "小唐", "chat_id": "oc_s", "next_at": 1}]

    def _odo(self, *a, **k):
        import json
        self.calls.append(a)
        items = self.hand if "--handoff-only" in a else [] if "--anytime-only" in a else self.normal
        return mock.Mock(returncode=0, stdout=json.dumps(items), stderr="")

    def _run(self, group, dry):
        if group[0]["id"] == 1:
            self.gate.wait(5)
        self.order.append(group[0]["id"])

    def test_handoff_not_blocked_by_running_todo(self):
        slow = codexreply.todo_tick()
        for th in codexreply.handoff_tick():
            th.join(3)
        self.assertEqual(self.order, [2])
        self.gate.set()
        slow.join(3)
        self.assertEqual(self.order, [2, 1])
        due = [c for c in self.calls if c[:2] == ("todo", "due")]
        self.assertIn("--no-handoff", due[0])
        self.assertIn("--handoff-only", due[1])

    def test_same_person_waits_for_the_other_run(self):
        self.hand[0]["chat_id"] = "oc_c"
        slow = codexreply.todo_tick()
        import time
        time.sleep(0.1)
        hs = codexreply.handoff_tick()
        hs[0].join(0.2)
        self.assertEqual(self.order, [])
        self.gate.set()
        slow.join(3)
        hs[0].join(3)
        self.assertEqual(self.order, [1, 2])

    def test_not_taken_twice_while_running(self):
        self.hand[0]["id"] = 1
        hs = codexreply.handoff_tick()
        codexreply._last_handoff = 0.0
        self.assertEqual(codexreply.handoff_tick(), [])
        self.gate.set()
        hs[0].join(3)
        self.assertEqual(self.order, [1])
        self.assertEqual(codexreply._handoff_ids, set())

    def test_off_hours_anytime_runs_as_night(self):
        with mock.patch.object(codexreply, "in_work_hours", return_value=False), \
                mock.patch.object(codexreply, "_due_todos", return_value=self.normal), \
                mock.patch.object(codexreply, "run_person") as rp:
            codexreply.todo_tick().join(3)
        self.assertEqual(rp.call_args.kwargs, {"night": True})

    def test_off_hours_only_handoff(self):
        with mock.patch.object(codexreply, "in_work_hours", return_value=False):
            self.assertIsNone(codexreply.todo_tick())
            for th in codexreply.handoff_tick():
                th.join(3)
        self.assertEqual(self.order, [2])


class ResolvePersonTest(unittest.TestCase):
    """收件人按人名对上本应用里的人：别的飞书应用里的 open_id 换成本应用的"""
    def setUp(self):
        for t in ("todos", "todo_logs", "users", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        store.upsert_user("ou_odo_5a90", "木子（Moss）")
        store.db().execute("INSERT INTO chats(chat_id, chat_mode, peer_open_id) VALUES('oc_muzi', 'p2p', 'ou_odo_5a90')")
        store.db().commit()

    def test_other_app_open_id_mapped_by_name(self):
        tid = todos.handoff("木子（Moss）", "待发修好了", "刷新就能看到", to="ou_other_e674", system="oms")[0]
        t = todos.get(tid)
        self.assertEqual((t["for_open_id"], t["chat_id"]), ("ou_odo_5a90", "oc_muzi"))
        log = store.db().execute("SELECT text FROM todo_logs WHERE todo_id=?", (tid,)).fetchone()["text"]
        self.assertIn("按人名对上", log)

    def test_nickname_only_and_no_id(self):
        self.assertEqual(todos.resolve_person("Moss")[:2], ("ou_odo_5a90", "oc_muzi"))

    def test_known_ids_kept(self):
        self.assertEqual(todos.resolve_person("Moss", "ou_odo_5a90"), ("ou_odo_5a90", "oc_muzi", ""))
        self.assertEqual(todos.resolve_person("随便", "oc_muzi"), (None, "oc_muzi", ""))

    def test_unknown_or_ambiguous_kept_with_warning(self):
        oid, chat, how = todos.resolve_person("没这人", "ou_x")
        self.assertEqual((oid, chat), ("ou_x", None))
        self.assertIn("没找到", how)
        store.upsert_user("ou_odo_other", "木子")
        store.upsert_user("ou_odo_third", "木子（阿木）")
        oid, chat, how = todos.resolve_person("木子", "ou_x")
        self.assertEqual(oid, "ou_odo_5a90")  # 同名里只有他跟机器人有单聊


if __name__ == "__main__":
    unittest.main()
