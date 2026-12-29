"""同事的用户授权走 CRM（服务端）中转（同事点本机发的授权卡片，打开是 127.0.0.1 refused）。

    python3 -m unittest tests.test_relay -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import unittest

os.environ.setdefault("ODO_DATA_DIR", tempfile.mkdtemp(prefix="odo-test-relay-"))
os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import feishu, store, userauth  # noqa: E402
from odo.config import BITABLE_SCOPES  # noqa: E402

OWNER, HE, NEW = "ou_owner", "ou_he", "ou_new"
GUEST, MISSED = "ou_guest", "ou_missed"   # 外部企业的人（飞书认不出）；认得出、中转那次没认出来
RELAY = "http://crm.test/api/odo-auth/relay"


class Resp:
    def __init__(self, status, data):
        self.status_code, self.data, self.text = status, data, json.dumps(data)

    def json(self):
        return self.data


class FakeClient:
    def __init__(self):
        self.session = self
        self.relay_calls, self.sent = [], []

    def post(self, url, json=None, headers=None, timeout=None):
        assert url == RELAY
        self.relay_calls.append((json, headers))
        assert headers["Authorization"] == "Bearer owner-token"
        if json["openId"] in (GUEST, MISSED):
            return Resp(404, {"message": "这位同事还没有在 CRM 授权机器人用他的身份改飞书表，而且飞书上认不出他是谁（open_id 不是这个应用下的）"})
        if json["openId"] == HE:
            return Resp(200, {"ok": True, "accessToken": "he-token", "scope": "base:record:read base:field:read base:record:update", "feishuName": "小禾", "authorizeUrl": "https://accounts.feishu.cn/authorize?state=he"})
        return Resp(409, {"message": "这位同事还没有在 CRM 授权", "authorizeUrl": "https://accounts.feishu.cn/authorize?state=1"})

    def get(self, path, step, **params):
        if path == f"/contact/v3/users/{GUEST}":
            raise feishu.FeishuError(step, 41050, "no user authority error")
        return {"user": {"name": "x"}}

    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append(json.loads(content))
        return {"message_id": f"om_{len(self.sent)}", "chat_id": "oc_x"}


class RelayTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeClient()
        self._client, self._relay = feishu._client, userauth.AUTH_RELAY
        feishu._client = self.fake   # 和 test_userbitable 同一个做法：所有 client() 都拿到假客户端
        userauth.AUTH_RELAY = RELAY
        os.environ["FEISHU_OWNER_OPEN_ID"] = OWNER
        userauth._relayed.clear(); userauth._relay_auth_url.clear()
        db = store.db()
        db.execute("DELETE FROM user_tokens")
        db.execute("INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
                   "VALUES(?,?,?,?,?,?,?)", (OWNER, "owner-token", "r", store.now() + 7200, store.now() + 86400, "base:record:update", store.now()))
        db.commit()

    def tearDown(self):
        userauth.AUTH_RELAY = self._relay
        feishu._client = self._client

    def test_同事的令牌从_CRM_取_本机不存(self):
        self.assertEqual(userauth.valid_token(HE), "he-token")
        self.assertIn("base:record:update", userauth.token_scopes(HE))
        self.assertIsNone(store.db().execute("SELECT 1 FROM user_tokens WHERE open_id=?", (HE,)).fetchone())
        userauth.valid_token(HE)
        self.assertEqual(len(self.fake.relay_calls), 1)  # 10 分钟内用缓存

    def test_主人自己仍走本机令牌(self):
        self.assertEqual(userauth.valid_token(OWNER), "owner-token")
        self.assertEqual(self.fake.relay_calls, [])

    def test_没授权的同事_卡片按钮用_CRM_的授权链接(self):
        self.assertIsNone(userauth.valid_token(NEW))
        userauth.send_auth_card(NEW, "需要你授权", ["改表"], "Odo 是服务社媒运营的 AI 助手", "test", scope=BITABLE_SCOPES)
        card = json.dumps(self.fake.sent[-1], ensure_ascii=False)
        self.assertIn("accounts.feishu.cn/authorize?state=1", card)
        self.assertNotIn("127.0.0.1", card)

    def test_已经在_CRM_授权过_不再发卡片(self):
        self.assertIsNone(userauth.send_auth_card(HE, "需要你授权", ["改表"], "x", "test", scope=BITABLE_SCOPES))
        self.assertEqual(self.fake.sent, [])

    def test_同事在_CRM_授权完_下一轮接着跑他等着授权的写表(self):
        db = store.db()
        db.execute("DELETE FROM user_writes")
        cols = [r[1] for r in db.execute("PRAGMA table_info(user_writes)")]
        row = {c: None for c in cols if c != "id"}
        row.update({"open_id": HE, "status": "waiting_auth", "created_at": store.now()})
        row = {k: v for k, v in row.items() if v is not None or k in ("open_id", "status")}
        db.execute(f"INSERT INTO user_writes({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
        db.commit()
        resumed = []
        self.assertEqual(userauth.relay_tick(resume=resumed.append), [HE])
        self.assertEqual(resumed, [HE])

    def test_只授过写表的同事要查消息_发_CRM_的授权卡片(self):
        userauth.send_auth_card(HE, "需要你授权 Odo 查一下飞书消息", ["查消息"], "x", "test")
        card = json.dumps(self.fake.sent[-1], ensure_ascii=False)
        self.assertIn("authorize?state=he", card)
        self.assertNotIn("127.0.0.1", card)

    def test_轮询按权限分开接着跑_缺查消息权限的查询不跑(self):
        db = store.db()
        for t in ("user_writes", "user_queries"):
            db.execute(f"DELETE FROM {t}")
            cols = [r[1] for r in db.execute(f"PRAGMA table_info({t})")]
            row = {"open_id": HE, "status": "waiting_auth", "created_at": store.now()}
            row = {k: v for k, v in row.items() if k in cols}
            db.execute(f"INSERT INTO {t}({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
        db.commit()
        from odo import userbitable
        calls = []
        orig_q, orig_w = userauth.resume, userbitable.resume
        userauth.resume = lambda oid: calls.append(("query", oid))
        userbitable.resume = lambda oid: calls.append(("write", oid))
        try:
            self.assertEqual(userauth.relay_tick(), [HE])
        finally:
            userauth.resume, userbitable.resume = orig_q, orig_w
        self.assertEqual(calls, [("write", HE)])

    def test_飞书认不出的人_不发授权卡_说清为什么(self):
        """外部群里别的企业的人，中转回 404；直连授权开着也不发卡，他点不成"""
        orig = userauth.colleague_redirect_uri
        userauth.colleague_redirect_uri = lambda: "https://odo.test/oauth/callback"
        try:
            self.assertIsNone(userauth.valid_token(GUEST))
            with self.assertRaises(userauth.AuthImpossible) as cm:
                userauth.send_auth_card(GUEST, "需要你授权", ["读表"], "x", "test")
            self.assertIn("别借别人的权限", cm.exception.msg)
            with self.assertRaises(userauth.AuthImpossible):
                userauth.token_for(GUEST, extra=["approval"])
        finally:
            userauth.colleague_redirect_uri = orig
        self.assertEqual(self.fake.sent, [])

    def test_认得出的人_中转回_404_照旧报原错(self):
        with self.assertRaises(feishu.FeishuError) as cm:
            userauth.valid_token(MISSED)
        self.assertNotIsInstance(cm.exception, userauth.AuthImpossible)
        self.assertEqual(cm.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
