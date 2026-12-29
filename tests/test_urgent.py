"""应用内加急（主人 11-26：只在上班时间、同一条对同一人只一次、只加急 Odo 自己发的）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import unittest
from unittest import mock

from odo import store, urgent, workhours  # noqa: E402

BJ = workhours.BJ
WORK = datetime.datetime(2026, 11, 26, 15, 0, tzinfo=BJ)      # 周四 15:00
NIGHT = datetime.datetime(2026, 11, 26, 20, 0, tzinfo=BJ)     # 周四 20:00
SAT = datetime.datetime(2026, 11, 28, 10, 0, tzinfo=BJ)       # 周六


class UrgentTest(unittest.TestCase):
    def setUp(self):
        c = store.db()
        c.execute("DELETE FROM sends"); c.execute("DELETE FROM meta")
        c.execute("INSERT OR REPLACE INTO chats(chat_id, chat_mode, peer_open_id) VALUES('oc_vito','p2p','ou_vito')")
        store.log_send(message_id="om_ask", chat_id="oc_vito", receive_id="oc_vito", receive_id_type="chat_id",
                       msg_type="text", content="{}", flow="crm.follow")
        store.log_send(message_id="om_dm", chat_id="oc_x", receive_id="ou_may", receive_id_type="open_id",
                       msg_type="text", content="{}", flow="crm.follow")
        self.api = mock.Mock()
        self.p = mock.patch.object(urgent, "client", return_value=mock.Mock(request=self.api))
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_上班时间加急单聊对方_只能一次(self):
        r = urgent.urgent("om_ask", "急单 30 分钟没回", now=WORK)
        self.assertEqual(r["user"], "ou_vito")
        args, kw = self.api.call_args
        self.assertEqual(args[:2], ("PATCH", "/im/v1/messages/om_ask/urgent_app"))
        self.assertEqual(kw["json"], {"user_id_list": ["ou_vito"]})
        self.assertEqual(kw["params"], {"user_id_type": "open_id"})
        with self.assertRaisesRegex(urgent.UrgentError, "已经对他加急过"):
            urgent.urgent("om_ask", "急单 30 分钟没回", now=WORK)
        self.assertEqual(self.api.call_count, 1)

    def test_按_open_id_发的消息默认加急收件人(self):
        self.assertEqual(urgent.urgent("om_dm", "急单 30 分钟没回", now=WORK)["user"], "ou_may")

    def test_下班后和周末不加急_告诉下个上班时间(self):
        with self.assertRaisesRegex(urgent.UrgentError, "11-27 09:00"):
            urgent.urgent("om_ask", "急单 30 分钟没回", now=NIGHT)
        with self.assertRaisesRegex(urgent.UrgentError, "11-30 09:00"):
            urgent.urgent("om_ask", "急单 30 分钟没回", now=SAT)
        self.api.assert_not_called()

    def test_不是_Odo_发的_没写原因_都不加急(self):
        with self.assertRaisesRegex(urgent.UrgentError, "不是 Odo 发出的"):
            urgent.urgent("om_other", "急单 30 分钟没回", now=WORK)
        with self.assertRaises(urgent.UrgentError):
            urgent.urgent("om_ask", "", now=WORK)
        self.api.assert_not_called()

    def test_飞书报错_不记成已加急_可以再试(self):
        self.api.side_effect = RuntimeError("99991672 no permission")
        with self.assertRaisesRegex(urgent.UrgentError, "没加急成功"):
            urgent.urgent("om_ask", "急单 30 分钟没回", now=WORK)
        self.assertIsNone(store.get_meta("urgent:om_ask:ou_vito"))


if __name__ == "__main__":
    unittest.main()
