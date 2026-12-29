"""正文里的飞书自带表情（odo/emotion.py、send.build_post）：不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import json
import unittest

from odo import emotion, send
from odo.userauth import _text


class EmotionTest(unittest.TestCase):
    def test_unicode_becomes_feishu_code(self):
        self.assertEqual(emotion.to_codes("翻完啦😤 好的👍🏻 收到🙏️"), "翻完啦:PROUD: 好的:DarkThumbsup: 收到:ThanksFace:")
        self.assertEqual(emotion.to_codes("捂脸🤦‍♀️"), "捂脸:FACEPALM:")
        # 天气云朵是 Odo 的状态标记、对不上的 emoji 都不动
        self.assertEqual(emotion.to_codes("办完了🌤️ 🦄"), "办完了🌤️ 🦄")

    def test_停用的手势表情都换掉(self):
        """双手合十、抱拳、比心、鼓掌、肌肉、碰拳这类停用。正文怎么写都出不去。"""
        out = emotion.to_codes("🙏💪👏🤝🫰👊🫡 " + "".join(f":{k}:" for k in emotion.BANNED))
        self.assertFalse(set(emotion.codes_in(out)) & set(emotion.BANNED), out)
        for k, v in emotion.BANNED.items():
            self.assertIn(v, emotion.TYPES, k)
            self.assertNotIn(v, emotion.BANNED)
        self.assertFalse(set(emotion.UNICODE.values()) & set(emotion.BANNED))
        post = json.dumps(send.build_post("辛苦啦 :SALUTE:"), ensure_ascii=False)
        self.assertIn('"ThanksFace"', post)
        self.assertNotIn("SALUTE", post)
        card = json.dumps(send.build_card("谢啦 :THANKS:", ["辛苦 :SALUTE:", "---"], None), ensure_ascii=False)
        self.assertFalse(set(emotion.codes_in(card)) & set(emotion.BANNED), card)

    def test_赞只用深色的(self):
        """黄色的 👍 不用了。"""
        self.assertEqual(emotion.to_codes("记下啦 :THUMBSUP: 好的 👍 收到 :LightThumbsup:"),
                         "记下啦 :DarkThumbsup: 好的 :DarkThumbsup: 收到 :DarkThumbsup:")
        self.assertEqual(emotion.to_codes("好的 :DarkThumbsup:"), "好的 :DarkThumbsup:")

    def test_only_known_names(self):
        self.assertTrue(emotion.has("好 :DONE:"))
        self.assertFalse(emotion.has("时间 10:30:00 状态:ok: :NOTANEMOJI:"))
        self.assertEqual(emotion.split("a:SMILE:b:XX:"), [("text", "a"), ("emotion", "SMILE"), ("text", "b:XX:")])

    def test_post_line_with_emoji_becomes_elements(self):
        post = send.build_post("翻完啦～每条都点进去看过了😤 过万赞的只有 **1** 条\n\n1. 王一土｜2.1 万赞\nhttps://www.douyin.com/video/1")
        rows = post["zh_cn"]["content"]
        first = rows[0]
        self.assertNotIn("md", [e["tag"] for e in first])
        self.assertIn({"tag": "emotion", "emoji_type": "PROUD"}, first)
        self.assertIn({"tag": "text", "text": "1", "style": ["bold"]}, first)
        # 不带表情的段落照旧走 md（链接、列表样式都保留）
        self.assertEqual(rows[2], [{"tag": "md", "text": "1. 王一土｜2.1 万赞\nhttps://www.douyin.com/video/1"}])
        self.assertIn(":PROUD:", _text("post", json.dumps(post)))

    def test_mixed_paragraph_and_at_link(self):
        post = send.build_post("办好啦 :DONE:\n- 甲\n- 乙", at="ou_x")
        rows = post["zh_cn"]["content"]
        self.assertEqual(rows[0][0], {"tag": "at", "user_id": "ou_x"})
        self.assertIn({"tag": "emotion", "emoji_type": "DONE"}, rows[0])
        self.assertEqual(rows[1], [{"tag": "md", "text": "- 甲\n- 乙"}])

        row = emotion.post_line("- 看 [这个表](https://a.cn/x) 👍 ~~旧的~~")
        self.assertEqual(row[0], {"tag": "text", "text": "• 看 "})
        self.assertIn({"tag": "a", "text": "这个表", "href": "https://a.cn/x"}, row)
        self.assertIn({"tag": "emotion", "emoji_type": "DarkThumbsup"}, row)
        self.assertIn({"tag": "text", "text": "旧的", "style": ["lineThrough"]}, row)

    def test_no_emoji_post_unchanged(self):
        post = send.build_post("**美2** 先清\n- 第一")
        self.assertEqual(post["zh_cn"]["content"], [[{"tag": "md", "text": "**美2** 先清\n- 第一"}]])

    def test_card_gets_codes(self):
        c = send.build_note("搞定🎉 <font color='red'>注意</font>", "替小禾问")
        self.assertEqual(c["body"]["elements"][0]["content"], "搞定:PARTY: <font color='red'>注意</font>")


class UsageTest(unittest.TestCase):
    """emoji-usage：同事怎么用表情，给每周学说话任务用"""

    def setUp(self):
        import datetime
        import os
        from unittest import mock
        from odo import people, store
        for t in ("sends", "messages", "chats", "msg_reactions"):
            store.db().execute(f"DELETE FROM {t}")
        self.env = mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner"})
        self.env.start()
        bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now = datetime.datetime(2026, 12, 1, 20, 0, tzinfo=bj)
        t = int(datetime.datetime(2026, 12, 1, 10, 0, tzinfo=bj).timestamp())
        store.upsert_user("ou_yu", name="张小雨")
        store.register_chat("oc_g", "group_list", "group")
        post = {"title": "", "content": [[{"tag": "text", "text": "填一下 A-E 列"}, {"tag": "emotion", "emoji_type": "SALUTE"}]]}

        def msg(mid, mtype, content, sid, sender="user"):
            store.upsert_message({"message_id": mid, "chat_id": "oc_g", "msg_type": mtype, "create_time": t * 1000,
                                  "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                                  "body": {"content": json.dumps(content, ensure_ascii=False)}})
        msg("om_p", "post", post, "ou_yu")
        msg("om_t", "text", {"text": "哈哈哈[笑哭] 见[图片]"}, "ou_owner")
        msg("om_odo", "text", {"text": "办好啦"}, "cli_odo", sender="app")
        c = store.db()
        c.execute("INSERT INTO msg_reactions VALUES ('om_odo','DarkThumbsup','user','ou_owner',?,0)", (t * 1000 + 5,))
        c.execute("INSERT INTO msg_reactions VALUES ('om_p','Typing','user','ou_yu',?,0)", (t * 1000 + 5,))
        c.execute("INSERT INTO msg_reactions VALUES ('om_p','DONE','app','cli_odo',?,0)", (t * 1000 + 5,))
        store.log_send(message_id="om_odo", chat_id="oc_g", receive_id="oc_g", receive_id_type="chat_id", msg_type="post",
                       content=json.dumps(send.build_post("搞定 :DONE:")), flow="t", sent_at=t, error=None)

    def tearDown(self):
        self.env.stop()

    def test_usage(self):
        from odo import emojiusage
        r = emojiusage.usage(now=self.now)
        by = {e["emoji_type"]: e for e in r["emojis"]}
        self.assertEqual(set(by), {"SALUTE", "[笑哭]", "DarkThumbsup"}, "Typing、[图片] 不算；Odo 自己点的不算")
        self.assertEqual(by["SALUTE"]["examples"][0]["text"], "填一下 A-E 列:SALUTE:")
        self.assertEqual(by["SALUTE"]["people"], ["张小雨"])
        self.assertFalse(by["[笑哭]"]["usable"])
        self.assertEqual(by["DarkThumbsup"]["examples"][0]["on"], "Odo")
        self.assertEqual(by["DarkThumbsup"]["people"], ["主人"])
        self.assertEqual(r["odo"], {"inline": {"DONE": 1}, "reaction": {"DONE": 1}})



class StyleEmojiTest(unittest.TestCase):
    def test_codes_count_as_emoji(self):
        from odo import style
        self.assertFalse([x for x in style.check("两张表都改好了 :DONE:") if "表情" in x])
        self.assertTrue([x for x in style.check("改好了 :DONE: 谢谢 :THANKS:") if "表情" in x])
        self.assertFalse([x for x in style.check("时间 10:30:45 :NOTANEMOJI:") if "表情" in x])

if __name__ == "__main__":
    unittest.main()
