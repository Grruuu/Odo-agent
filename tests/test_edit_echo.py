"""edit-note 改完的话跟上面还在的那条几乎一样就打回（send.find_echo）。单号、人名是编的。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from unittest import mock

from odo import send, store  # noqa: E402
from odo import __main__ as cli  # noqa: E402

NOW = 1_800_000_000
CHAT = "oc_wh"
ASK = "XSDS26120000099 这票路远，麻烦把脚架和球台装同一箱，出库前用纸箱加固一下哈。加固好了跟我说一声，我接着盯出库"
NUDGE = "昨天那票，外面有用纸箱加固吗？路上要走挺久，辛苦帮忙看一眼～"
COPIED = "XSDS26120000099 这票路远，麻烦把脚架和球台装同一箱，出库前用纸箱加固。看到回我个“收到”就好，辛苦啦"
SHORT = "这票出库前记得用纸箱加固哈，看到回我个“收到”就好，辛苦啦"


def put(om, text, at, chat=CHAT, flow="crm.x", msg_type="post"):
    content = json.dumps(send.build_post(text) if msg_type == "post" else send.build_note(text), ensure_ascii=False)
    store.log_send(message_id=om, chat_id=chat, receive_id=chat, receive_id_type="chat_id", msg_type=msg_type,
                   content=content, flow=flow, asks=1, sent_at=at)


class EditEchoTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "msg_reads"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().commit()
        put("om_ask", ASK, NOW - 18 * 3600)
        put("om_nudge", NUDGE, NOW - 3600)

    def echo(self, text, om="om_nudge"):
        return send.find_echo(om, text, now=NOW)

    def test_copying_the_earlier_ask_is_caught(self):
        self.assertEqual(self.echo(COPIED)["message_id"], "om_ask")

    def test_short_nudge_passes(self):
        self.assertIsNone(self.echo(SHORT))

    def test_small_fix_to_itself_passes(self):
        self.assertIsNone(self.echo(ASK.replace("一下哈", "一下"), om="om_ask"))

    def test_other_order_other_chat_or_old_passes(self):
        self.assertIsNone(self.echo(COPIED.replace("099", "100")))
        put("om_there", NUDGE, NOW - 60, chat="oc_other")
        self.assertIsNone(self.echo(COPIED, om="om_there"))
        self.assertIsNone(send.find_echo("om_nudge", COPIED, now=NOW + 4 * 86400))

    def test_recalled_or_since_rewritten_passes(self):
        put("om_ask", "这票不用加固啦，按原样出库就行，麻烦你了", NOW - 600, flow="crm.x.edit")   # 上面那条自己也改过：比最新一版
        self.assertIsNone(self.echo(COPIED))
        store.db().execute("DELETE FROM sends WHERE flow='crm.x.edit'")
        self.assertIsNotNone(self.echo(COPIED))
        store.log_send(message_id="om_ask", chat_id=CHAT, msg_type="recall", flow="crm.x.recall", asks=0)
        self.assertIsNone(self.echo(COPIED))

    def test_gate_exits_and_style_ok_passes(self):
        class A:
            cmd, message_id, style_ok, intent, flow = "edit-note", "om_nudge", False, None, "crm.x"
        env = {"FEISHU_OWNER_CHAT_ID": "oc_me", "FEISHU_OWNER_OPEN_ID": "ou_me"}
        with mock.patch.dict(os.environ, env), mock.patch("odo.owner.current", return_value="codex"), \
                mock.patch("odo.store.now", return_value=NOW), mock.patch("odo.send.read_by_anyone", return_value=False), \
                mock.patch("odo.semantic.validate_send", return_value=[]):
            with self.assertRaises(SystemExit) as e, mock.patch("sys.stderr") as err:
                cli._style_gate(A(), COPIED, CHAT)
            self.assertEqual(e.exception.code, 5)
            self.assertIn("om_ask", "".join(str(x.args[0]) for x in err.write.call_args_list))
            cli._style_gate(A(), SHORT, CHAT)
            a = A()
            a.style_ok = True
            cli._style_gate(a, COPIED, CHAT)


if __name__ == "__main__":
    unittest.main()
