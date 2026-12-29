"""晚点发（later.py，--later-min）：不发网络请求、不起子进程。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from unittest import mock

from odo import later, pending, people, store  # noqa: E402
from odo import __main__ as cli  # noqa: E402

NOW = 1_800_000_000


def put(mid, cid, text, t, sender="user", sid="ou_amy"):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}})


class LaterTest(unittest.TestCase):
    def setUp(self):
        for f in ("_guard_repeats", "_guard_claude", "_pace"):  # 命令行会打开这几个全局开关，跑完要还原，不然后面的测试文件会被拦
            p = mock.patch(f"odo.send.{f}", False)
            p.start()
            self.addCleanup(p.stop)
        for t in ("sends", "messages", "meta", "typing", "chats", "deferred_sends"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().commit()
        store.register_chat("oc_c", "event", "p2p", "ou_amy")

    def test_later_min_due_after_n_minutes_in_work_hours(self):
        # 主人 11-25：一件一件问，下一件隔一阵再说；到点下班了挪到下个上班时段
        import datetime
        bj = datetime.timezone(datetime.timedelta(hours=8))
        t = int(datetime.datetime(2027, 1, 28, 15, 0, tzinfo=bj).timestamp())
        self.assertEqual(later.due_after(45 * 60, now=t), t + 45 * 60)
        late = int(datetime.datetime(2027, 1, 28, 19, 40, tzinfo=bj).timestamp())
        d = datetime.datetime.fromtimestamp(later.due_after(60 * 60, now=late), bj)
        self.assertEqual((d.day, d.hour), (29, 9))

    def test_cli_queues_then_pending_treats_as_answered(self):
        put("om_q", "oc_c", "收到，我先看上一件", NOW - 120)
        with mock.patch.object(store, "now", return_value=NOW), mock.patch.object(cli.send, "send_note") as sn, \
                mock.patch("builtins.print") as pr:
            cli.main(["send-note", "--to", "oc_c", "--text", "对了，我又找到一处要跟你对的", "--flow", "crm.reply", "--later-min", "8"])
        sn.assert_not_called()
        out = json.loads(pr.call_args.args[0])
        self.assertIn("queued", out)
        q = later.queued_for("oc_c")
        self.assertEqual(len(q), 1)
        with mock.patch.object(people, "profile", return_value={"route": "crm", "name": "张小雨"}):
            self.assertEqual(pending.pending(now=NOW + 60), [], "排着的回复算接住了，不再叫 Codex")
            put("om_2", "oc_c", "查到了吗", NOW + 120)
            got = pending.pending(now=NOW + 200)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["queued"][0]["id"], q[0]["id"])

    def test_later_min_ignored_when_answering_her_message(self):
        # 回她问过的事不往后排；自己补充的（不回她的消息）照排
        put("om_q", "oc_c", "看下 BX1024 的首批和分货记录", NOW - 600)
        with mock.patch.object(store, "now", return_value=NOW), mock.patch.object(cli.send, "send_note", return_value={}) as sn, \
                mock.patch("builtins.print"):
            cli.main(["send-note", "--to", "oc_c", "--text", "首批 1,080 台，实分 720 台", "--flow", "crm.reply",
                      "--reply-to", "om_q", "--later-min", "6"])
            sn.assert_called_once()
            cli.main(["send-note", "--to", "oc_c", "--text", "对了，刚想起来还有个事", "--flow", "crm.reply", "--later-min", "6"])
        sn.assert_called_once()
        self.assertEqual(len(later.queued_for("oc_c")), 1)

    def test_research_flag_is_gone(self):
        # 查资料的回复不再压 10–20 分钟，查好就发
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as e:
            cli.main(["send-note", "--to", "oc_c", "--text", "查好啦", "--flow", "crm.reply", "--research"])
        self.assertEqual(e.exception.code, 2)

    def test_run_due_rebuilds_argv_with_inline_text(self):
        rid = later.queue("send-note", "oc_c", {"flow": "crm.reply", "reply_to": "om_q", "text": "查好啦\n第二段", "to_type": "chat_id"},
                          NOW - 1, owner="codex", preview="查好啦")
        with mock.patch.object(later.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="{}", stderr="")) as run:
            got = later.run_due(now=NOW)
        argv = run.call_args.args[0]
        self.assertIn("--text", argv)
        self.assertEqual(argv[argv.index("--text") + 1], "查好啦\n第二段")
        self.assertEqual(run.call_args.kwargs["env"]["ODO_OWNER"], "codex")
        self.assertEqual(got, [(rid, "sent", "{}")])
        self.assertEqual(later.queued_for("oc_c"), [])

    def test_cancel(self):
        rid = later.queue("send-note", "oc_c", {"flow": "x", "text": "t"}, NOW + 600)
        self.assertEqual(later.main(mock.Mock(cancel=rid, send_now=None, chat=None)), {"canceled": rid})
        self.assertEqual(later.queued_for("oc_c"), [])


if __name__ == "__main__":
    unittest.main()
