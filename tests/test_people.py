"""认人档案（people.py）：三档判断、Odo 发送记录当二级用户、人工修改优先。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import atexit
import os
import shutil
import tempfile
import unittest
from unittest import mock

if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)

from odo import people, store  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402


def sys_(known=True, assistant=False, actions=0, system="crm", role="OPS", regions=("北美",)):
    return {"system": system, "label": system.upper(), "known": known, "role": role, "role_label": people.ROLE_LABELS.get(role),
            "regions": list(regions), "assistant": assistant, "actions_30d": actions, "last_login_at": None}


class DecideTest(unittest.TestCase):
    def test_owner(self):
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner"}):
            tier, route, _, _ = people.decide("ou_owner", {}, [sys_(assistant=True)], [], {})
        self.assertEqual((tier, route), ("owner", "owner"))

    def test_single_system_with_assistant_is_pinned(self):
        tier, route, func, _ = people.decide("ou_a", {}, [sys_(assistant=True)], [], {})
        self.assertEqual((tier, route), ("pinned", "crm"))
        self.assertEqual(func, "CRM · 社媒运营（北美）")

    def test_single_system_heavy_use_is_pinned(self):
        self.assertEqual(people.decide("ou_a", {}, [sys_(actions=people.PIN_ACTIONS)], [], {})[0], "pinned")
        self.assertEqual(people.decide("ou_a", {}, [sys_(actions=3)], [], {})[0], "guessed")

    def test_contacted_only_is_guessed_secondary(self):
        contacted = [{"project": "crm", "label": "CRM", "flows": ["crm.sample_stock"], "count": 2, "last_at": 10, "waiting": True}]
        tier, route, func, ev = people.decide("ou_b", {}, [sys_(known=False)], contacted, {})
        self.assertEqual((tier, route, func), ("guessed", "crm", "CRM 二级用户"))
        self.assertIn("还在等回复", ev[-1]["text"])

    def test_nobody(self):
        self.assertEqual(people.decide("ou_c", {}, [sys_(known=False)], [], {})[:2], ("unknown", ""))

    def test_manual_wins(self):
        tier, route, func, ev = people.decide("ou_d", {"job_title": "PMC"}, [sys_(actions=1)], [], {"function": "PMC 计划", "pinned": True})
        self.assertEqual((tier, route, func), ("pinned", "crm", "PMC 计划"))
        self.assertEqual(ev[0]["source"], "人工")

    def test_directory_title_used_when_no_system(self):
        self.assertEqual(people.decide("ou_e", {"job_title": "物流专员", "departments": ["供应链"]}, [], [], {})[2], "物流专员")


class IdentifyTest(unittest.TestCase):
    def setUp(self):
        people._db().execute("DELETE FROM people")
        store.db().execute("DELETE FROM sends")

    def test_history_and_systems_and_manual(self):
        store.log_send(message_id="om_1", chat_id="oc_x", receive_id="on_u1", receive_id_type="union_id", msg_type="text",
                       content="{}", identity=None, flow="crm.sample_stock", asks=1, sent_at=100, error=None)
        store.log_send(message_id="om_2", chat_id="oc_x", receive_id="on_u1", receive_id_type="union_id", msg_type="text",
                       content="{}", identity=None, flow="odo.selftest", asks=0, sent_at=200, error=None)
        calls = []

        def post(url, payload):
            calls.append((url, payload))
            return {"known": False}

        fake = mock.Mock()
        fake.user.return_value = {"name": "王审批", "union_id": "on_u1"}
        env = {"ODO_SYSTEMS": '{"crm": {"label": "CRM", "whois": "http://crm/whois"}}', "FEISHU_OWNER_OPEN_ID": "ou_owner"}
        with mock.patch.dict(os.environ, env), mock.patch.object(people, "client", return_value=fake):
            pf = people.identify("ou_u1", post=post)
            self.assertEqual(calls, [("http://crm/whois", {"unionId": "on_u1", "openId": "ou_u1"})])
            self.assertEqual((pf["tier"], pf["route"], pf["function"]), ("guessed", "crm", "CRM 二级用户"))
            self.assertEqual(pf["contacted"][0]["flows"], ["crm.sample_stock"])  # odo.* 不算
            self.assertTrue(pf["contacted"][0]["waiting"])
            # TTL 内不重认
            people.identify("ou_u1", post=post)
            self.assertEqual(len(calls), 1)
            pf = people.set_manual("ou_u1", function="PMC", pinned=True)
            self.assertEqual((pf["tier"], pf["function"]), ("pinned", "PMC"))
            pf = people.set_manual("ou_u1", function="", pinned=False)
            self.assertEqual((pf["tier"], pf["function"]), ("guessed", "CRM 二级用户"))

    def test_directory_from_system_when_odo_cannot_see(self):
        fake = mock.Mock()
        fake.user.return_value = {"name": "小唐", "union_id": "on_cx"}
        post = lambda url, payload: {"known": False, "directory": {"jobTitle": "物流专员", "departments": ["供应链部"]}}  # noqa: E731
        with mock.patch.dict(os.environ, {"ODO_SYSTEMS": '{"crm": {"label": "CRM", "whois": "http://crm/whois"}}'}), \
                mock.patch.object(people, "client", return_value=fake):
            pf = people.identify("ou_cx", force=True, post=post)
        self.assertEqual((pf["tier"], pf["function"]), ("unknown", "物流专员"))
        self.assertEqual(pf["directory"]["via"], "CRM")
        self.assertNotIn("directory", pf["systems"][0])

    def test_system_down_keeps_last_answer(self):
        fake = mock.Mock()
        fake.user.return_value = {"name": "阿宁", "union_id": "on_ch"}
        env = {"ODO_SYSTEMS": '{"crm": {"label": "CRM", "whois": "http://crm/whois"}}'}
        up = lambda url, payload: {"known": True, "role": "OPS", "regions": ["北美"], "assistant": True, "actions30d": 31}  # noqa: E731

        def down(url, payload):
            raise OSError("Connection refused")
        with mock.patch.dict(os.environ, env), mock.patch.object(people, "client", return_value=fake):
            self.assertEqual(people.identify("ou_ch", force=True, post=up)["tier"], "pinned")
            pf = people.identify("ou_ch", force=True, post=down)
        self.assertEqual(pf["tier"], "pinned")
        self.assertTrue(pf["systems"][0]["stale"])
        self.assertTrue(any("Connection refused" in e for e in pf["errors"]))
        with mock.patch.dict(os.environ, env), mock.patch.object(people, "client", return_value=fake):
            self.assertEqual(people.identify("ou_new", force=True, post=down)["systems"], [])

    def test_directory_failure_keeps_other_sources(self):
        fake = mock.Mock()
        fake.user.side_effect = FeishuError("查询用户", 41050, "no permission")
        with mock.patch.dict(os.environ, {"ODO_SYSTEMS": "{}"}), mock.patch.object(people, "client", return_value=fake):
            pf = people.identify("ou_none", force=True)
        self.assertEqual(pf["tier"], "unknown")
        self.assertTrue(any("通讯录" in e for e in pf["errors"]))

    def test_systems_config_from_shadow_url(self):
        with mock.patch.dict(os.environ, {"ODO_SHADOW_URL": "http://backend:8080/api/assistant/odo-inbound"}, clear=False):
            os.environ.pop("ODO_SYSTEMS", None)
            self.assertEqual(people.systems_config()["crm"]["whois"], "http://backend:8080/api/assistant/odo-whois")


if __name__ == "__main__":
    unittest.main()
