import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from unittest import mock

from odo import store, todos  # noqa: E402


class PrecheckTest(unittest.TestCase):
    """在办预检（主人 12-08）：上一轮 Codex 查完之后没有新动静、离上次又不到最短间隔，就顺延，不起会话"""

    def setUp(self):
        for tb in ("todos", "todo_logs", "messages", "sends", "card_actions", "msg_reactions"):
            store.db().execute(f"DELETE FROM {tb}")
        store.register_chat("oc_dm", "send", "p2p")
        store.register_chat("oc_g", "group_list", "group")
        self.now = store.now()
        p = mock.patch.dict(os.environ, {"ODO_TODO_PRECHECK": "on",   # 12-09 起默认关；这里测的是打开时的规矩
                                         "ODO_TODO_EXPIRE_DAYS": "3650"})   # 有的用例把时间定在 2030 年，别被过期清理收掉
        p.start()
        self.addCleanup(p.stop)

    def test_off_by_default(self):
        """不设开关时，到点的在办一律照常叫，不替模型往后推"""
        tid = self._todo()
        self.assertFalse(self._due_for(tid), "打开时这件会被顺延")
        store.db().execute("UPDATE todos SET next_at=?, checking_until=NULL WHERE id=?", (self.now - 60, tid))
        with mock.patch.dict(os.environ):
            os.environ.pop("ODO_TODO_PRECHECK", None)
            self.assertFalse(todos.precheck_on())
            self.assertTrue(self._due_for(tid))

    def _todo(self, waiting="邓工答复脚管差异", checks=3, note="问了邓工 om_ask0001，还没回", ago=1800, **kw):
        tid = todos.add(title="Mark 问脚管差异", for_name="林小澄（Tess）", waiting=waiting, next_at=self.now - 60,
                        done_when="给 Tess 英文段落", goal="回 Mark", deliver_to="Mark", chat_id="oc_dm", for_open_id="ou_acheng", **kw)
        with mock.patch.dict(os.environ, {"ODO_OWNER": "codex"}):
            todos.note(tid, note)
        store.db().execute("UPDATE todo_logs SET at=? WHERE todo_id=?", (self.now - ago, tid))
        store.db().execute("UPDATE todos SET checks=?, next_at=? WHERE id=?", (checks, self.now - 60, tid))
        return tid

    def _msg(self, mid, chat, at, sid="ou_x", sender="user", parent=None, mentions=()):
        store.upsert_message({"message_id": mid, "chat_id": chat, "msg_type": "text", "create_time": at * 1000, "update_time": at * 1000,
                              "sender": {"id": sid, "sender_type": sender}, "body": {"content": json.dumps({"text": "好"})},
                              "parent_id": parent,
                              "mentions": [{"id": m, "id_type": "open_id", "key": f"@_user_{i + 1}"} for i, m in enumerate(mentions)] or None})

    def _due(self):
        return [t["id"] for t in todos.due(claim=True, now=self.now)]

    def test_quiet_person_wait_is_deferred(self):
        tid = self._todo()
        self.assertEqual(self._due(), [])
        t = todos.get(tid)
        self.assertEqual(t["next_at"], self.now - 1800 + todos.PRECHECK_GAP_PERSON)
        self.assertEqual(t["checks"], 3, "顺延不算检查次数")
        self.assertTrue(todos.show([tid])["logs"][-1]["text"].startswith(todos.PRECHECK_TAG))
        # 间隔满了照常跑，不会一直顺延
        got = todos.due(claim=True, now=t["next_at"] + 1)
        self.assertEqual([x["id"] for x in got], [tid])

    def test_system_wait_uses_shorter_gap(self):
        tid = self._todo(waiting="一号仓出库")
        self.assertEqual(self._due(), [])
        self.assertEqual(todos.get(tid)["next_at"], self.now - 1800 + todos.PRECHECK_GAP_SYS)

    def test_named_clock_time_is_not_deferred(self):
        """主人 12-09：模型在进展或在等的事里写到了它定的那个钟点，是有事要办，到点照常跑。
        不然会被推到下班后，第二天早上都没办"""
        import datetime
        self.now = int(datetime.datetime(2030, 1, 15, 18, 50, tzinfo=todos.BJ).timestamp())   # 定死钟点，免得跑单测的时刻影响结果
        def one(**kw):      # 一次只留一件：标题一样的在办建不了第二件
            store.db().execute("DELETE FROM todos")
            store.db().execute("DELETE FROM todo_logs")
            return self._todo(ago=39 * 60, **kw)
        tid = one(waiting="一号仓出库和快递揽收", note="18:11 复查：木子16:41确认已调，已取号。18:49或之后复查出库，给小禾发回填确认卡")
        self.assertEqual(self._due(), [tid])
        # 钟点写在「在等的事」里也算
        tid = one(waiting="一号仓出库；18:49后安排回填确认并告知小禾", note="已取号，等出库")
        self.assertEqual(self._due(), [tid])
        # 进展里只有已经过去的钟点（几点谁确认了什么）：不算，照旧顺延
        tid = one(waiting="一号仓出库", note="18:11 复查：木子16:41确认已调，仓库还没出库")
        self.assertEqual(self._due(), [])
        self.assertEqual(todos.get(tid)["next_at"], self.now - 39 * 60 + todos.PRECHECK_GAP_SYS)
        # 带 --next 记进展时系统自己会在末尾加「下次 01-15 18:49」：每条都有，不能当成模型写了钟点（不然预检等于全关）
        tid = one(waiting="一号仓出库", note="仓库还没出库")
        store.db().execute("UPDATE todo_logs SET text=? WHERE todo_id=? AND kind='note'", (f"仓库还没出库（下次 {todos.bj(self.now - 60)}）", tid))
        self.assertIn("下次 01-15 18:49", todos.logs(tid)[-1]["text"])
        self.assertEqual(self._due(), [])
        # 写的钟点离定的再看时间很远（说的是别的事）：不算
        one(waiting="一号仓出库", note="还没出库，仓库说 22:30 那班车走")
        self.assertEqual(self._due(), [])

    def test_runs_when_gap_already_passed(self):
        tid = self._todo(ago=4 * 3600)
        self.assertEqual(self._due(), [tid])

    def test_runs_when_requester_spoke(self):
        tid = self._todo()
        self._msg("om_dm1", "oc_dm", self.now - 600, sid="ou_acheng")
        self.assertEqual(self._due(), [tid])

    def test_runs_when_asked_chat_has_reply(self):
        """问话在别的单聊（进展里记着 om_），对方在那里回了"""
        store.register_chat("oc_deng", "send", "p2p")
        store.db().execute("INSERT INTO sends (message_id, chat_id, sent_at) VALUES ('om_ask0001','oc_deng',?)", (self.now - 1900,))
        tid = self._todo()
        self.assertEqual(self._due(), [])
        store.db().execute("UPDATE todos SET next_at=?, checking_until=NULL WHERE id=?", (self.now - 60, tid))
        self._msg("om_d1", "oc_deng", self.now - 300, sid="ou_deng")
        self.assertEqual(self._due(), [tid])

    def test_group_chatter_does_not_count_but_reply_to_odo_does(self):
        store.db().execute("INSERT INTO sends (message_id, chat_id, sent_at) VALUES ('om_ask0001','oc_g',?)", (self.now - 1900,))
        tid = self._todo()
        self._msg("om_g1", "oc_g", self.now - 900, sid="ou_lin")   # 群里别人聊别的
        self.assertEqual(self._due(), [])
        store.db().execute("UPDATE todos SET next_at=?, checking_until=NULL WHERE id=?", (self.now - 60, tid))
        self._msg("om_g2", "oc_g", self.now - 300, sid="ou_deng", parent="om_ask0001")
        self.assertEqual(self._due(), [tid])

    def test_runs_after_someone_else_noted(self):
        tid = self._todo()
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_abc"}):
            todos.note(tid, "【以这条为准】改问阿宁")
        self.assertEqual(self._due(), [tid])

    def test_runs_after_wake_note(self):
        tid = self._todo()
        with mock.patch.dict(os.environ, {"ODO_OWNER": "codex"}):
            todos.note(tid, "等的人在群里说话了：邓工说「好了」")
        self.assertEqual(self._due(), [tid])

    def test_early_checks_handoff_and_switch_run(self):
        self.assertEqual(self._due_for(self._todo(checks=1)), True)
        store.db().execute("DELETE FROM todos")
        with mock.patch.dict(os.environ, {"ODO_TODO_PRECHECK": "off"}):
            self.assertEqual(self._due_for(self._todo()), True)

    def _due_for(self, tid):
        return tid in self._due()


