"""发版重启不重发（主人 12-01：同一句给同事发了两条）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
from unittest import mock

from odo import drain, hubclient, send, store  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class UuidTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM sends")
        store.db().commit()

    def test_lost_record_same_uuid_recorded_new_uuid(self):
        a = send.auto_uuid("oc_r", "post", "三款已提审")
        self.assertEqual(a, send.auto_uuid("oc_r", "post", "三款已提审"), "没记下来：同号")
        self.assertLessEqual(len(a), 50)
        self.assertNotEqual(a, send.auto_uuid("oc_x", "post", "三款已提审"))
        self.assertNotEqual(a, send.auto_uuid("oc_r", "post", "三款已提审。"))
        store.log_send(receive_id="oc_r", receive_id_type="chat_id", msg_type="post", content="三款已提审", error="超时")
        self.assertEqual(a, send.auto_uuid("oc_r", "post", "三款已提审"), "报错的不算发成")
        store.log_send(receive_id="oc_r", receive_id_type="chat_id", msg_type="post", content="三款已提审", message_id="om_1")
        self.assertNotEqual(a, send.auto_uuid("oc_r", "post", "三款已提审"), "记下来了再发：换号")

    def test_send_passes_uuid_and_keeps_given_one(self):
        c = mock.Mock()
        c.send_message.return_value = {"message_id": "om_9", "chat_id": None}
        with mock.patch.object(send, "client", return_value=c), mock.patch("odo.reactions.after_send"):
            send._send_message("oc_r", "text", {"text": "x"}, flow="t")
            send._send_message("oc_r", "text", {"text": "y"}, flow="t", uuid="mine")
        self.assertTrue(c.send_message.call_args_list[0].kwargs["uuid"].startswith("odo-"))
        self.assertEqual(c.send_message.call_args_list[1].kwargs["uuid"], "mine")


class DrainTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, drain, "_draining", False)

    def test_worth_waiting(self):
        self.assertTrue(drain.worth_waiting(["send-note", "--to", "oc"]))
        self.assertTrue(drain.worth_waiting(["todo", "note", "1"]))
        for no in (["digest"], ["choice", "om", "--wait", "3600"], ["query", "--wait=60"], [], None, [1]):
            self.assertFalse(drain.worth_waiting(no), no)

    def test_wait_for_busy_and_reject_new(self):
        go = threading.Event()

        def work():
            with drain.hold():
                go.wait(3)
        th = threading.Thread(target=work)
        th.start()
        time.sleep(0.05)
        drain.begin()
        with self.assertRaises(drain.Draining):
            with drain.hold(reject=True):
                pass
        self.assertEqual(drain.wait(0.1), 1)
        go.set()
        self.assertEqual(drain.wait(2), 0)
        th.join()

    def test_sigterm_finishes_then_exits(self):
        code = ("import os, signal, threading, time\nfrom odo import drain\ndrain.install()\n"
                "def w():\n  with drain.hold():\n    print('on', flush=True); time.sleep(1); print('sent', flush=True)\n"
                "threading.Thread(target=w, daemon=True).start()\nthreading.Event().wait()\n")
        p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "on")
        p.terminate()
        out, _ = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0)
        self.assertIn("sent", out)
        self.assertIn("都做完了", out)

    def _row(self, status, ago=0, confirmed_ago=None):
        now = store.now()
        wid = store.db().execute("INSERT INTO user_writes(open_id, app_token, table_id, updates, reason, status, created_at, confirmed_at) "
                                 "VALUES('ou_x','a','t','[]','r',?,?,?)",
                                 (status, now - ago, None if confirmed_ago is None else now - confirmed_ago)).lastrowid
        store.db().commit()
        return wid

    def test_table_write_with_wait_settles_before_exit(self):
        """bitable-update --wait 15 刚登记完就被发版打断"""
        store.db().execute("DELETE FROM user_writes")
        argv = ["bitable-update", "--file", "-", "--wait", "15"]
        self.assertFalse(drain.worth_waiting(argv))
        wid = self._row("pending")
        done = []

        def write():
            time.sleep(0.3)
            store.db().execute("UPDATE user_writes SET status='done' WHERE id=?", (wid,))
            store.db().commit()
            done.append(1)
        th = threading.Thread(target=write)
        th.start()
        self.assertEqual(drain.wait_tables(time.monotonic() + 5), 0)
        self.assertTrue(done)
        th.join()

    def test_waiting_for_click_or_long_dead_row_does_not_hold(self):
        store.db().execute("DELETE FROM user_writes")
        self._row("waiting_confirm")
        self._row("pending", ago=3600)                       # 早就断在那里的
        t = time.monotonic()
        self.assertEqual(drain.wait_tables(t + 5), 0)
        self.assertLess(time.monotonic() - t, 1)
        self._row("running", ago=3600, confirmed_ago=1)       # 发卡很久了、刚点确认正在写：要等
        self.assertEqual(drain.wait_tables(time.monotonic() + 0.3), 1)

    def test_table_command_just_arrived_is_waited(self):
        store.db().execute("DELETE FROM user_writes")
        with mock.patch.object(drain, "TABLE_START", 0.4), mock.patch.object(drain, "TABLE_BACK", 0.1):
            with drain.table_write(["sheet-update", "--wait", "30"]):   # 记录还没落库
                t = time.monotonic()
                self.assertEqual(drain.wait_tables(t + 5), 0)
                self.assertGreater(time.monotonic() - t, 0.35)
            with drain.table_write(["choice", "om", "--wait", "60"]):
                self.assertEqual(drain._tables, {})
        self.assertEqual(drain._tables, {})

    def _forward(self, opener):
        env = {"ODO_HUB_URL": "http://hub", "ODO_HUB_TOKEN": "t" * 40}
        with mock.patch.dict(os.environ, env), mock.patch.object(hubclient.time, "sleep"), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch.object(hubclient.urllib.request, "build_opener", return_value=opener):
            return hubclient.forward(["send-note", "--to", "oc", "--text", "x", "--flow", "t"]), err.getvalue()

    def test_client_retries_send_while_draining(self):
        op = mock.Mock()
        busy = lambda: urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(json.dumps({"draining": True}).encode()))
        op.open.side_effect = [busy() for _ in range(8)] + [io.BytesIO(b'{"code": 0, "stdout": "", "stderr": ""}')]
        self.assertEqual(self._forward(op)[0], 0)
        self.assertEqual(op.open.call_count, 9)

    def test_lost_connection_tells_how_to_resend(self):
        import http.client
        op = mock.Mock()
        op.open.side_effect = http.client.RemoteDisconnected("Remote end closed connection without response")
        rc, err = self._forward(op)
        self.assertEqual((rc, op.open.call_count), (1, 1))
        self.assertIn("原样再跑一次", err)


if __name__ == "__main__":
    unittest.main()
