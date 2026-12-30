"""多系统接入（odo/systems.py 和按系统分的待回 / 提示 / 定时任务）。

认错系统，Codex 会拿 CRM 的报价规矩去答 OMS 的发货问题。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import unittest
from unittest import mock

from odo import codexreply, pending, people, store, systems  # noqa: E402

NOW = 1_800_000_000


def put(mid, cid, text, t, sender="user", sid="ou_qm"):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}})


class SystemsTest(unittest.TestCase):
    def test_flow_and_group_lookup(self):
        self.assertEqual(systems.by_flow("oms.support"), "oms")
        self.assertEqual(systems.by_flow("crm.shipment.nudge"), "crm")
        self.assertIsNone(systems.by_flow("odo.reply"))
        self.assertTrue(systems.is_business_flow("oms.freight_quote_update"))
        self.assertFalse(systems.is_business_flow("oms.reply"), "回话不算主动找")
        self.assertEqual(systems.by_group("oc_testgroupq0000000000000000000003"), "oms")
        self.assertTrue(systems.handbook("oms").endswith("odo-test-systems/oms/odo/handbook.md"), "Codex 读 OMS master 的只读副本")
        self.assertTrue(systems.handbook("crm").endswith("odo-test-systems/crm/odo/handbook.md"), "CRM 业务手册归 CRM 仓库维护")


class SystemRoutingTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"})
        self.env.start()
        store.register_chat("oc_qm", "event", "p2p", "ou_qm")
        self.prof = mock.patch.object(people, "profile", return_value={"open_id": "ou_qm", "name": "周木子", "tier": "guessed"})
        self.prof.start()

    def tearDown(self):
        self.prof.stop()
        self.env.stop()

    def test_odo_found_her_for_oms_so_oms_handbook(self):
        store.log_send(message_id="om_s", chat_id="oc_qm", receive_id="oc_qm", receive_id_type="chat_id", msg_type="text",
                       content="{}", flow="oms.support", asks=0, sent_at=NOW - 900, error=None)
        put("om_s", "oc_qm", "好了，刷新一下", NOW - 900, sender="app", sid="cli")
        put("om_1", "oc_qm", "又拉不到了", NOW - 300)
        got = pending.pending(now=NOW)
        self.assertEqual((got[0]["reason"], got[0]["system"]), ("ongoing", "oms"))
        prompt = codexreply.build_prompt(got[0])
        self.assertIn("odo-test-systems/oms/odo/handbook.md", prompt)
        self.assertIn("--flow oms.reply", prompt)
        self.assertIn("这次多半跟 **OMS** 有关", prompt)
        self.assertIn("odo-test-systems/crm/odo/handbook.md", prompt, "别的系统的手册也列着，牵涉到就读（主人 12-02 第 3 节）")
        self.assertEqual(codexreply.thread_name(codexreply._thread_kind(got[0]), got[0]["name"]), "odo--回复--周木子", "私聊一人一条，不按系统分")

    def test_route_to_oms(self):
        store.set_meta("route:oc_qm", {"system": "oms"})
        put("om_1", "oc_qm", "怎么选物流", NOW - 300)
        got = pending.pending(now=NOW)
        self.assertEqual((got[0]["reason"], got[0]["system"]), ("oms", "oms"))

    def test_crm_unchanged(self):
        store.set_meta("route:oc_qm", {"system": "crm"})
        put("om_1", "oc_qm", "帮我查下 Chris 那单", NOW - 300)
        got = pending.pending(now=NOW)
        self.assertEqual(got[0]["reason"], "crm")
        prompt = codexreply.build_prompt(got[0])
        self.assertIn("codex/handbook.md", prompt)
        self.assertIn("odo-test-systems/crm/odo/handbook.md", prompt)
        self.assertEqual(codexreply._thread_kind(got[0]), "回复", "CRM 的老对话名不改")


def sent(mid, flow, t, asks=0):
    store.log_send(message_id=mid, chat_id="oc_qm", receive_id="oc_qm", receive_id_type="chat_id", msg_type="text",
                   content="{}", flow=flow, asks=asks, sent_at=t, error=None)
    put(mid, "oc_qm", "Odo 说的话", t, sender="app", sid="cli")


class TalkingSystemTest(unittest.TestCase):
    """平时归 OMS 的人在接 Odo 替 CRM 找他的事，按 CRM 办"""
    def setUp(self):
        SystemRoutingTest.setUp(self)
        self.prof.stop()
        self.prof = mock.patch.object(people, "profile", return_value={"open_id": "ou_qm", "name": "周木子", "tier": "guessed", "route": "oms"})
        self.prof.start()

    tearDown = SystemRoutingTest.tearDown

    def got(self):
        g = pending.pending(now=NOW)[0]
        return g["reason"], g["system"]

    def test_answers_crm_ask(self):
        sent("om_a", "crm.sample_ship.stock", NOW - 4 * 3600, asks=1)
        put("om_1", "oc_qm", "不能", NOW - 300)
        self.assertEqual(self.got(), ("answers", "crm"), "隔了 4 小时，但在答那条提问")

    def test_second_message_after_crm_ask(self):
        sent("om_a", "crm.sample_ship.stock", NOW - 900, asks=1)
        put("om_1", "oc_qm", "报SKU", NOW - 310)
        put("om_2", "oc_qm", "不能", NOW - 300)
        self.assertEqual(self.got(), ("ongoing", "crm"), "连发两条也算在接 CRM 的事")
        prompt = codexreply.build_prompt(pending.pending(now=NOW)[0])
        self.assertIn("odo-test-systems/crm/odo/handbook.md", prompt)
        self.assertIn("他平时是 OMS 的用户", prompt, "说的是 OMS 的事要能换回去")
        self.assertIn("odo-test-systems/oms/odo/handbook.md", prompt)

    def test_after_crm_reply_still_crm_and_after_oms_reply_back(self):
        sent("om_a", "crm.sample_ship.stock", NOW - 1500, asks=1)
        sent("om_b", "crm.reply", NOW - 900)
        put("om_1", "oc_qm", "不可以查记录？", NOW - 300)
        self.assertEqual(self.got(), ("ongoing", "crm"))
        sent("om_c", "oms.reply", NOW - 250)
        put("om_2", "oc_qm", "那物流呢", NOW - 100)
        self.assertEqual(self.got(), ("oms", "oms"), "Odo 换回 OMS 说话就跟着换回去")

    def test_old_crm_send_or_reply_only_stays_oms(self):
        sent("om_a", "crm.sample_stock", NOW - 3 * 3600)
        put("om_1", "oc_qm", "怎么选物流", NOW - 300)
        self.assertEqual(self.got(), ("oms", "oms"), "没在问他，又过了 2 小时")
        store.db().execute("DELETE FROM sends")
        sent("om_b", "crm.reply", NOW - 900)
        put("om_2", "oc_qm", "怎么选物流", NOW - 200)
        self.assertEqual(self.got(), ("oms", "oms"), "只有回话，没替 CRM 主动找过他")

    def test_quote_wins_and_choice_stays(self):
        sent("om_a", "crm.sample_stock", NOW - 5 * 3600)
        put("om_1", "oc_qm", "已调", NOW - 300)
        store.db().execute("UPDATE messages SET parent_id='om_a' WHERE message_id='om_1'")
        self.assertEqual(self.got(), ("ongoing", "crm"), "引用了那条")
        store.set_meta("route:oc_qm", {"system": "oms", "by": "choice"})
        sent("om_b", "crm.sample_stock", NOW - 280)
        put("om_2", "oc_qm", "怎么选物流", NOW - 100)
        self.assertEqual(self.got(), ("oms", "oms"), "他自己选的去向，不引用就不换")


class SystemJobsTest(unittest.TestCase):
    def test_jobs_from_system_repo_are_prefixed(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "odo", "jobs"))
            with open(os.path.join(d, "odo", "jobs", "quote-remind.md"), "w", encoding="utf-8") as f:
                f.write("---\nname: quote-remind\nschedule: once 2026-12-01 10:00\n---\n提醒")
            cfg = {"oms": {"label": "OMS", "repo": d, "handbook": "odo/handbook.md", "flow": "oms", "groups": []}}
            with mock.patch.object(systems, "all_systems", return_value=cfg):
                mine = [m for m, _ in codexreply.jobs() if m.get("system") == "oms"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["name"], "oms-quote-remind")
        self.assertTrue(mine[0]["ref"].endswith("odo/jobs/quote-remind.md") and os.path.isabs(mine[0]["ref"]))


if __name__ == "__main__":
    unittest.main()
