"""机器人最近几次是怎么笑的（send.last_laughs）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest

from odo import send, store, style


class LastLaughsTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM sends")
        store.db().commit()

    def say(self, i, text, msg_type="post", **kw):
        content = {"zh_cn": {"content": [[{"tag": "md", "text": text}]]}} if msg_type == "post" else {"text": text}
        store.log_send(message_id=kw.pop("mid", f"om_{i}"), chat_id=f"oc_{i}", receive_id=f"oc_{i}", receive_id_type="chat_id",
                       msg_type=msg_type, content=json.dumps(content, ensure_ascii=False), **kw)

    def test_新的在前_不分会话(self):
        self.say(1, "哈哈，早呀")
        self.say(2, "K12 发出啦～")
        self.say(3, "嘿嘿嘿这单我早就盯上了", msg_type="text")
        self.say(4, "被你发现了哈哈哈哈哈")
        self.assertEqual(send.last_laughs(3), ["哈哈哈哈哈", "嘿嘿嘿", "哈哈"])
        self.assertEqual(send.last_laughs(1), ["哈哈哈哈哈"])

    def test_最近几次接夸的梗(self):
        self.say(1, "嘿嘿，谢谢夸奖，小云又飘高了两米～")
        self.say(2, "Odo 先飘去查一下～")   # 去查东西，不是接夸
        self.say(3, "低调低调，今天就先厉害到这儿～")
        self.assertEqual(send.last_praise(3), [["低调低调"], ["飘高了", "谢谢夸奖"]])
        self.assertIn("又是「飘高了」", style.praise_repeat("被你一夸，小云又往上飘了三米", send.last_praise(3)))
        self.assertIsNone(style.praise_repeat("收下啦，今天充电完成", send.last_praise(3)))
        self.assertIsNone(style.praise_repeat("K12 今天发出", send.last_praise(3)))
        for x in ("这盏灯充满电能用 3 小时", "表我先存着，等你定了再传", "Odo 飘到仓库问问，大概要两天"):
            self.assertEqual(style.praise_lines(x), [], x)   # 说产品、说事的不算接夸

    def test_没发出去的_太久以前的不算(self):
        self.say(1, "哈哈，早呀", sent_at=store.now() - 20 * 86400)
        self.say(2, "哈哈哈哈", error="超时")
        self.say(3, "哈哈哈", flow="odo.reply.edit")
        self.assertEqual(send.last_laughs(3), [])


if __name__ == "__main__":
    unittest.main()
