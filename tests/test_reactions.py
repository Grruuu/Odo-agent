"""答完收尾：对方把 Odo 的提问答完了，回 OK 表情、撤 Typing、不再回文字。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import atexit
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stdout

# store 只认第一次导入时的目录，和别的测试一起跑时大家共用这个库；
# 所以由建它的模块在进程退出时再删，不能测完本模块就删
if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)
os.environ["FEISHU_APP_ID"] = "cli_test"
os.environ["FEISHU_APP_SECRET"] = "secret_test"

from odo import feishu, reactions, store  # noqa: E402
from odo.__main__ import main  # noqa: E402
from odo import userauth as _ua  # noqa: E402

_ua.AUTH_RELAY = ""  # 本机 odo.env 配了服务端中转（~/.zshenv 会加载）；测试里关掉，别去调正式环境


class FakeFeishu:
    app_id = "cli_test"

    def __init__(self):
        self.on = {}      # message_id -> {reaction_id: emoji}
        self.n = 0

    def add_reaction(self, message_id, emoji_type):
        self.n += 1
        rid = f"r{self.n}"
        self.on.setdefault(message_id, {})[rid] = emoji_type
        return rid

    def remove_reaction(self, message_id, reaction_id):
        self.on.get(message_id, {}).pop(reaction_id, None)

    def emojis(self, message_id):
        return sorted(self.on.get(message_id, {}).values())


class ThinkingEmojiTest(unittest.TestCase):
    """处理中表情按情况随机换（主人 11-24）"""
    def setUp(self):
        self.fake = FakeFeishu()
        feishu._client = self.fake
        store.db().execute("DELETE FROM typing")

    def test_kind_by_text(self):
        self.assertEqual(reactions.thinking_kind("星环立项的 MRD 在哪"), "read")
        self.assertEqual(reactions.thinking_kind("帮我给 Chris 补寄电池"), "act")
        self.assertEqual(reactions.thinking_kind("XSDS26112400018 到哪了"), "check")
        self.assertEqual(reactions.thinking_kind("你觉得穿搭场景怎么样"), "think")
        self.assertEqual(reactions.thinking_kind("授权了宝贝"), "quick")

    def test_pick_from_pool_and_not_repeat_in_chat(self):
        for _ in range(20):
            self.assertIn(reactions.pick_thinking_emoji(text="到哪了"), reactions.THINKING_POOLS["check"])
        reactions.start("om_e1", "oc_e", emoji="THINKING")
        reactions.stop("om_e1")
        for _ in range(20):
            self.assertNotEqual(reactions.pick_thinking_emoji("oc_e", kind="think"), "THINKING", "同一会话不连着用同一个")

    def test_removes_the_emoji_it_put_on(self):
        reactions.start("om_e2", "oc_e", emoji="StatusReading")
        self.assertEqual(self.fake.emojis("om_e2"), ["StatusReading"])
        reactions.stop("om_e2")
        self.assertEqual(self.fake.emojis("om_e2"), [])
        self.assertNotIn("OnIt", reactions.THINKING_EMOJIS, "别和情绪表情「急」撞")
        perm = reactions.EMOTION_EMOJIS | set(reactions.ACK_POOL) | {reactions.DONE_EMOJI}
        self.assertTrue(reactions.THINKING_EMOJIS.isdisjoint(perm), "处理中表情和常驻表情不重叠")


class AckTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeFeishu()
        feishu._client = self.fake
        for t in ("typing", "emotions", "messages"):
            store.db().execute(f"DELETE FROM {t}")

    def test_typing_换成_ok(self):
        reactions.start("om_ack_1", "oc_1", flow="listener", emoji="Typing")
        self.assertEqual(self.fake.emojis("om_ack_1"), ["Typing"])
        got = reactions.ack("om_ack_1", "OK")
        self.assertIn(got, reactions.ACK_POOL, "指定了也在同组里换着用（主人 12-10）")
        self.assertEqual(self.fake.emojis("om_ack_1"), [got])
        self.assertEqual(reactions.active(), [])
        self.assertTrue(reactions.answered_by_emoji("om_ack_1"))

    def test_已有情绪表情就不再加_ok(self):
        reactions.start("om_ack_2", "oc_1")
        e = reactions.react_emotion("om_ack_2", "好的谢谢，找负责人吧")  # 带了正事，不算纯情绪
        self.assertIn(e, reactions.EMOTION_POOLS["谢"])
        self.assertFalse(reactions.answered_by_emoji("om_ack_2"))
        self.assertEqual(reactions.ack("om_ack_2"), e)
        self.assertEqual(self.fake.emojis("om_ack_2"), [e])
        self.assertTrue(reactions.answered_by_emoji("om_ack_2"))

    def test_没挂_typing_也能收尾_重复调用不重复加(self):
        first = reactions.ack("om_ack_3")
        self.assertIn(first, reactions.ACK_POOL)
        self.assertEqual(reactions.ack("om_ack_3"), first)
        self.assertEqual(self.fake.emojis("om_ack_3"), [first])

    def test_ack_默认轮换不连重复_且识情绪(self):
        for mid, txt in [("om_rot_1", "好的"), ("om_rot_2", "可以了"), ("om_rot_3", "好的谢谢！")]:
            store.db().execute(
                "INSERT INTO messages(message_id, chat_id, msg_type, content, sender_type, create_time) VALUES(?,?,?,?,?,?)",
                (mid, "oc_rot", "text", json.dumps({"text": txt}, ensure_ascii=False), "user", 1000),
            )
        e1 = reactions.ack("om_rot_1")
        self.assertIn(e1, reactions.ACK_POOL)
        e2 = reactions.ack("om_rot_2")
        self.assertIn(e2, reactions.ACK_POOL)
        self.assertNotEqual(e1, e2, "同一会话连续 ack 不连着贴同一个表情")
        e3 = reactions.ack("om_rot_3")
        self.assertIn(e3, reactions.EMOTION_POOLS["谢"], "消息里带道谢，ack 直接挑谢意表情")

    def test_加表情失败也撤_typing(self):
        reactions.start("om_ack_4", "oc_1")

        def boom(*_):
            raise feishu.FeishuError("添加表情", 231001, "emoji_type 不对")
        self.fake.add_reaction = boom
        with self.assertRaises(feishu.FeishuError):
            reactions.ack("om_ack_4", "NOPE")
        self.assertEqual(self.fake.emojis("om_ack_4"), [])
        self.assertEqual(reactions.active(), [])

    def test_命令行(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["ack", "om_ack_5", "--emoji", "OK"])
        self.assertIn(json.loads(buf.getvalue())["emoji"], reactions.ACK_POOL)
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            main(["ack", "om_ack_6"])
        self.assertIn(json.loads(buf2.getvalue())["emoji"], reactions.ACK_POOL)

    def test_办完回_done_撤_typing(self):
        reactions.start("om_done_1", "oc_1")
        got = reactions.done("om_done_1")
        self.assertIn(got, reactions.FAMILIES["done"])
        self.assertEqual(self.fake.emojis("om_done_1"), [got])
        self.assertEqual(reactions.active(), [])
        self.assertTrue(reactions.answered_by_emoji("om_done_1"))
        r = store.db().execute("SELECT rule FROM emotions WHERE message_id='om_done_1'").fetchone()
        self.assertEqual(r[0], "done")
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["done", "om_done_2"])
        self.assertIn(json.loads(buf.getvalue())["emoji"], reactions.FAMILIES["done"])
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            main(["done", "om_done_3", "--emoji", "PARTY"])
        self.assertIn(json.loads(buf2.getvalue())["emoji"], reactions.FAMILIES["news"], "好消息那组：撒花 / 欢呼 / 鼓掌")


class LearnedFamilyTest(unittest.TestCase):
    """表情跟同事学、按组换着用。"""

    def setUp(self):
        from odo import emojipick
        self.ep = emojipick
        emojipick._cache.clear()
        self.fake = FakeFeishu()
        feishu._client = self.fake
        for t in ("emotions", "messages", "msg_reactions", "sends"):
            store.db().execute(f"DELETE FROM {t}")

    def test_双手合十不再出现(self):
        for _ in range(40):
            self.assertNotEqual(self.ep.vary("THANKS"), "THANKS")
            self.assertIn(self.ep.vary("THANKS"), self.ep.FAMILIES["thanks"])
            out = self.ep.vary_text("好嘞，谢谢你指路 :THANKS:")
            self.assertNotIn(":THANKS:", out)
        self.assertEqual(self.ep.vary_text("10:30:00 :XYZ: 原样"), "10:30:00 :XYZ: 原样")
        self.assertEqual(self.ep.vary("ROCKET_NOPE"), "ROCKET_NOPE", "不在组里的原样")

    def test_停用的不在组里_贴也换掉(self):
        from odo import emotion
        used = {e for fam in self.ep.FAMILIES.values() for e in fam}
        self.assertFalse(used & set(emotion.BANNED))
        self.assertFalse(used - emotion.TYPES, "组里的都得是飞书认的")
        self.assertFalse(self.ep.FACES - emotion.TYPES)
        self.assertNotIn("Coffee", used)
        reactions.react("om_ban", "FISTBUMP")
        self.assertEqual(self.fake.emojis("om_ban"), ["GoGoGo"])

    def test_肯定和报到单独成组(self):
        """Yes 是「对」，+1 是「查完报到」，都不跟别的换；+1 以前归在「收到」组，写了会变成了解、OK。"""
        store.db().execute("INSERT INTO messages(message_id, chat_id, msg_type, content, sender_type, create_time) VALUES('om_y0','oc_y','text','{}','user',1)")
        for e in ("Yes", "JIAYI"):
            store.db().execute("INSERT INTO sends(chat_id, msg_type, content, sent_at) VALUES(?,?,?,?)",
                               ("oc_y", "post", json.dumps({"zh_cn": {"content": [[{"tag": "emotion", "emoji_type": e}]]}}), 100))
        for e in ("Yes", "JIAYI"):
            for _ in range(20):
                self.assertEqual(self.ep.vary(e, chat_id="oc_y"), e, "刚用过也不换成别的")
            self.assertNotIn(e, reactions.ACK_POOL, "没指定时不会自己冒出来")
            reactions.react(f"om_{e}", e)
            self.assertEqual(self.fake.emojis(f"om_{e}"), [e])

    def test_黄豆脸多挑(self):
        import random
        rng = random.Random(7)
        for fam in ("thanks", "got", "news"):
            got = [self.ep.pick(fam, rng=rng) for _ in range(600)]
            faces = [e for e in self.ep.FAMILIES[fam] if e in self.ep.FACES]
            share = sum(e in self.ep.FACES for e in got) / 600
            self.assertGreater(share, len(faces) / len(self.ep.FAMILIES[fam]) + 0.1, fam)

    def test_避开这个会话最近用过的(self):
        store.db().execute("INSERT INTO messages(message_id, chat_id, msg_type, content, sender_type, create_time) VALUES('om_f1','oc_f','text','{}','user',1)")
        for i, e in enumerate(["LOVE", "HEART"]):
            store.db().execute("INSERT INTO sends(chat_id, msg_type, content, sent_at) VALUES(?,?,?,?)",
                               ("oc_f", "post", json.dumps({"zh_cn": {"content": [[{"tag": "emotion", "emoji_type": e}]]}}), 100 + i))
        for _ in range(30):
            self.assertIn(self.ep.pick("thanks", chat_id="oc_f"), {"YouAreTheBest", "ThanksFace", "ThanksHoldingBoard", "SaluteFace"})

    def test_对方常贴的更常用(self):
        import random
        for i in range(30):
            store.db().execute("INSERT INTO msg_reactions(message_id, emoji_type, operator_type, operator_id, action_time) VALUES(?,?,?,?,?)",
                               (f"om_r{i}", "LGTM", "user", "ou_lf", i))
        rng = random.Random(7)
        got = [self.ep.pick("got", person="ou_lf", rng=rng) for _ in range(300)]
        self.assertGreater(got.count("LGTM"), 300 / len(self.ep.FAMILIES["got"]) * 1.5)

    def test_富文本里的表情也认(self):
        from odo import emotion
        from odo.reactions import emotion_for
        table = {"FACEPALM": "捂脸", "BLACKFACE": "新月脸"}   # 表情名表（static/feishu-emoji.js）不一定随仓库带着，这里自己给
        with mock.patch.object(emotion, "_NAMES", table):
            self.assertEqual(emotion_for("又进不去了:FACEPALM:")[1], "尴尬")
            self.assertEqual(emotion_for(":Lark_Emoji_BlackFace_0:")[1], "新月脸")
        self.assertEqual(emotion_for("[看]")[1], "看")
        self.assertEqual(emotion_for("帮忙看下谢谢[送你小红花]")[1], "谢")
        self.assertEqual(emotion_for("[泪奔]")[1], "安慰")

    def test_处理中和常驻表情不重叠(self):
        perm = {e for fam in self.ep.FAMILIES.values() for e in fam} - {"OneSecond"}   # 稍等只用在正文
        self.assertTrue(reactions.THINKING_EMOJIS.isdisjoint(perm), reactions.THINKING_EMOJIS & perm)

    def test_发消息时换掉双手合十(self):
        from odo import send
        sent = []
        with mock.patch.object(send, "send_message", lambda to, kind, content, **kw: sent.append(content) or {}), \
             mock.patch.object(send, "first_contact", lambda *_: False):
            send.send_note("oc_g", "好嘞，谢谢你帮忙确认 :THANKS:", "t.test", at=None)
        body = json.dumps(sent[0], ensure_ascii=False)
        self.assertNotIn("THANKS\"", body)
        self.assertTrue(any(e in body for e in self.ep.FAMILIES["thanks"]))


if __name__ == "__main__":
    unittest.main()


class EmotionDelayTest(unittest.TestCase):
    """主人 11-25：自动情绪表情别 1 秒就贴上"""
    def setUp(self):
        self.fake = FakeFeishu()
        feishu._client = self.fake
        store.db().execute("DELETE FROM emotions")

    def test_delay_between_5_and_40(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ODO_REACT_DELAY", None)
            ds = {reactions.react_delay(f"om_{i}") for i in range(50)}
            os.environ["ODO_REACT_DELAY"] = "0"
        self.assertTrue(all(5 <= d <= 40 for d in ds))
        self.assertGreater(len(ds), 5)

    def test_recorded_now_posted_later(self):
        threads = []
        with mock.patch.object(reactions.threading, "Thread", side_effect=lambda target, args, daemon: threads.append((target, args)) or mock.Mock()):
            got = reactions.react_emotion("om_haha", "哈哈哈哈哈谢谢", delay=12)
        self.assertIn(got, reactions.EMOTION_POOLS["笑"])
        self.assertEqual(self.fake.emojis("om_haha"), [])           # 还没贴
        self.assertTrue(reactions.answered_by_emoji("om_haha"))      # 但流程已经知道用表情回过了，不会再回文字
        target, args = threads[0]
        self.assertEqual(args[2], 12)
        with mock.patch.object(reactions.time, "sleep") as sl:
            target(*args)
        sl.assert_called_once_with(12)
        self.assertEqual(self.fake.emojis("om_haha"), [got])


class SilentClaimTest(unittest.TestCase):
    """只认领不挂表情"""
    def setUp(self):
        self.fake = FakeFeishu()
        feishu._client = self.fake
        store.db().execute("DELETE FROM typing")

    def test_silent_claims_without_emoji_and_blocks_others(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"ODO_OWNER": "codex"}):
            self.assertIsNone(reactions.start("om_s1", "oc_s", silent=True))
        self.assertEqual(self.fake.emojis("om_s1"), [], "对方看不到表情")
        row = store.db().execute("SELECT owner, emoji, stopped_at FROM typing WHERE message_id='om_s1'").fetchone()
        self.assertEqual((row[0], row[1], row[2]), ("codex", None, None))
        with mock.patch.dict(os.environ, {"ODO_OWNER": "claude-x"}), self.assertRaises(reactions.Claimed):
            reactions.start("om_s1", "oc_s")
        self.assertTrue(reactions.stop("om_s1"))

    def test_same_owner_can_show_emoji_later(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"ODO_OWNER": "codex"}):
            reactions.start("om_s2", "oc_s", silent=True)
            self.assertTrue(reactions.start("om_s2", "oc_s", emoji="StatusReading"))
            self.assertIsNone(reactions.start("om_s2", "oc_s", emoji="GLANCE"), "已经亮过就不再挂")
        self.assertEqual(self.fake.emojis("om_s2"), ["StatusReading"])
        reactions.stop("om_s2")
        self.assertEqual(self.fake.emojis("om_s2"), [])


class FeishuStickerEmotionTest(unittest.TestCase):
    """飞书表情在文本里是「[赞]」：只回一个 [赞] 也要认出来、算纯情绪。"""

    def test_bracket_stickers(self):
        from odo.reactions import emotion_for, is_pure_emotion
        for text, emoji in [("@_user_1 [赞]", "YouAreTheBest"), ("[鼓掌][鼓掌]", "YouAreTheBest"),
                            ("[比心]", "LOVE"), ("[大笑]", "LAUGH"), ("[抱拳]", "LOVE"),
                            ("[加油][奋斗]", "GoGoGo")]:
            self.assertEqual(emotion_for(text)[0], emoji, text)
            self.assertTrue(is_pure_emotion(text), text)

    def test_not_overmatched(self):
        from odo.reactions import emotion_for, is_pure_emotion
        self.assertIsNone(emotion_for("[OK]"), "OK 跟「好的」一样不挂")
        self.assertIsNone(emotion_for("[赞赏]"))
        self.assertFalse(is_pure_emotion("[赞] 那运单号发我一下"), "带了正事的照常回")
        self.assertIsNone(emotion_for("Bath, U.K. BA2 3QS"), "英国邮编 3QS 不应命中 3q")
        self.assertIsNone(emotion_for("单号 UJP3Q12345"), "单号里的 3Q 不应命中 3q")
        self.assertIsNone(emotion_for("https://a.com/hhh123"), "URL 里连续 h 不应命中 hhh")
        self.assertEqual(emotion_for("3q!")[1], "谢")
        self.assertEqual(emotion_for("thx so much")[1], "谢")

    def test_new_rules_and_non_pure(self):
        from odo.reactions import emotion_for, is_pure_emotion
        self.assertEqual(emotion_for("终于搞定了！"), ("PARTY", "好消息"))
        self.assertEqual(emotion_for("[撒花]"), ("PARTY", "好消息"))
        self.assertEqual(emotion_for("小禾还没回[泣不成声]"), ("HUG", "安慰"))
        self.assertEqual(emotion_for("[捂脸]"), ("FACEPALM", "尴尬"), "捂脸跟同事学：回尴尬那组")
        # 急 / 好消息 / 安慰 永远不算纯情绪，避免漏接业务进展或安抚
        self.assertFalse(is_pure_emotion("加急"))
        self.assertFalse(is_pure_emotion("签收了"))
        self.assertFalse(is_pure_emotion("搞定了"))
        self.assertFalse(is_pure_emotion("[捂脸]"))

    def test_emotion_pool_rotates_in_chat(self):
        fake = FakeFeishu()
        feishu._client = fake
        for t in ("emotions", "messages"):
            store.db().execute(f"DELETE FROM {t}")
        for mid in ("om_p1", "om_p2"):
            store.db().execute(
                "INSERT INTO messages(message_id, chat_id, msg_type, content, sender_type, create_time) VALUES(?,?,?,?,?,?)",
                (mid, "oc_pool", "text", json.dumps({"text": "哈哈哈"}), "user", 1000),
            )
        e1 = reactions.react_emotion("om_p1", "哈哈哈", chat_id="oc_pool")
        e2 = reactions.react_emotion("om_p2", "哈哈哈", chat_id="oc_pool")
        self.assertIn(e1, reactions.EMOTION_POOLS["笑"])
        self.assertIn(e2, reactions.EMOTION_POOLS["笑"])
        self.assertNotEqual(e1, e2, "同一会话两次大笑轮换 LAUGH / LOL")

    def test_listener_auto_emotion_without_typing(self):
        """长连接只挂情绪表情，不挂 Typing（自动挂 Typing 12-10 删了）。"""
        from odo import listener
        called = []
        with mock.patch.dict(os.environ, {"ODO_AUTO_EMOTION": "1"}):
            with mock.patch.object(listener.threading, "Thread",
                                   side_effect=lambda target, args, daemon: called.append((target.__name__, args)) or mock.Mock()):
                listener.respond({
                    "message_id": "om_l1", "chat_id": "oc_l1", "msg_type": "text",
                    "create_time": 1000, "sender": {"sender_type": "user"},
                    "body": {"content": json.dumps({"text": "哈哈太好了"}, ensure_ascii=False)},
                }, "p2p")
        self.assertEqual([c[0] for c in called], ["_emotion"])
        self.assertEqual(called[0][1], ("om_l1", "哈哈太好了", "oc_l1"))

        # 群里没 @Odo 不触发；app 自己发的不触发
        called.clear()
        store.set_meta("bot", {"open_id": "ou_bot"})
        with mock.patch.dict(os.environ, {"ODO_AUTO_EMOTION": "1"}):
            with mock.patch.object(listener.threading, "Thread",
                                   side_effect=lambda target, args, daemon: called.append((target.__name__, args)) or mock.Mock()):
                listener.respond({
                    "message_id": "om_l2", "chat_id": "oc_g1", "msg_type": "text",
                    "create_time": 1000, "sender": {"sender_type": "user"}, "mentions": [],
                    "body": {"content": json.dumps({"text": "哈哈"}, ensure_ascii=False)},
                }, "group")
                listener.respond({
                    "message_id": "om_l3", "chat_id": "oc_l1", "msg_type": "text",
                    "create_time": 1000, "sender": {"sender_type": "app"},
                    "body": {"content": json.dumps({"text": "哈哈"}, ensure_ascii=False)},
                }, "p2p")
        self.assertEqual(called, [])
