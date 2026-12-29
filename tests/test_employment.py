"""在不在职（employment.py，主人 12-10）：who 标离职、发给离职同事不发。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import types
import unittest
from unittest import mock

from odo import employment, store, todos  # noqa: E402


def fake_client(status):
    calls = []

    class C:
        def user(self, oid):
            calls.append(oid)
            if status is Exception:
                raise RuntimeError("no permission")
            return {"open_id": oid, "status": status.get(oid, {})}
    return C(), calls


class EmploymentTest(unittest.TestCase):
    def setUp(self):
        for t in ("users", "chats", "sends"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'resigned:%' OR key='directory'")
        store.upsert_user("ou_zl", "祝小林（荷叶）")
        store.upsert_user("ou_lj", "罗小斌（石头）")
        store.register_chat("oc_zl", "event", "p2p", "ou_zl")
        store.register_chat("oc_lj", "event", "p2p", "ou_lj")
        self.cli, self.calls = fake_client({"ou_zl": {"is_resigned": True}, "ou_lj": {"is_resigned": False}})
        p = mock.patch("odo.feishu.client", return_value=self.cli)
        p.start()
        self.addCleanup(p.stop)

    def test_resigned_cached(self):
        self.assertIs(employment.resigned("ou_zl"), True)
        self.assertIs(employment.resigned("ou_zl"), True)
        self.assertEqual(self.calls, ["ou_zl"], "一天内只问一次飞书")
        self.assertIs(employment.resigned("ou_lj"), False)

    def test_in_directory_no_call(self):
        store.set_meta("directory", {"users": {"ou_lj": {"name": "罗小斌", "depts": []}}, "depts": {}, "at": 9e12})
        self.assertIs(employment.resigned("ou_lj"), False)
        self.assertEqual(self.calls, [], "通讯录名单里有就不问")

    def test_unknown_does_not_block(self):
        cli, _ = fake_client(Exception)
        with mock.patch("odo.feishu.client", return_value=cli):
            self.assertIsNone(employment.resigned("ou_zl"))
            employment.gate(types.SimpleNamespace(to="oc_zl", to_type="chat_id", flow="t"))  # 不退出

    def test_who_marks_resigned_last(self):
        store.upsert_user("ou_zl2", "祝小林")
        hits = todos.find_people("祝小林")
        self.assertEqual(hits[-1]["open_id"], "ou_zl")
        self.assertTrue(hits[-1].get("resigned"))
        self.assertFalse(hits[0].get("resigned"))

    def test_send_gate(self):
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}):
            with self.assertRaises(SystemExit) as e:
                employment.gate(types.SimpleNamespace(to="oc_zl", to_type="chat_id", flow="t"))
            self.assertEqual(e.exception.code, 6)
            with self.assertRaises(SystemExit):
                employment.gate(types.SimpleNamespace(to="ou_zl", to_type="open_id", flow="t"))
            employment.gate(types.SimpleNamespace(to="oc_lj", to_type="chat_id", flow="t"))   # 在职照发
            employment.gate(types.SimpleNamespace(to="oc_owner", to_type="chat_id", flow="t"))  # 主人本人不查
        row = store.db().execute("SELECT error FROM sends ORDER BY rowid DESC LIMIT 1").fetchone()
        self.assertEqual(row["error"], "resigned")


if __name__ == "__main__":
    unittest.main()
