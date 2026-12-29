"""群里别的轮刚 @ 过同一个人、他还没回：先拦一次、给它看（send.find_same_ask，主人 12-07）。

12-07 项目群：私聊代回和在办两轮 11 秒内各 @ 研发问了一遍，措辞不同，相似度拦不住。
不发网络请求，飞书客户端用假的。人名、单号都是编的。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import itertools
import json
import os
import time
import unittest
from unittest import mock

from odo import people, runs, send, store  # noqa: E402

_ids = itertools.count(1)
GRP, ENG = "oc_grp_prod", "ou_eng"


def put(mid, cid, text, t, sid):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": "user"},
                          "body": {"content": json.dumps({"text": text})}})


class FakeClient:
    def __init__(self):
        self.sent = []

    def send_message(self, to, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append((to, content))
        return {"message_id": f"om_s{next(_ids)}", "chat_id": to}

    def reply_message(self, quote, msg_type, content, uuid=None):
        self.sent.append((quote, content))
        return {"message_id": f"om_s{next(_ids)}", "chat_id": GRP}


def at(text):
    return f'<at user_id="{ENG}"></at> {text}'


class SameAskGuardTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "typing", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        self.now = int(time.time())
        store.register_chat(GRP, "event", "group", None)
        self.fake = FakeClient()
        patches = [mock.patch.object(send, "client", return_value=self.fake),
                   mock.patch("odo.reactions.after_send", lambda *a, **k: None),
                   mock.patch.dict(os.environ, {"ODO_OWNER": "codex",
                                                "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}),
                   mock.patch.object(people, "profile", return_value=None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        send.guard_repeats(True)
        self.addCleanup(send.guard_repeats, False)

    def as_run(self, run):
        return mock.patch.dict(os.environ, {"ODO_RUN": run})

    def first(self):
        with self.as_run("r_a"):
            send.send_note(GRP, at("X30 新旧两版的云台底座，螺纹和锁扣结构有改吗？"), "t")
        self.assertEqual(len(self.fake.sent), 1)

    def test_other_run_same_person_blocks_once(self):
        self.first()
        with self.as_run("r_b"):
            with self.assertRaises(send.SameAskSend) as e:
                send.send_note(GRP, at("帮同事问下，X30 旧版和新版底座的锁扣、螺纹各变了什么？"), "t")
            self.assertIn("锁扣", str(e.exception))
            self.assertEqual(len(self.fake.sent), 1)
            # 看过了、确定是另一件事：再发放行
            send.send_note(GRP, at("另外 M8 快装板的样品什么时候能到？"), "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_same_run_followup_not_blocked(self):
        self.first()
        with self.as_run("r_a"):
            send.send_note(GRP, at("补充一下：主要想知道能不能对外说"), "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_after_person_replied_not_blocked(self):
        self.first()
        put("om_r1", GRP, "螺纹没改，锁扣换了材料", self.now + 5, ENG)
        with self.as_run("r_b"):
            send.send_note(GRP, at("收到，那锁扣换成什么材料了？"), "t")
        self.assertEqual(len(self.fake.sent), 2)

    def test_different_person_or_no_at_not_blocked(self):
        self.first()
        with self.as_run("r_b"):
            send.send_note(GRP, '<at user_id="ou_other"></at> 这周的样品寄出了吗？', "t")
            send.send_note(GRP, "大家好，这周样品清单已经更新在表里了", "t")
        self.assertEqual(len(self.fake.sent), 3)

    def test_p2p_and_manual_not_blocked(self):
        store.register_chat("oc_p2p", "event", "p2p", ENG)
        with self.as_run("r_a"):
            send.send_note("oc_p2p", at("X30 底座有改吗？想确认一下"), "t")
        with self.as_run("r_b"):
            send.send_note("oc_p2p", at("X30 底座结构这两版有差别吗？"), "t")
        with self.as_run("r_a"):
            send.send_note(GRP, at("X30 新旧两版的云台底座，螺纹和锁扣结构有改吗？"), "t")
        with self.as_run(""):
            send.send_note(GRP, at("手动再问一次 X30 底座锁扣和螺纹的改动"), "t")
        self.assertEqual(len(self.fake.sent), 4)


if __name__ == "__main__":
    unittest.main()


class SameReplyGuardTest(SameAskGuardTest):
    """群里一题两答（同一句 @，群聊那轮和转交那轮各回了一条）"""
    def setUp(self):
        super().setUp()
        put("om_ask1", GRP, "odo有要补充的吗", self.now - 60, "ou_xiaohe")

    def test_other_run_replied_same_message_blocks_once(self):
        with self.as_run("r_group"):
            send.send_note(GRP, "盘点时可以分开记官号有没有归到公司、系统能不能读到数", "t", reply_to="om_ask1")
        with self.as_run("r_handoff"):
            with self.assertRaises(send.SameReplySend) as e:
                send.send_note(GRP, "建议先请各区负责人进群，各区报一下主页和广告户，我来汇总", "t", reply_to="om_ask1")
            self.assertIn("盘点时", str(e.exception))
            self.assertEqual(len(self.fake.sent), 1)
            send.send_note(GRP, "再补一句：公司组合至少留两位管理员", "t", reply_to="om_ask1")   # 看过了、真有新东西：放行
        self.assertEqual(len(self.fake.sent), 2)

    def test_other_message_not_blocked(self):
        put("om_other_ask", GRP, "那广告户呢", self.now - 30, "ou_xiaohe")
        with self.as_run("r_group"):
            send.send_note(GRP, "盘点时可以分开记官号有没有归到公司", "t", reply_to="om_ask1")
            send.send_note(GRP, "广告户能共享权限的先不迁", "t", reply_to="om_other_ask")
        self.assertEqual(len(self.fake.sent), 2)

    def test_same_run_second_text_to_same_message_blocked(self):
        """同一轮回同一条，先发口径、又发「明细拆好啦」：第二条文字要合进第一条"""
        with self.as_run("r_group"):
            send.send_note(GRP, "盘点时可以分开记官号有没有归到公司", "t", reply_to="om_ask1")
            with self.assertRaises(send.OwnReplySend) as e:
                send.send_note(GRP, "法国号先开只读", "t", reply_to="om_ask1")
            self.assertIn("edit-note om_s", str(e.exception))
            with self.assertRaises(send.OwnReplySend):                    # 再发一次也不放行
                send.send_note(GRP, "法国号先开只读", "t", reply_to="om_ask1")
            send.send_message(GRP, "interactive", {"elements": []}, None, "t", reply_to="om_ask1")   # 卡片照发
        self.assertEqual(len(self.fake.sent), 2)

    def test_same_run_p2p_or_recalled_not_blocked(self):
        store.register_chat("oc_p2p_dora", "event", "p2p", "ou_xiaohe")
        put("om_p2p_ask", "oc_p2p_dora", "在吗", self.now - 30, "ou_xiaohe")
        with self.as_run("r_group"):
            send.send_note("oc_p2p_dora", "在的", "t", reply_to="om_p2p_ask")
            send.send_note("oc_p2p_dora", "你说", "t", reply_to="om_p2p_ask")
            first = send.send_note(GRP, "盘点时可以分开记官号有没有归到公司", "t", reply_to="om_ask1")
            store.db().execute("UPDATE messages SET deleted=1 WHERE message_id=?", (first["message_id"],))
            if not store.db().execute("SELECT 1 FROM messages WHERE message_id=?", (first["message_id"],)).fetchone():
                put(first["message_id"], GRP, "盘点时可以分开记官号有没有归到公司", self.now, "ou_odo")
                store.db().execute("UPDATE messages SET deleted=1 WHERE message_id=?", (first["message_id"],))
            send.send_note(GRP, "撤回后重发一条", "t", reply_to="om_ask1")
        self.assertEqual(len(self.fake.sent), 4)


class P2PSameReplyGuardTest(SameAskGuardTest):
    """私聊一题两答（在办那轮和回他的那轮十几秒里各回了他同一条一遍）"""
    P2P, PEER = "oc_p2p_wl", "ou_wl"

    def setUp(self):
        super().setUp()
        store.register_chat(self.P2P, "event", "p2p", self.PEER)
        self.fake.reply_message = lambda quote, msg_type, content, uuid=None: (
            self.fake.sent.append((quote, content)) or {"message_id": f"om_s{next(_ids)}", "chat_id": self.P2P})
        put("om_wl_ask", self.P2P, "你刚刚不是找了那个同事改么", self.now - 60, self.PEER)

    def test_other_run_replied_same_message_blocks_once(self):
        with self.as_run("r_todo"):
            send.send_note(self.P2P, "找过产品负责人老周，他还没回，我把那条撤回了", "t", reply_to="om_wl_ask")
        with self.as_run("r_reply"):
            with self.assertRaises(send.SameReplySend) as e:
                send.send_note(self.P2P, "对，找过老周，他还没回，我撤回啦", "t", reply_to="om_wl_ask")
            self.assertIn("老周", str(e.exception))
            self.assertEqual(len(self.fake.sent), 1)
            send.send_note(self.P2P, "另外 B12 那票明天出库", "t", reply_to="om_wl_ask")   # 看过了、真有新东西：放行
        self.assertEqual(len(self.fake.sent), 2)

    def test_open_id_and_no_reply_to_also_blocked(self):
        with self.as_run("r_todo"):
            send.send_note(self.P2P, "找过产品负责人老周，他还没回", "t")
        with self.as_run("r_reply"):
            with self.assertRaises(send.SameReplySend):
                send.send_note(self.PEER, "老周还没回，我先撤回了", "t", to_type="open_id")
        self.assertEqual(len(self.fake.sent), 1)

    def test_one_run_quotes_other_does_not_also_blocked(self):
        """一轮没带 --reply-to、另一轮带了：照样拦（Antigravity 12-16 复核 2a572dc）"""
        with self.as_run("r_todo"):
            send.send_note(self.P2P, "找过产品负责人老周，他还没回", "t")
        with self.as_run("r_reply"):
            with self.assertRaises(send.SameReplySend):
                send.send_note(self.P2P, "对，老周还没回，我撤回啦", "t", reply_to="om_wl_ask")
        self.assertEqual(len(self.fake.sent), 1)

    def test_two_runs_quote_his_two_adjacent_messages_blocked(self):
        """他连发两条，两轮各引用一条：也是一题两答"""
        put("om_wl_ask2", self.P2P, "因为这个我改不了", self.now - 50, self.PEER)
        with self.as_run("r_todo"):
            send.send_note(self.P2P, "明白，材质不用你改了", "t", reply_to="om_wl_ask2")
        with self.as_run("r_reply"):
            with self.assertRaises(send.SameReplySend):
                send.send_note(self.P2P, "找过老周，他还没回", "t", reply_to="om_wl_ask")
        self.assertEqual(len(self.fake.sent), 1)

    def test_after_person_spoke_again_or_same_run_not_blocked(self):
        with self.as_run("r_todo"):
            send.send_note(self.P2P, "找过产品负责人老周，他还没回", "t")
            send.send_note(self.P2P, "我再催一下", "t")
        put("om_wl_more", self.P2P, "我这边没有系统权限改", self.now + 5, self.PEER)
        with self.as_run("r_reply"):
            send.send_note(self.P2P, "好的，那我找有权限的同事", "t", reply_to="om_wl_more")
        self.assertEqual(len(self.fake.sent), 3)

    def _said_before(self, mid, text, ago):
        store.upsert_message({"message_id": mid, "chat_id": self.P2P, "msg_type": "text", "create_time": (self.now - ago) * 1000,
                              "update_time": (self.now - ago) * 1000, "sender": {"id": "cli", "sender_type": "app"},
                              "body": {"content": json.dumps({"text": text})}})

    def test_other_runs_quoting_older_business_do_not_block(self):
        """问有没有原本横版的图，之后两轮各引用更早的消息说了别的事，图应当一次就发得出去"""
        self._said_before("om_odo_old", "两票单子的进展", 5000)
        self._said_before("om_odo_mid", "地图对上啦", 4000)
        put("om_old_ask", self.P2P, "视频素材在哪", self.now - 3600, self.PEER)
        self._said_before("om_odo_last", "重挑了 8 张横图", 90)
        with self.as_run("r_todo"):
            send.send_note(self.P2P, "材质那边还没回，我继续盯着", "t", reply_to="om_odo_old")
        with self.as_run("r_handoff"):
            send.send_note(self.P2P, "视频换成点开就能看的链接啦", "t", reply_to="om_old_ask")
        with self.as_run("r_reply"):
            send.send_note(self.P2P, "有，这四张原本就是横的", "t", reply_to="om_wl_ask")
        self.assertEqual(len(self.fake.sent), 3)

    def test_quoting_odo_last_words_or_unknown_still_blocks(self):
        """引用 Odo 刚说的那句，或引用的那条库里查不到：可能就是在答他，照样先给它看"""
        self._said_before("om_odo_last", "重挑了 8 张横图", 90)
        for i, quote in enumerate(("om_odo_last", "om_not_in_db")):
            with self.as_run(f"r_todo{i}"):
                store.log_send(message_id=f"om_hit{i}", chat_id=self.P2P, receive_id=self.P2P, receive_id_type="chat_id", msg_type="text",
                               content=json.dumps({"text": f"有横版的，第 {i} 批"}), flow="t", asks=0, sent_at=self.now, error=None,
                               reply_to=quote, run_id=f"r_todo{i}")
            with self.as_run(f"r_reply{i}"):
                with self.assertRaises(send.SameReplySend):
                    send.send_note(self.P2P, f"找到原图{i}", "t", reply_to="om_wl_ask")

    def test_several_hits_shown_at_once_then_released(self):
        """几条都要给它看的一次列全，再发一次就放行，不会换一条再拦"""
        with self.as_run("r_a"):
            send.send_note(self.P2P, "材质那边还没回，我继续盯着", "t")
        with self.as_run("r_b"):
            with self.assertRaises(send.SameReplySend):
                send.send_note(self.P2P, "视频换成点开就能看的链接啦", "t")
            send.send_note(self.P2P, "视频换成点开就能看的链接啦", "t")
        with self.as_run("r_reply"):
            with self.assertRaises(send.SameReplySend) as e:
                send.send_note(self.P2P, "有，这四张原本就是横的", "t", reply_to="om_wl_ask")
            self.assertIn("材质那边", str(e.exception))
            self.assertIn("视频换成", str(e.exception))
            self.assertIn("别停手", str(e.exception))
            send.send_note(self.P2P, "有，这四张原本就是横的", "t", reply_to="om_wl_ask")
        self.assertEqual(len(self.fake.sent), 3)

    def test_owner_chat_not_blocked(self):
        store.register_chat("oc_owner", "event", "p2p", "ou_owner")
        put("om_owner_ask", "oc_owner", "进展怎样", self.now - 60, "ou_owner")
        with self.as_run("r_a"):
            send.send_note("oc_owner", "老周那票还在等", "t")
        with self.as_run("r_b"):
            send.send_note("oc_owner", "小唐那边已回", "t")
        self.assertEqual(len(self.fake.sent), 2)
