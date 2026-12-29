"""同事 OAuth 回调与令牌保活搬回 odo-hub。

    python3 -m unittest tests.test_hub_oauth -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest
from urllib.parse import parse_qs, urlparse

from odo import config as onboard, feishu, store, userauth  # noqa: E402
from odo.config import BITABLE_SCOPES  # noqa: E402

OWNER, HE, ZHOU = "ou_owner", "ou_he", "ou_zhou"
HUB_CALLBACK = "http://odo.example.com:18180/odo-oauth/callback"
RELAY = "http://crm.test/api/odo-auth/relay"


class Resp:
    def __init__(self, status, data):
        self.status_code, self.data, self.text = status, data, json.dumps(data)

    def json(self):
        return self.data


class FakeClient:
    def __init__(self):
        self.session = self
        self.posts, self.gets, self.sent = [], [], []

    def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append((url, json, headers))
        if url == RELAY:
            if json["openId"] == HE:
                return Resp(200, {"ok": True, "accessToken": "crm-he-tok", "scope": "base:record:read base:field:read base:record:update"})
            return Resp(404, {"message": "没有 CRM 账号"})
        if url == userauth.TOKEN_URL:
            gt = json.get("grant_type")
            if gt == "authorization_code":
                return Resp(200, {
                    "code": 0, "access_token": "hub-new-tok", "refresh_token": "hub-ref-1",
                    "expires_in": 7200, "refresh_token_expires_in": 604800,
                    "scope": onboard.FULL_SCOPES,
                })
            if gt == "refresh_token":
                return Resp(200, {
                    "code": 0, "access_token": f"refreshed-{json['refresh_token']}",
                    "refresh_token": f"next-{json['refresh_token']}",
                    "expires_in": 7200, "refresh_token_expires_in": 604800,
                })
        raise AssertionError(f"unexpected POST {url}")

    def request(self, method, url, headers=None, **kw):
        self.gets.append((method, url, headers))
        if url.endswith("/authen/v1/user_info"):
            return Resp(200, {"code": 0, "data": {"open_id": ZHOU, "name": "老周"}})
        raise AssertionError(f"unexpected {method} {url}")

    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append(json.loads(content))
        return {"message_id": f"om_{len(self.sent)}", "chat_id": "oc_x"}


class HubOAuthTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeClient()
        self._orig = (feishu._client, userauth.AUTH_RELAY, userauth.OAUTH_REDIRECT_URI)
        feishu._client = self.fake
        userauth.AUTH_RELAY = RELAY
        userauth.OAUTH_REDIRECT_URI = HUB_CALLBACK
        os.environ["FEISHU_OWNER_OPEN_ID"] = OWNER
        os.environ["FEISHU_APP_ID"] = "cli_odo"
        os.environ["FEISHU_APP_SECRET"] = "sec_odo"
        userauth._relayed.clear()
        userauth._relay_auth_url.clear()
        db = store.db()
        for t in ("user_tokens", "auth_states", "meta", "user_queries", "user_writes"):
            db.execute(f"DELETE FROM {t}")
        db.execute(
            "INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (OWNER, "owner-tok", "owner-ref", store.now() + 7200, store.now() + 604800, onboard.FULL_SCOPES, store.now()),
        )
        db.commit()

    def tearDown(self):
        feishu._client, userauth.AUTH_RELAY, userauth.OAUTH_REDIRECT_URI = self._orig

    def test_direct_oauth_card_uses_hub_callback_even_when_relay_404(self):
        mid = userauth.send_auth_card(ZHOU, "需要你授权", ["改表"], "Odo 是助手", "test.flow", scope=BITABLE_SCOPES)
        self.assertTrue(mid)
        card_json = json.dumps(self.fake.sent[-1], ensure_ascii=False)
        self.assertIn("odo-oauth%2Fcallback", card_json)
        self.assertIn("http://odo.example.com:18180/odo-oauth/go/", card_json)

        st = store.db().execute("SELECT * FROM auth_states WHERE open_id=?", (ZHOU,)).fetchone()
        self.assertIsNotNone(st)
        self.assertEqual(st["redirect_uri"], HUB_CALLBACK)
        self.assertEqual(st["scope"], onboard.FULL_SCOPES)

        code, loc = userauth.handle_go(st["state"])
        self.assertEqual(code, 302)
        q = parse_qs(urlparse(loc).query)
        self.assertEqual(q["redirect_uri"], [HUB_CALLBACK])
        self.assertEqual(q["state"], [st["state"]])

        status, html = userauth.handle_callback({"state": [st["state"]], "code": ["code_abc"]})
        self.assertEqual(status, 200)
        self.assertIn("授权好了", html)
        token_posts = [p for p in self.fake.posts if p[0] == userauth.TOKEN_URL]
        self.assertEqual(token_posts[-1][1]["redirect_uri"], HUB_CALLBACK)
        self.assertEqual(userauth.local_token(ZHOU), "hub-new-tok")

        # 授权后再次调用 token_for 走本地，不再打 CRM 中转
        before = len([p for p in self.fake.posts if p[0] == RELAY])
        self.assertEqual(userauth.token_for(ZHOU, extra=["mail"]), "hub-new-tok")
        self.assertEqual(len([p for p in self.fake.posts if p[0] == RELAY]), before)

        # 点成后再点同一张卡（不然同事会看到「授权链接失效了」）：短链照旧跳飞书，回调再授权一次也成功
        code2, loc2 = userauth.handle_go(st["state"])
        self.assertEqual(code2, 302)
        self.assertEqual(parse_qs(urlparse(loc2).query)["state"], [st["state"]])
        status2, html2 = userauth.handle_callback({"state": [st["state"]], "code": ["code_again"]})
        self.assertEqual(status2, 200)
        self.assertIn("授权好了", html2)

        # 别人拿到这张卡点进去，照旧不认
        self.fake.request = lambda m, u, headers=None, **kw: Resp(200, {"code": 0, "data": {"open_id": "ou_other", "name": "别人"}})
        self.fake.user = lambda open_id: {"open_id": open_id, "name": "老周"}
        status3, _ = userauth.handle_callback({"state": [st["state"]], "code": ["code_other"]})
        self.assertEqual(status3, 403)
        self.assertEqual(userauth.local_token(ZHOU), "hub-new-tok")

        # 过了 90 天才失效
        store.db().execute("UPDATE auth_states SET created_at=? WHERE state=?",
                           (store.now() - userauth.STATE_TTL - 10, st["state"]))
        store.db().commit()
        self.assertEqual(userauth.handle_go(st["state"])[0], 400)
        self.assertEqual(userauth.handle_callback({"state": [st["state"]], "code": ["c"]})[0], 400)

    def test_existing_relay_user_falls_back_seamlessly(self):
        # 小禾还没在 odo-hub 重新授权，自动兜底 CRM 中转且不重复发卡
        self.assertEqual(userauth.valid_token(HE), "crm-he-tok")
        self.assertIsNone(userauth.send_auth_card(HE, "需要你授权", ["改表"], "Odo 是助手", "test.flow", scope=BITABLE_SCOPES))
        self.assertEqual(self.fake.sent, [])

    def test_keepalive_refreshes_stale_tokens_and_preserves_scope(self):
        now = store.now()
        db = store.db()
        # 超过 20 小时未续期 -> 应当续期
        db.execute(
            "INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (ZHOU, "old-tok", "stale-ref", now + 1000, now + 400000, onboard.FULL_SCOPES, now - 25 * 3600),
        )
        # refresh_token 已过期 -> 跳过不报错
        db.execute(
            "INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("ou_expired", "old-exp", "exp-ref", now - 100, now - 10, "base:record:read", now - 48 * 3600),
        )
        db.commit()

        res = userauth.keepalive_tick(now=now)
        self.assertEqual(res["refreshed"], 1)
        self.assertEqual(res["failed"], [])
        row = db.execute("SELECT * FROM user_tokens WHERE open_id=?", (ZHOU,)).fetchone()
        self.assertEqual(row["access_token"], "refreshed-stale-ref")
        self.assertEqual(row["refresh_token"], "next-stale-ref")
        self.assertEqual(row["scope"], onboard.FULL_SCOPES, "飞书刷新未返回 scope 时应保留原 scope")


if __name__ == "__main__":
    unittest.main()
