import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import subprocess
import unittest
from unittest import mock

from odo import codexhome, codexreply as cr


def todo(i, chat="oc_abc", last="12-10 10:00", name="小林"):
    return {"id": i, "title": f"件{i}", "for_name": name, "chat_id": chat, "waiting_on": "等", "done_when": "办完",
            "next_bj": "12-10 12:00", "checks": 2,
            "logs": [{"at_bj": "12-10 09:00", "by_owner": "dev", "text": "开发记的"},
                     {"at_bj": last, "by_owner": "codex", "text": "查过"}]}


def digest_out(mode="p2p", msgs=None):
    msgs = msgs if msgs is not None else [
        {"at": "12-10 09:30", "who": "Odo", "text": "第一行\n<font color='grey'>灰字</font>", "message_id": "om_1"},
        {"at": "12-10 11:00", "who": "小林", "text": "好的" + "长" * 400, "message_id": "om_2"}]
    return json.dumps({"conversations": [{"chat_id": "oc_abc", "mode": mode, "messages": msgs}]})


class PrefetchTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ODO_TODO_PREFETCH": "on"})
        self.env.start()
        self.calls = []
        self.out = digest_out()

        def fake(*args, timeout=120):
            if args[0] != "digest":
                return subprocess.CompletedProcess(args, 0, "[]", "")
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 0, self.out, "")
        self.p = mock.patch.object(cr, "odo", fake)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.env.stop()

    def test_single_todo_gets_chat_with_new_mark(self):
        text = cr.build_todo_prompt(todo(1))
        self.assertIn("小林单聊最近两天的消息", text)
        self.assertIn("第一行 / 灰字（om_1）", text)
        self.assertNotIn("<font", text)
        self.assertIn("〔新〕", text.split("om_2")[1][:5])
        self.assertNotIn("〔新〕", text.split("om_1")[1][:5])
        self.assertIn("…", text)   # 长消息截了
        self.assertEqual(self.calls[0][:3], ("digest", "--person", "oc_abc"))

    def test_group_fetches_once_and_shows_once(self):
        text = cr.build_person_todos_prompt([todo(1, last="12-10 10:00"), todo(2, last="12-10 08:00")])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(text.count("单聊最近两天的消息"), 1)
        self.assertIn("〔新〕", text.split("om_1")[1][:5])   # 按最早那件查完的时间算

    def test_group_chat_skipped_and_failure_skipped(self):
        self.out = digest_out(mode="group")
        self.assertNotIn("单聊", cr.build_todo_prompt(todo(1)))
        self.out = "oops"
        self.assertNotIn("单聊", cr.build_todo_prompt(todo(1)))
        self.assertNotIn("单聊", cr.build_todo_prompt(todo(1, chat="")))

    def test_no_messages_says_so(self):
        self.out = json.dumps({"conversations": []})
        self.assertIn("这两天没有消息", cr.build_todo_prompt(todo(1)))

    def test_off_switch(self):
        with mock.patch.dict(os.environ, {"ODO_TODO_PREFETCH": "off"}):
            self.assertNotIn("单聊", cr.build_todo_prompt(todo(1)))
        self.assertEqual(self.calls, [])


class FeaturesOffTest(unittest.TestCase):
    def test_goals_off_image_gen_on(self):
        a = codexhome.args(home="/h", skills_src="/nonexistent", user_config="/nonexistent")
        self.assertIn("features.goals=false", a)
        self.assertNotIn("features.image_generation=false", a)


if __name__ == "__main__":
    unittest.main()
