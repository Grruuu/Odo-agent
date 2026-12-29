"""回自己没读的那条做更正，改成编辑或撤回原消息（主人 12-16，同事几分钟里收到三条更正后加的；
那次她每条几秒内就读了，已读放行，这里测的是对方还没读的情况）。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from unittest import mock

from odo import send, store  # noqa: E402
from odo import __main__ as cli  # noqa: E402

NOW = 1_800_000_000
ENV = {"FEISHU_OWNER_CHAT_ID": "oc_me", "FEISHU_OWNER_OPEN_ID": "ou_me"}


class A:
    style_ok = False
    to = "oc_xiaohe"
    reply_to = "om_ask"
    intent = "correction"


def _sent(om, at, msg_type="post", flow="crm.x", chat="oc_xiaohe"):
    store.log_send(message_id=om, chat_id=chat, receive_id=chat, receive_id_type="chat_id", msg_type=msg_type,
                   content="{}", flow=flow, asks=1, sent_at=at)


class SelfFixTest(unittest.TestCase):
    def setUp(self):
        c = store.db()
        for t in ("sends", "messages", "msg_reads"):
            c.execute(f"DELETE FROM {t}")
        c.commit()
        _sent("om_ask", NOW - 120)
        _sent("om_ask", NOW - 60, flow="crm.x.edit")   # 已经 edit-note 改过一次
        self.p = [mock.patch.dict(os.environ, ENV), mock.patch("odo.owner.current", return_value="codex"),
                  mock.patch("odo.store.now", return_value=NOW)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def gate(self, text, read=False, **kw):
        a = A()
        for k, v in kw.items():
            setattr(a, k, v)
        with mock.patch("odo.send.read_by_anyone", return_value=read):
            cli._self_fix_gate(a, text)

    def test_blocks_correction_on_own_unread(self):
        with self.assertRaises(SystemExit) as e, mock.patch("sys.stderr") as err:
            self.gate("刚才按行号认错了，去掉 K-01 还是同样的报错")
        self.assertEqual(e.exception.code, 5)
        said = "".join(str(x.args[0]) for x in err.write.call_args_list)
        self.assertIn("edit-note om_ask", said)
        self.assertIn("recall om_ask", said)
        self.assertIn("已经改过", said)

    def test_blocks_retraction_soon_even_without_intent(self):
        with self.assertRaises(SystemExit):
            self.gate("不用再查啦，已经对上了", intent=None)

    def test_read_or_answered_goes_through(self):
        self.gate("这个不用了，打扰啦", read=True)   # 读过了：照手册补一句
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, create_time) VALUES(?,?,?,?)",
                           ("om_her", "oc_xiaohe", "user", (NOW - 30) * 1000))
        store.db().commit()
        self.gate("那就是 K-02 的，我去找产品负责人")   # 她回过了：在她那条下面说

    def test_not_own_or_recalled_goes_through(self):
        self.gate("说错了，是 L221B", reply_to="om_someone_else")
        store.log_send(message_id="om_ask", chat_id="oc_xiaohe", msg_type="recall", flow="crm.x.recall", asks=0)
        self.gate("说错了，是 L221B")

    def test_old_ones(self):
        _sent("om_yday", NOW - 20 * 3600)
        self.gate("X 还没回，我再追一下", reply_to="om_yday", intent=None)   # 隔天再问不算叠消息
        with self.assertRaises(SystemExit):
            self.gate("更正一下，是 L221B", reply_to="om_yday")             # 还能改，就改原消息
        _sent("om_old", NOW - 25 * 3600)
        self.gate("更正一下，是 L221B", reply_to="om_old")                   # 普通消息过了 24 小时改不了，才另发

    def test_owner_and_no_reply_to_skip(self):
        self.gate("刚才说错了", to="oc_me")
        self.gate("刚才说错了", reply_to=None)
        with mock.patch("odo.owner.current", return_value=None):
            self.gate("刚才说错了")


if __name__ == "__main__":
    unittest.main()
