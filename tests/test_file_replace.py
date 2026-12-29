"""send.replace_old_file：同一个会话发同名文件的新版，撤回旧版（群里补一张表一晚发了 4 版）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest
from unittest import mock

from odo import send, store


class ReplaceOldFileTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM sends")
        self.fake = mock.Mock()
        p = mock.patch.object(send, "client", return_value=self.fake)
        p.start()
        self.addCleanup(p.stop)

    def _file(self, om, chat, at, key="fk"):
        store.log_send(message_id=om, chat_id=chat, receive_id=chat, receive_id_type="chat_id", msg_type="file",
                       content=json.dumps({"file_key": key}), flow="x", asks=0, sent_at=at)

    def test_new_version_recalls_old_same_name_same_chat(self):
        now = store.now()
        self._file("om_v1", "oc_proj", now - 1800)
        send.replace_old_file("om_v1", "补商品尺寸.xlsx", "x", now=now - 1800)
        self._file("om_other", "oc_proj", now - 1700)
        send.replace_old_file("om_other", "别的表.xlsx", "x", now=now - 1700)
        self._file("om_elsewhere", "oc_chloe", now - 1600)
        send.replace_old_file("om_elsewhere", "补商品尺寸.xlsx", "x", now=now - 1600)
        self._file("om_v2", "oc_proj", now)
        got = send.replace_old_file("om_v2", "补商品尺寸.xlsx", "x", now=now)
        self.assertEqual(got, {"recalled_old": ["om_v1"]})
        self.fake.recall_message.assert_called_once_with("om_v1")
        self._file("om_v3", "oc_proj", now + 60)
        self.assertEqual(send.replace_old_file("om_v3", "补商品尺寸.xlsx", "x", now=now + 60), {"recalled_old": ["om_v2"]})

    def test_keep_old(self):
        now = store.now()
        self._file("om_a", "oc_proj", now - 60)
        send.replace_old_file("om_a", "表.xlsx", "x", now=now - 60)
        self._file("om_b", "oc_proj", now)
        self.assertEqual(send.replace_old_file("om_b", "表.xlsx", "x", keep=True, now=now), {})
        self.fake.recall_message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
