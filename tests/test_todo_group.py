"""同一个人到点的在办合成一条、半天最多主动找一次（主人 11-26：同事一早没说话收到六条）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import json
import unittest
from unittest import mock

from odo import codexreply as cr  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))


def T(i, chat="oc_xiaoyu", name="张小雨（Nina）", title=None):
    return {"id": i, "title": title or f"事 {i}", "for_name": name, "chat_id": chat, "waiting_on": "x", "done_when": "y",
            "next_at": 0, "next_bj": "11-26 10:00", "logs": []}


class GroupTest(unittest.TestCase):
    def test_group_by_person(self):
        g = cr.group_by_person([T(1), T(2, "oc_other", "孙悦"), T(3)])
        self.assertEqual([[t["id"] for t in x] for x in g], [[1, 3], [2]])

    def test_same_chat_other_owner_not_merged(self):
        """主人的在办挂在同事的私聊里，不能把同事的那件并成「都要跟主人说」"""
        g = cr.group_by_person([T(80, name="主人"), T(6, name="张小雨（Nina）"), T(5, name="Nina"), T(148, name="主人")])
        self.assertEqual([[t["id"] for t in x] for x in g], [[80, 148], [6, 5]])
        head = cr.build_person_todos_prompt(g[1]).split("合成一条消息")[0].split("同时到点")[1]
        self.assertIn("**张小雨（Nina）**", head)
        self.assertNotIn("**主人**", head)

    def test_group_prompt_one_message(self):
        p = cr.build_person_todos_prompt([T(1, title="星环资料"), T(2, title="Ben 夹具")])
        self.assertIn("合成一条消息", p)
        self.assertIn("确认卡片", p)
        self.assertIn("星环资料", p)
        self.assertIn("Ben 夹具", p)
        self.assertIn("todo done 1", p)
        self.assertIn("todo done 2", p)
        self.assertEqual(p.count("最后一行写："), 1)   # 每件各自的收尾格式不重复贴（开场附的手册要点里那句不带冒号，不算）


class CapTest(unittest.TestCase):
    now = datetime.datetime(2026, 11, 26, 10, 30, tzinfo=BJ)

    def _state(self, ts):
        return mock.patch.object(cr, "load_state", return_value={"proactive": {"oc_xiaoyu": int(ts.timestamp())}} if ts else {})

    def test_no_previous_contact(self):
        with self._state(None):
            self.assertIsNone(cr.capped_until([T(1)], self.now, msgs=[]))

    def test_contacted_within_hour_and_silent(self):
        """刚找过他、他没回：只等到那条之后一小时，不攒到下个时段（主人 12-03）"""
        with self._state(self.now.replace(hour=9, minute=44)):
            msgs = [{"who": "Odo", "at": "11-26 09:44"}]
            self.assertEqual(cr.capped_until([T(1)], self.now, msgs=msgs), "11-26 10:44")

    def test_hour_passed_can_ask_again(self):
        with self._state(self.now.replace(hour=9, minute=29)):
            msgs = [{"who": "Odo", "at": "11-26 09:29"}]
            self.assertIsNone(cr.capped_until([T(1)], self.now, msgs=msgs))

    def test_they_replied_since(self):
        with self._state(self.now.replace(hour=9, minute=44)):
            msgs = [{"who": "Odo", "at": "11-26 09:44"}, {"who": "张小雨（Nina）", "at": "11-26 10:02"}]
            self.assertIsNone(cr.capped_until([T(1)], self.now, msgs=msgs))

    def test_clicked_since_counts_as_talking(self):
        """点了按钮卡跟回了话一样，不攒到下半天"""
        sent = self.now.replace(hour=9, minute=44)
        for at, want in ((sent + datetime.timedelta(minutes=5), None), (sent - datetime.timedelta(minutes=5), "11-26 10:44")):
            g = [dict(T(1), logs=[{"kind": "clicked", "at": int(at.timestamp())}])]
            with self._state(sent):
                self.assertEqual(cr.capped_until(g, self.now, msgs=[]), want)

    def test_urgent_waits_unless_owner_must_decide(self):
        """急件也守一小时；只有要运营定的（换不换人、系统判成急件）不等（不然一个半小时能收到 6 条）"""
        sent = self.now.replace(hour=9, minute=44)
        after = int((sent + datetime.timedelta(minutes=30)).timestamp())
        for kind, want in (("urgent", "11-26 10:44"), ("urgent_tell", None)):
            g = [dict(T(1), urgent_info={"by": "ops"}, logs=[{"kind": kind, "at": after}])]
            with self._state(sent):
                self.assertEqual(cr.capped_until(g, self.now, msgs=[]), want)

    def test_previous_slot_doesnt_count(self):
        with self._state(self.now.replace(day=25, hour=16)):
            self.assertIsNone(cr.capped_until([T(1)], self.now, msgs=[]))

    def test_system_reminder_is_not_proactive(self):
        """主人 12-28：这一轮只弹了验证提醒，不算主动找过他，他别的事不顺延；同一轮还说了正事的照旧记"""
        since = self.now - datetime.timedelta(minutes=5)
        remind = {"who": "Odo", "at": self.now.strftime("%m-%d %H:%M"), "text": "弹了验证", "message_id": "om_v", "notice": True}
        said = {**remind, "message_id": "om_s", "text": "问到啦"}
        said.pop("notice")
        for msgs, want in (([remind], False), ([remind, said], True)):
            st = {}
            with mock.patch.object(cr, "load_state", return_value=st), mock.patch.object(cr, "save_state"), \
                    mock.patch.object(cr, "_chat_msgs", return_value=msgs):
                self.assertEqual(cr.mark_proactive("oc_owner", since, self.now), want)
                self.assertEqual("oc_owner" in (st.get("proactive") or {}), want)

    def test_chat_lines_label_system_reminders(self):
        conv = {"chat_id": "oc_owner", "mode": "p2p", "messages": [
            {"at": "11-26 09:00", "who": "Odo", "text": "弹了验证", "message_id": "om_v", "notice": True},
            {"at": "11-26 09:01", "who": "Odo", "text": "问到啦", "message_id": "om_s"}]}
        with mock.patch.object(cr, "_todo_off", return_value=False), \
                mock.patch.object(cr, "odo", return_value=mock.Mock(returncode=0, stdout=json.dumps({"conversations": [conv]}))):
            head, a, b, _ = cr.todo_chat_lines({"chat_id": "oc_owner", "for_name": "主人"}, last="")
        self.assertIn("不用隔一小时", head)
        self.assertIn("〔系统提醒〕", a)
        self.assertNotIn("〔系统提醒〕", b)

    def test_handoff_not_capped(self):
        with self._state(self.now.replace(hour=9, minute=44)):
            self.assertIsNone(cr.capped_until([T(1), T(2, title="转交：账号好了")], self.now, msgs=[]))

    def test_run_person_capped_runs_quietly(self):
        """半天找过他了：这轮不找他，但照常推进、催第三方（主人 11-26）。
        单件走 run_todo 复用原 thread 缓存，多件才走 run_group"""
        with mock.patch.object(cr, "capped_until", return_value="11-26 14:00"), \
                mock.patch.object(cr, "run_todo") as rt, mock.patch.object(cr, "run_group") as rg, \
                mock.patch.object(cr, "mark_proactive") as mp:
            self.assertEqual(cr.run_person([T(1)]), "capped")
        rt.assert_called_once()
        self.assertEqual(rt.call_args.kwargs.get("quiet_until"), "11-26 14:00")
        rg.assert_not_called()
        mp.assert_not_called()

        with mock.patch.object(cr, "capped_until", return_value="11-26 14:00"), \
                mock.patch.object(cr, "run_todo") as rt, mock.patch.object(cr, "run_group") as rg, \
                mock.patch.object(cr, "mark_proactive") as mp:
            self.assertEqual(cr.run_person([T(1), T(2)]), "capped")
        rg.assert_called_once()
        self.assertEqual(rg.call_args.kwargs.get("quiet_until"), "11-26 14:00")
        rt.assert_not_called()
        mp.assert_not_called()

    def test_single_quiet_prompt_and_reuse(self):
        """单件 capped 提示保留不找本人、照常催第三方，并且 run_todo 复用 todo_threads"""
        p = cr.build_todo_prompt(T(1, title="老周 补寄"), resumed=True, quiet_until="11-27 10:00", with_chat=False)
        self.assertIn("不给张小雨（Nina）发消息", p)
        self.assertIn("审批人", p)
        self.assertIn("11-27 10:00", p)
        self.assertIn("结果：已查完、催了谁", p)
        seen = {}
        with mock.patch.object(cr, "load_state", return_value={"todo_threads": {"1": "th_old"}}), \
                mock.patch.object(cr, "save_state"), \
                mock.patch.object(cr, "fresh_session", side_effect=lambda s, n: (s, n)), \
                mock.patch.object(cr, "run_codex", side_effect=lambda prompt, sess, *a, **k: seen.update(prompt=prompt, sess=sess) or (0, "th_old", "结果：还在等")), \
                mock.patch.object(cr, "_after_todo"), mock.patch.object(cr, "record"), mock.patch.object(cr, "discover_followup"):
            cr.run_todo(T(1, title="老周 补寄"), dry=True, quiet_until="11-27 10:00")
        self.assertEqual(seen["sess"], "th_old")
        self.assertIn("11-27 10:00", seen["prompt"])

    def test_quiet_prompt(self):
        p = cr.build_person_todos_prompt([T(1, title="Ben 补寄")], quiet_until="11-27 10:00")
        self.assertIn("不给", p)
        self.assertIn("审批人", p)
        self.assertIn("11-27 10:00", p)
        self.assertNotIn("合成一条消息", p)

    def test_night(self):
        """夜里：只自查办单，不找任何人；上班才说（主人 12-01）"""
        with mock.patch.object(cr, "run_group") as rg, mock.patch.object(cr, "run_todo") as rt, \
                mock.patch.object(cr, "mark_proactive") as mp:
            self.assertEqual(cr.run_person([T(1)], night=True), "night")
        self.assertTrue(rg.call_args.kwargs["night"])
        rt.assert_not_called()
        mp.assert_not_called()
        p = cr.build_person_todos_prompt([T(1)], "12-02 09:00", night=True)
        self.assertIn("不给任何人发消息", p)
        self.assertIn("12-02 09:00", p)
        self.assertNotIn("到了 SOP 该催的时候照常去催", p)

    def test_batch_from_work_hours_still_talks_after_off(self):
        """上班时拿到、拖过下班才轮到的：照常说，不变成夜里模式"""
        with mock.patch.object(cr, "in_work_hours", return_value=False), mock.patch.object(cr, "run_group") as rg, \
                mock.patch.object(cr, "capped_until", return_value=None), mock.patch.object(cr, "run_todo") as rt, \
                mock.patch.object(cr, "mark_proactive"):
            self.assertEqual(cr.run_person([T(1)]), "ran")
        rt.assert_called_once()
        rg.assert_not_called()

    def test_night_env_reaches_codex_and_no_night_alert(self):
        seen = {}
        with mock.patch.object(cr, "run_codex", side_effect=lambda *a, **k: seen.update(k) or (1, None, "")), \
                mock.patch.object(cr, "_after_todo"), mock.patch.object(cr, "record"), mock.patch.object(cr, "tell_owner") as tell:
            cr.run_group([T(1)], quiet_until="12-02 09:00", night=True)
        self.assertEqual(seen["meta"], {"night": True, "todo_ids": "1"})
        tell.assert_not_called()

    def test_tick_off_hours_asks_anytime_only(self):
        for work, want in ((False, ("--no-handoff", "--anytime-only")), (True, ("--no-handoff",))):
            with mock.patch.object(cr, "in_work_hours", return_value=work), mock.patch.object(cr, "_last_todo", 0.0), \
                    mock.patch.object(cr, "_todo_thread", None), mock.patch.object(cr, "busy_cooling", return_value=False), \
                    mock.patch.object(cr, "_due_todos", return_value=[]) as d:
                cr.todo_tick()
            d.assert_called_once_with(*want)

    def test_night_gate(self):
        from odo import policy
        for ok in (["todo", "note", "1"], ["user-search", "x"], ["digest"]):
            self.assertTrue(policy.night_ok(ok), ok)
        for no in (["send-note"], ["send-card"], ["urgent"], ["handoff"], ["ack"], ["react"], ["recall"], ["chat-todo"],
                   ["usermail", "send"], ["dev", "done"], ["bitable-update"]):
            self.assertFalse(policy.night_ok(no), no)

    def test_run_person_group_runs_once(self):
        with mock.patch.object(cr, "capped_until", return_value=None), \
                mock.patch.object(cr, "run_group") as rg, mock.patch.object(cr, "run_todo") as rt, \
                mock.patch.object(cr, "mark_proactive"):
            cr.run_person([T(1), T(2)])
            cr.run_person([T(3)])
        rg.assert_called_once()
        rt.assert_called_once()


if __name__ == "__main__":
    unittest.main()
