"""密码卡（secretcard.py 自带的 account、token）：存得进、取得出、不漏进消息和日志。不发网络请求。

    python3 -m unittest tests.test_secretcard -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import unittest
from unittest import mock

from odo import doctor, secretcard, send, store, vault  # noqa: E402

KEY = {"ODO_VAULT_KEY": "k" * 40}
PW = "p@ss 字 1"


class SecretCardTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta")
        store.db().commit()
        self.cards, self.notes = [], []
        for p in (mock.patch.dict(os.environ, KEY), mock.patch.object(send, "first_contact", return_value=False),
                  mock.patch.object(send, "send_message", side_effect=self._send),
                  mock.patch.object(send, "send_note", side_effect=lambda to, text, **k: self.notes.append((to, text))),
                  mock.patch.object(secretcard, "_update", side_effect=lambda mid, card: self.cards.append(card)),
                  mock.patch("odo.people.owner_open_id", return_value="ou_owner")):
            p.start()
            self.addCleanup(p.stop)
        for k in ("ODO_AGENT", "ODO_RUN", "ODO_OWNER"):
            os.environ.pop(k, None)

    def _send(self, to, kind, card, **k):
        self.cards.append(card)
        return {"message_id": f"om_{len(self.cards)}"}

    def _fill(self, mid, who="ou_a", **form):
        return secretcard.handle_action({"action": {"form_value": form}}, mid, who, run_async=False)

    def test_account_saved_and_owner_told(self):
        mid = secretcard.send_card("ou_a", "account", name=" 官网 后台 ")["message_id"]
        self.assertIn("「官网 后台」", json.dumps(self.cards[0], ensure_ascii=False))
        r = self._fill(mid, account="ops", secret=PW)
        self.assertEqual(r["toast"]["type"], "info")
        self.assertEqual(json.loads(vault.get("account:官网 后台")), {"account": "ops", "password": PW}, "密码里的空格原样留着")
        last = json.dumps(self.cards[-1], ensure_ascii=False)
        self.assertIn("已存好", last)
        self.assertIn("还没试过", last, "没登录过就别说成能用")
        self.assertEqual(self.notes[0][0], "ou_owner")
        self.assertIn("官网 后台", self.notes[0][1])
        everything = json.dumps([self.cards, self.notes], ensure_ascii=False) + "".join(
            r[0] for r in store.db().execute("SELECT value FROM meta"))
        self.assertNotIn(PW, everything, "密码不出现在卡片、消息、库里")

    def test_token_and_names(self):
        for n in ("甲接口", "乙接口"):
            mid = secretcard.send_card("ou_a", "token", name=n)["message_id"]
            self._fill(mid, secret=f" tok-{n} \n")
        self.assertEqual(vault.get("token:甲接口"), "tok-甲接口")
        st = secretcard.status("token")
        self.assertEqual({x["name"] for x in st["saved"]}, {"甲接口", "乙接口"})
        self.assertTrue(secretcard.status("token", "甲接口")["set"])
        self.assertFalse(secretcard.status("token", "丙")["set"])
        self.assertNotIn("tok-", json.dumps(st, ensure_ascii=False))

    def test_only_himself_and_both_fields(self):
        mid = secretcard.send_card("ou_a", "account", name="官网")["message_id"]
        self.assertEqual(self._fill(mid, who="ou_b", account="x", secret="y")["toast"]["type"], "warning")
        self.assertEqual(self._fill(mid, account="", secret="y")["toast"]["type"], "warning")
        self.assertEqual(vault.get("account:官网"), "")

    def test_refuses_before_sending(self):
        with self.assertRaisesRegex(vault.VaultError, "--name"):
            secretcard.send_card("ou_a", "account")
        with self.assertRaisesRegex(vault.VaultError, "本人私聊"):
            secretcard.send_card("oc_group", "account", name="官网")
        with mock.patch.dict(os.environ, {"ODO_VAULT_KEY": ""}), self.assertRaisesRegex(vault.VaultError, "doctor --fix"):
            secretcard.send_card("ou_a", "account", name="官网")
        self.assertEqual(self.cards, [], "没配好就不发，免得他填了存不进去")

    def test_copy_only_in_owner_terminal(self):
        vault.put("account:官网", json.dumps({"account": "ops", "password": PW}), by="ou_a")
        with mock.patch.object(secretcard.shutil, "which", return_value="/usr/bin/pbcopy"), \
                mock.patch.object(secretcard.subprocess, "run") as run:
            self.assertEqual(secretcard.copy("account", "官网"), {"copied": True, "account": "ops"})
            self.assertEqual(run.call_args.kwargs["input"], PW)
            with self.assertRaises(vault.VaultError):
                secretcard.copy("account", "没存过")
            run.reset_mock()
            for k in ("ODO_AGENT", "ODO_RUN", "ODO_OWNER"):
                with mock.patch.dict(os.environ, {k: "x"}), self.assertRaisesRegex(vault.VaultError, "终端"):
                    secretcard.copy("account", "官网")
            run.assert_not_called()

    def test_own_kind_still_checked(self):
        kinds = {"mine": {"title": "录入天气口令", "placeholder": "x", "body": "说明",
                          "check": lambda t: {"summary": "读到 3 个城市", "count": 3}}}
        with mock.patch.dict(secretcard.KINDS, kinds):
            mid = secretcard.send_card("ou_a", "mine")["message_id"]
            self._fill(mid, secret="abc")
            self.assertEqual(vault.get("mine"), "abc")
            self.assertIn("读到 3 个城市", self.notes[0][1])


class VaultKeyTest(unittest.TestCase):
    """doctor --fix 自动生成钥匙；已经有的绝不动"""

    def test_generate_once(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"ODO_VAULT_KEY": ""}):
            path = os.path.join(d, "x.env")
            self.assertEqual(doctor.ensure_vault_key(path), "none")
            with open(path, "w") as f:
                f.write("FEISHU_APP_ID=cli_x")   # 末尾没换行
            self.assertEqual(doctor.ensure_vault_key(path), "new")
            first = open(path).read()
            lines = first.splitlines()
            self.assertEqual(lines[0], "FEISHU_APP_ID=cli_x")
            self.assertRegex(lines[1], r"^ODO_VAULT_KEY=[0-9a-f]{64}$")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(doctor.ensure_vault_key(path), "file")
            self.assertEqual(open(path).read(), first)
        with mock.patch.dict(os.environ, KEY):
            self.assertEqual(doctor.ensure_vault_key("/nonexistent"), "ok")


if __name__ == "__main__":
    unittest.main()
