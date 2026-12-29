"""跟说英文的同事说英文（主人 12-04：海外同事用英文问，招呼和授权卡不能是中文）。

    python3 -m unittest tests.test_lang -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import atexit
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)

from odo import frontdesk, identity, people, store, style, userauth  # noqa: E402

NOW = 1_800_000_000


def said(open_id, *texts):
    for i, t in enumerate(texts):
        store.db().execute("INSERT INTO messages(message_id, chat_id, msg_type, create_time, sender_type, sender_id, content) VALUES(?,?,?,?,?,?,?)",
                           (f"om_{open_id}_{i}", "oc_l", "text", (NOW + i) * 1000, "user", open_id, json.dumps({"text": t})))
    store.db().commit()


def pf(country=None, manual=None):
    return {"open_id": "ou_l", "manual": manual or {}, "directory": {"country": country} if country else {}}


class LangTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM messages")
        store.db().execute("DELETE FROM sends")
        store.db().execute("DELETE FROM meta")
        store.db().commit()
        people._db().execute("DELETE FROM people")

    def test_country_abroad_is_english(self):
        # 海外同事：通讯录国家 ID，第一句只说了「hi Odo」，招呼时还看不出语言
        self.assertEqual(people.lang("ou_l", ["hi Odo"], pf("ID")), "en")
        self.assertEqual(people.lang("ou_l", ["hi Odo"], pf("CN")), "zh")

    def test_short_english_alone_is_not_enough(self):
        # 国内同事也会打「hi」「ok」：通讯录没国家时，一句短英文不算
        self.assertEqual(people.lang("ou_l", ["hi"], pf()), "zh")
        said("ou_l", "can you help me find creators in Indonesia", "thanks, please check Instagram too")
        self.assertEqual(people.lang("ou_l", [], pf()), "en")

    def test_any_chinese_wins_over_country(self):
        said("ou_l", "帮我查一下样品")
        self.assertEqual(people.lang("ou_l", [], pf("ID")), "zh")

    def test_manual_wins(self):
        self.assertEqual(people.lang("ou_l", ["你好"], pf(manual={"lang": "en"})), "en")
        self.assertEqual(people.lang("ou_l", [], pf("ID", manual={"lang": "zh"})), "zh")

    def test_frontdesk_greets_in_english(self):
        p = {"open_id": "ou_l", "name": "L", "tier": "unknown", "route": "", "systems": [], "contacted": [], "function": None,
             "manual": {}, "directory": {"country": "ID"}, "groups": {}}
        notes = []
        item = {"message_id": "om_hi", "chat_id": "oc_l", "msg_type": "text", "create_time": NOW * 1000,
                "body": {"content": json.dumps({"text": "hi Odo"})}, "sender": {"sender_type": "user", "id": "ou_l"}}
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner"}), \
                mock.patch("odo.workhours.reply_due", return_value=(0, "now")), \
                mock.patch.object(people, "identify", return_value=p), \
                mock.patch("odo.send.send_note", side_effect=lambda to, text, **k: notes.append((to, text)) or {"message_id": "om_n"}):
            frontdesk.handle(item, "ou_l", NOW)
        self.assertEqual(notes[0], ("oc_l", identity.HELLO_EN))

    def test_off_hours_notice_in_english(self):
        t = 1_796_400_000   # 2026-12-04 23:20 北京时间之后的某个下班时间
        en = frontdesk.notice_text(t * 1000, "om_a", "en")
        self.assertIn("Beijing time", en)
        self.assertNotRegex(en, r"[一-鿿]")

    def test_auth_card_in_english_keeps_english_reason(self):
        title, body = userauth._en_auth_card("需要你授权我查一下飞书文档", [
            "**要查什么**：指定的飞书表格\n**为什么查**：Check Indonesian creator roster for existing contacts",
            "授权后我用你的身份搜云文档、知识库和表格，你没权限的我也看不到，结果只发给你。在**电脑上**点下面的按钮，飞书页面里点同意就行",
            userauth.ONE_CLICK_NOTE])
        self.assertEqual(title, "I need your authorization to search Feishu docs")
        text = "\n".join(body)
        self.assertIn("Check Indonesian creator roster", text)
        self.assertNotRegex(title + text, r"[一-鿿]")

    def test_auth_card_sender_switches_by_lang(self):
        cards = []
        with mock.patch.object(userauth, "_lang", return_value="en"), \
                mock.patch.object(userauth, "direct_oauth_enabled", return_value=False), \
                mock.patch.object(userauth, "relay_enabled", return_value=False), \
                mock.patch.object(userauth, "authorize_url", return_value="https://x/auth"), \
                mock.patch.object(userauth, "send_card", side_effect=lambda to, title, body, *a, **k: cards.append((title, body)) or {"message_id": "om_c"}):
            userauth._send_auth_card_now("ou_l", "需要你授权我查一下飞书消息", ["**为什么查**：找博主"], "Odo", "f", None, None)
        title, body = cards[0]
        self.assertIn("search your Feishu messages", title)
        self.assertEqual(body[-2]["text"]["content"], "Authorize")
        self.assertIn("Open it in your browser", body[-1])


    def test_style_counts_english_by_words(self):
        # 两句、30 来个词的英文段落，翻成中文也就五十多字，不该当成一百多字拦下
        ok = ("I've started looking for Indonesian beauty creators on TikTok! I searched for lampu ring and review lampu "
              "and I'm still checking which creators would be a good fit for our ring light.")
        self.assertEqual(style.check(ok), [])
        self.assertTrue(style.check(" ".join(["word"] * 45)))
        # 中文照旧按字数
        self.assertTrue(style.check("我" * 61))


if __name__ == "__main__":
    unittest.main()
