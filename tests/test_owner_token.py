"""主人令牌续期与中转报错分流（12-02：三条 bitable-read 并发续主人的令牌，后来的进程续失败把令牌删了，
所有走 CRM 中转的同事一起断；bitable-update 取令牌抛错后卡在 pending）。

    python3 -m unittest tests.test_owner_token -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import store, userauth, userbitable  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402

OWNER = "ou_owner_t"
MATE = "ou_mate_t"


def put_token(oid, expires_in, refresh="r1"):
    now = store.now()
    store.db().execute(
        "INSERT OR REPLACE INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at)"
        " VALUES(?,?,?,?,?,?,?)", (oid, "a_old", refresh, now + expires_in, now + 86400, "x", now - 7200))
    store.db().commit()


def has_token(oid):
    return bool(store.db().execute("SELECT 1 FROM user_tokens WHERE open_id=?", (oid,)).fetchone())


class OwnerTokenTest(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("FEISHU_OWNER_OPEN_ID",)}
        os.environ["FEISHU_OWNER_OPEN_ID"] = OWNER
        self._req, self._now, self._relay = userauth._token_request, userauth._send_auth_card_now, userauth.AUTH_RELAY
        self.sent = []
        userauth._send_auth_card_now = lambda oid, *a: self.sent.append(oid) or f"om_{len(self.sent)}"
        userauth.AUTH_RELAY = "http://relay.test/relay"
        userauth._relayed.clear()
        store.db().execute("DELETE FROM user_tokens")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'auth_card:%' OR key='owner_auth_alert'")
        store.db().commit()

    def tearDown(self):
        userauth._token_request, userauth._send_auth_card_now, userauth.AUTH_RELAY = self._req, self._now, self._relay
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_used_refresh_by_other_process_keeps_token(self):
        # 别的进程刚用掉 refresh_token 并存好了新令牌：这边续失败要用它的，不能删
        put_token(OWNER, -10, refresh="r1")
        stale = store.db().execute("SELECT * FROM user_tokens WHERE open_id=?", (OWNER,)).fetchone()

        def other_won(body, step):
            userauth._save_token(OWNER, {"access_token": "a_new", "refresh_token": "r2", "expires_in": 7200,
                                         "refresh_token_expires_in": 86400, "scope": "x"})
            raise FeishuError(step, 20073, "refresh token has been used")
        userauth._token_request = other_won
        self.assertEqual(userauth._refresh_row(stale), "a_new")
        self.assertTrue(has_token(OWNER))

    def test_transient_failure_does_not_drop(self):
        put_token(OWNER, -10)

        def flaky(body, step):
            raise FeishuError(step, 500, "server busy")
        userauth._token_request = flaky
        self.assertIsNone(userauth.local_token(OWNER))
        self.assertTrue(has_token(OWNER))

    def test_dead_refresh_drops(self):
        put_token(OWNER, -10)

        def dead(body, step):
            raise FeishuError(step, 20064, "revoked")
        userauth._token_request = dead
        self.assertIsNone(userauth.local_token(OWNER))
        self.assertFalse(has_token(OWNER))

    def test_refresh_once_then_reuse(self):
        put_token(OWNER, -10)
        calls = []

        def ok(body, step):
            calls.append(body["refresh_token"])
            return {"access_token": "a_new", "refresh_token": "r2", "expires_in": 7200, "refresh_token_expires_in": 86400}
        userauth._token_request = ok
        self.assertEqual([userauth.local_token(OWNER) for _ in range(3)], ["a_new"] * 3)
        self.assertEqual(calls, ["r1"])

    def test_owner_missing_is_own_error_and_alerts_owner_once(self):
        with self.assertRaises(userauth.OwnerAuthMissing) as cm:
            userauth.valid_token(MATE)
        self.assertIn("不是他没授权", str(cm.exception))
        with self.assertRaises(userauth.OwnerAuthMissing):
            userauth.valid_token(MATE)
        self.assertEqual(self.sent, [OWNER])   # 只私聊主人一张，不给同事发卡

    def test_owner_missing_no_card_to_colleague(self):
        with self.assertRaises(userauth.OwnerAuthMissing):
            userauth.send_auth_card(MATE, "需要你授权", ["x"], "Odo", "t.flow", scope="docs")
        self.assertNotIn(MATE, self.sent)

    def test_bitable_update_fails_not_stuck_pending(self):
        now = store.now()
        cur = store.db().execute(
            """INSERT INTO user_writes(open_id, app_token, table_id, updates, reason, flow, requested_by, identity,
               settle, status, created_at) VALUES(?,?,?,?,?,?,?,?,?, 'pending', ?)""",
            (MATE, "app_t", "tbl_t", json.dumps([{"record_id": "rec1", "fields": {"a": "b"}}]), "r", "t.flow",
             MATE, "Odo", 0, now))
        store.db().commit()
        userbitable._run(cur.lastrowid)
        row = store.db().execute("SELECT status, error FROM user_writes WHERE id=?", (cur.lastrowid,)).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("不是他没授权", row["error"])


if __name__ == "__main__":
    unittest.main()
