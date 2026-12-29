"""本机是镜像（配了 ODO_HUB_URL）时不发授权卡：本机脚本直接 import odo.userauth 取同事令牌时，本机库里没有主人令牌，
不该从本机给主人发「主人令牌失效」卡，服务端的令牌其实一直有效。

    python3 -m unittest tests.test_mirror_auth -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import store, userauth  # noqa: E402

OWNER = "ou_owner_m"
MATE = "ou_mate_m"


class MirrorAuthTest(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FEISHU_OWNER_OPEN_ID", "ODO_HUB_URL", "ODO_HUB")}
        os.environ["FEISHU_OWNER_OPEN_ID"] = OWNER
        os.environ.pop("ODO_HUB", None)
        self._send, self._relay, self._fwd = userauth.send_card, userauth.AUTH_RELAY, userauth._forward_callback
        self.sent = []
        userauth.send_card = lambda oid, *a, **k: self.sent.append(oid) or {"message_id": f"om_{len(self.sent)}"}
        userauth.AUTH_RELAY = "http://relay.test/relay"
        userauth._relayed.clear()
        db = store.db()
        db.execute("DELETE FROM user_tokens")
        db.execute("DELETE FROM auth_states")
        db.execute("DELETE FROM meta WHERE key LIKE 'auth_card:%' OR key='owner_auth_alert'")
        db.commit()

    def tearDown(self):
        userauth.send_card, userauth.AUTH_RELAY, userauth._forward_callback = self._send, self._relay, self._fwd
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def mirror(self):
        os.environ["ODO_HUB_URL"] = "http://hub.test:8765"

    def states(self):
        return store.db().execute("SELECT COUNT(*) FROM auth_states").fetchone()[0]

    def test_mirror_without_owner_token_does_not_alert(self):
        # 正式端有主人令牌、本机没有：本机不发卡，也不记「发过」
        self.mirror()
        self.assertIsNone(userauth.valid_token(OWNER))
        self.assertIsNone(userauth.alert_owner_missing())
        self.assertEqual(self.sent, [])
        self.assertIsNone(store.get_meta("owner_auth_alert"))
        self.assertEqual(self.states(), 0)

    def test_mirror_relay_says_use_hub(self):
        # 本机脚本取同事令牌：报「走 python3 -m odo」，不说主人令牌失效、不发卡
        self.mirror()
        with self.assertRaises(userauth.OwnerAuthMissing) as cm:
            userauth.token_for(MATE, extra=["approval"])
        self.assertIn("本机是镜像", str(cm.exception))
        self.assertNotIn("已私聊", str(cm.exception))
        self.assertEqual(self.sent, [])

    def test_mirror_no_card_to_colleague(self):
        self.mirror()
        userauth.AUTH_RELAY = ""   # 不走中转，直接到发卡那一步
        with self.assertRaises(userauth.MirrorNoAuthCard):
            userauth.send_auth_card(MATE, "需要你授权", ["x"], "Odo", "t.flow", scope="docs")
        with self.assertRaises(userauth.MirrorNoAuthCard):
            userauth._send_auth_card_now(MATE, "需要你授权", ["x"], "Odo", "t.flow", None, None)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.states(), 0)
        self.assertIsNone(store.get_meta(f"auth_card:{MATE}:"))

    def test_hub_owner_missing_alerts_once(self):
        # 正式端主人令牌确实失效：只由正式端发一张（12 小时去重）
        os.environ.pop("ODO_HUB_URL", None)
        first = userauth.alert_owner_missing()
        second = userauth.alert_owner_missing()
        self.assertEqual(self.sent, [OWNER])
        self.assertEqual(first, second)

    def test_mirror_callback_still_forwards_to_hub(self):
        self.mirror()
        calls = []
        userauth._forward_callback = lambda params: calls.append(params) or (200, "ok")
        params = {"state": ["st_on_hub"], "code": ["c1"]}
        self.assertEqual(userauth.handle_callback(params), (200, "ok"))
        self.assertEqual(calls, [params])


if __name__ == "__main__":
    unittest.main()
