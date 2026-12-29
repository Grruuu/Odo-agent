"""授权卡片同一个人同一份权限只发一张（Codex 一口气读 5 份文档，发了 5 张卡）。

    python3 -m unittest tests.test_auth_card_once -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import store, userauth  # noqa: E402


class AuthCardOnceTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self._now = userauth._send_auth_card_now
        userauth._send_auth_card_now = lambda oid, *a: self.sent.append(oid) or f"om_{len(self.sent)}"
        for t in ("messages", "chats"):
            store.db().execute(f"DELETE FROM {t}")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'auth_card:%'")
        store.db().commit()

    def said(self, ago, mode="p2p", oid="ou_a"):
        """他 ago 秒前在私聊 / 群里说过一句话"""
        store.db().execute("INSERT OR REPLACE INTO chats(chat_id, source, chat_mode, added_at) VALUES(?,?,?,?)", (f"oc_{mode}", "test", mode, 0))
        store.db().execute("INSERT INTO messages(message_id, chat_id, sender_type, sender_id, create_time) VALUES(?,?,?,?,?)",
                           (f"om_said_{mode}_{ago}", f"oc_{mode}", "user", oid, (store.now() - ago) * 1000))
        store.db().commit()

    def age(self, seconds, oid="ou_a"):
        last = store.get_meta(f"auth_card:{oid}:")
        store.set_meta(f"auth_card:{oid}:", dict(last, at=store.now() - seconds))

    def tearDown(self):
        userauth._send_auth_card_now = self._now

    def agent(self, name):
        from unittest import mock
        p = mock.patch.dict(os.environ, {"ODO_HUB_AGENT": name})
        p.start()
        self.addCleanup(p.stop)

    def card(self, oid="ou_a", scope="docs"):
        return userauth.send_auth_card(oid, "需要你授权", ["x"], "Odo 是…", "t.flow", scope=scope)

    def test_five_reads_one_card(self):
        mids = [self.card() for _ in range(5)]
        self.assertEqual(self.sent, ["ou_a"])
        self.assertEqual(set(mids), {"om_1"})   # 后面几件都挂在第一张卡上

    def test_other_person_gets_own_card_other_scope_does_not(self):
        # 一张卡就把权限要全了，同一个人换个功能也不再发
        self.card("ou_a"), self.card("ou_b"), self.card("ou_a", scope="msg")
        self.assertEqual(self.sent, ["ou_a", "ou_b"])

    def test_after_gap_or_token_change_resend(self):
        self.card()
        store.set_meta("auth_card:ou_a:", {"at": store.now() - userauth.AUTH_CARD_GAP - 1, "message_id": "om_1"})
        self.card()
        self.assertEqual(len(self.sent), 2)
        userauth.drop_token("ou_a")   # 令牌失效：作废，下次缺权限重新发
        self.card()
        self.assertEqual(len(self.sent), 3)

    def test_unclicked_card_never_resent_unless_recalled(self):
        """主人 12-04：之前发过卡他都没点，再发也没用（原来 12 小时就重发，同事一天收一张）"""
        self.assertEqual(self.card(), "om_1")
        last = store.get_meta("auth_card:ou_a:")
        store.set_meta("auth_card:ou_a:", dict(last, at=store.now() - 3 * 86400))   # 三天前发的，他没点
        self.assertEqual(self.card(), "om_1")
        self.assertEqual(self.sent, ["ou_a"])
        store.log_send(message_id="om_1", chat_id="oc_a", msg_type="recall", flow="t.recall", asks=0)   # 撤回了：他点不到
        self.assertEqual(self.card(), "om_2")
        self.assertEqual(len(self.sent), 2)

    def test_old_card_resent_when_he_is_talking(self):
        """同事 22 天前的卡没点，这会儿找 Odo 填表，重发一张，别让她翻旧卡"""
        import contextlib, io
        self.agent("reply")
        self.card()
        self.said(300)
        self.assertEqual(self.card(), "om_1")          # 刚发的：不重发
        self.age(22 * 86400)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual([self.card() for _ in range(3)], ["om_2"] * 3)   # 旧卡重发一张，一口气读几份也只一张
        self.assertIn("别提旧的那张", err.getvalue())
        self.assertEqual(len(self.sent), 2)

    def test_old_card_kept_when_he_is_not_talking(self):
        """在办隔天重查这类，他没在说话：照旧不重发（主人 12-04）；在办、群里只算一小时内的"""
        self.agent("todo")
        self.card()
        self.age(3 * 86400)
        self.said(2 * 86400)
        self.said(7200)
        self.said(7200, "group")
        self.said(60, oid="ou_b")
        self.assertEqual(self.card(), "om_1")
        self.said(600, "group")
        self.assertEqual(self.card(), "om_2")

    def test_background_loop_never_resends(self):
        """relay_tick 每分钟替等授权的人重跑一次（等授权的在办）：没带会话类型，他正在说话也不自己补发"""
        self.card()
        self.age(22 * 86400)
        self.said(60)
        self.assertEqual(self.card(), "om_1")
        self.agent("reply")
        self.assertEqual(self.card(), "om_2")

    def test_handoff_resends_old_card(self):
        from unittest import mock
        self.card()
        self.age(3 * 86400)
        with mock.patch.dict(os.environ, {"ODO_HUB_AGENT": "handoff"}):
            self.assertEqual(self.card(), "om_2")

    def test_auth_card_command(self):
        """odo auth-card：旧卡一律重发，半天内的返回那张；授权过、没有等着点的卡就不发"""
        from unittest import mock
        ask = lambda oid="ou_a": userauth.resend_card(oid, "往多维表格里加行", "补两条记录")
        self.assertEqual(ask()["status"], "card_sent")
        again = ask()
        self.assertEqual((again["status"], again["message_id"]), ("card_pending", "om_1"))
        self.age(86400)
        self.assertEqual(ask()["message_id"], "om_2")
        with mock.patch.object(userauth, "valid_token", return_value="tok"):
            self.assertEqual(ask("ou_c")["status"], "authorized")
        self.age(86400)
        with mock.patch.dict(os.environ, {"ODO_HUB_AGENT": "job"}):
            with self.assertRaises(userauth.AuthCardSkipped):
                ask()
        self.assertEqual(len(self.sent), 2)

    def test_new_scope_after_last_card_resends(self):
        """点完授权半小时后又要新权限（往表里加行），上一张卡片没申请过它，要能再发一张"""
        store.set_meta("auth_card:ou_a:", {"at": store.now(), "message_id": "om_old", "scope": "base:record:read"})
        self.assertEqual(self.card(scope="base:record:create"), "om_1")
        self.assertEqual(self.card(scope="base:record:create"), "om_1")   # 新卡片已经申请全了：不再发
        self.assertEqual(self.sent, ["ou_a"])
        store.set_meta("auth_card:ou_a:", {"at": store.now(), "message_id": "om_legacy"})   # 改版前记下的（没写申请了什么）
        self.card()
        self.assertEqual(len(self.sent), 2)

    def test_full_scopes_grew_but_task_need_covered_no_resend(self):
        """FULL_SCOPES 后来加了导出权限，他只是读表，旧卡没点也不该再发一张"""
        from odo.config import FULL_SCOPES
        old = " ".join(sorted(set(FULL_SCOPES.split()) - {"docs:document:export"}))
        store.set_meta("auth_card:ou_a:", {"at": store.now() - 3 * 86400, "message_id": "om_old", "scope": old})
        self.assertEqual(self.card(scope="offline_access search:docs:read"), "om_old")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.card(scope="docs:document:export"), "om_1")   # 这件事真要新权限：才发
        self.assertEqual(self.sent, ["ou_a"])

    def test_job_session_sends_no_card(self):
        """定时巡查读同事的表，自动发了授权卡又被撤回：定时任务缺授权只跳过，不发卡"""
        from unittest import mock
        for env in ({"ODO_HUB_AGENT": "job"}, {"ODO_AGENT": "job"}):
            with mock.patch.dict(os.environ, env):
                with self.assertRaises(userauth.AuthCardSkipped):
                    self.card()
        self.assertEqual(self.sent, [])
        self.assertIsNone(store.get_meta("auth_card:ou_a:"))
        with mock.patch.dict(os.environ, {"ODO_HUB_AGENT": "reply"}):   # 对方找来的照常发
            self.assertEqual(self.card(), "om_1")


class OneCardAsksAllTest(unittest.TestCase):
    """真发卡片时一次把权限要全，正文补一句「以后都不用再点」"""
    def test_full_scopes_and_note(self):
        from odo.config import FULL_SCOPES
        got = {}
        orig = userauth.send_card, userauth.relay_enabled
        userauth.send_card = lambda oid, title, body, identity, flow=None, to_type=None: got.update(body=body) or {"message_id": "om_x"}
        userauth.relay_enabled = lambda oid: False
        store.db().execute("DELETE FROM meta WHERE key LIKE 'auth_card:%'")
        try:
            userauth.send_auth_card("ou_z", "需要你授权我查一下飞书文档", ["要找什么：星环"], "Odo", "t", scope="offline_access search:docs:read")
        finally:
            userauth.send_card, userauth.relay_enabled = orig
        url = next(b for b in got["body"] if isinstance(b, dict) and b.get("element_id") == "odo_auth")["behaviors"][0]["default_url"]
        from urllib.parse import parse_qs, urlparse
        self.assertEqual(set(parse_qs(urlparse(url).query)["scope"][0].split()), set(FULL_SCOPES.split()))
        self.assertTrue(any(userauth.ONE_CLICK_NOTE in x for x in got["body"] if isinstance(x, str)))


class TidyAuthLinesTest(unittest.TestCase):
    """不再一行一个「**改哪里**：」，为什么写灰字，按钮提示合成一行灰字"""

    def test_tidy(self):
        got = userauth._tidy_auth_lines([
            "**改哪里**：「表」 3 行，改 SKU\n**为什么改**：补资料",
            "授权后我先把每行要改成什么发给你看，你点了确认才会用你的身份改。在**电脑上**点下面的按钮授权就行",
            userauth.ONE_CLICK_NOTE])
        self.assertEqual(got[0], "「表」 3 行，改 SKU\n<font color='grey'>补资料</font>")
        self.assertEqual(got[1], "授权后我先把每行要改成什么发给你看，你点了确认才会用你的身份改")
        self.assertTrue(got[2].startswith("<font color='grey'>在电脑上点下面的按钮授权就行。这次一并授权好"))
        self.assertNotIn("**", "".join(got))
        only_why = userauth._tidy_auth_lines(["**为什么要授权**：每周一替你写库存"])
        self.assertEqual(only_why, ["每周一替你写库存"])

    def test_reason_tilde(self):
        """主人 12-14：理由里句中的「～」像打错字，换成逗号；行尾的去掉"""
        got = userauth._tidy_auth_lines(["**为什么要授权**：先查这批还剩多少～另外两款也一起核～"])
        self.assertEqual(got, ["先查这批还剩多少，另外两款也一起核"])


if __name__ == "__main__":
    unittest.main()


class FallbackLinkTest(unittest.TestCase):
    """卡片按钮有时点了没反应，卡片里要有一个普通文字链接兜底，和按钮是同一个链接"""

    def test_card_has_text_link_same_as_button(self):
        got = {}
        orig = userauth.send_card
        userauth.send_card = lambda oid, title, body, *a, **k: got.update(body=body) or {"message_id": "om_x"}
        try:
            userauth._send_auth_card_now("ou_fb", "需要你授权", ["x"], "Odo 是…", "t.flow", None, None)
        finally:
            userauth.send_card = orig
        btn = next(b for b in got["body"] if isinstance(b, dict) and b.get("element_id") == "odo_auth")
        url = btn["behaviors"][0]["default_url"]
        self.assertTrue(any(isinstance(b, str) and f"]({url})" in b for b in got["body"]))