class WatchReplyElsewhereTest(unittest.TestCase):
    """等邓工答脚管，他在群里引用回的是别人的另一个问题「可以」，不该叫起来"""

    def setUp(self):
        for tb in ("todos", "todo_logs", "messages", "sends"):
            store.db().execute(f"DELETE FROM {tb}")
        store.register_chat("oc_g", "group_list", "group")

    def _msg(self, mid, at, sid, parent=None):
        store.upsert_message({"message_id": mid, "chat_id": "oc_g", "msg_type": "text", "create_time": at * 1000, "update_time": at * 1000,
                              "sender": {"id": sid, "sender_type": "user"}, "body": {"content": json.dumps({"text": "可以"})},
                              "parent_id": parent})

    def test_reply_to_someone_else_is_ignored(self):
        now = store.now()
        tid = todos.add(title="问邓工脚管", for_name="Tess", for_open_id="ou_acheng", waiting="邓工答复", next_at=now + 90000,
                        done_when="有结论", goal="回 Mark", deliver_to="Mark", watch=["oc_g|ou_deng"])
        at = now + 100
        self._msg("om_q", at, "ou_ling")                          # 玲玉问别的事
        self._msg("om_a", at + 10, "ou_deng", parent="om_q")      # 邓工回玲玉
        self.assertEqual(todos.due(claim=True, now=at + 400), [])
        self._msg("om_c", at + 500, "ou_acheng")                   # Tess 追问
        self._msg("om_b", at + 510, "ou_deng", parent="om_c")     # 邓工回 Tess：算
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=at + 900)], [tid])


if __name__ == "__main__":
    unittest.main()
