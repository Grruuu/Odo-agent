"""服务模式查看页登录：一次性链接 + 签名 cookie，只发给主人（11-24）。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import atexit
import os
import shutil
import tempfile
import unittest

if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)

from odo import hubauth, store  # noqa: E402


class HubAuthTest(unittest.TestCase):
    def setUp(self):
        os.environ.update(ODO_SESSION_SECRET="s" * 40, FEISHU_OWNER_CHAT_ID="oc_owner", ODO_HUB_BASE="http://hub:18765/")
        store.set_meta("hub_login_sent_at", "0")
        self.sent = []

    def send(self, to, text, flow):
        self.sent.append((to, text, flow))

    def test_session_cookie(self):
        v = hubauth.make_session(now=1000)
        self.assertTrue(hubauth.valid_session(v, now=1001))
        self.assertFalse(hubauth.valid_session(v, now=1000 + hubauth.SESSION_TTL + 1))
        self.assertFalse(hubauth.valid_session(v.split(".")[0] + ".bad", now=1001))
        self.assertFalse(hubauth.valid_session("", now=1001))
        self.assertEqual(hubauth.session_from_header(f"a=1; {hubauth.COOKIE}={v}"), v)

    def test_link_goes_to_owner_once(self):
        ok, _ = hubauth.request_link(now=5000, send=self.send)
        self.assertTrue(ok)
        to, text, flow = self.sent[0]
        self.assertEqual((to, flow), ("oc_owner", "odo.hub_login"))
        token = text.split("t=", 1)[1].split(")", 1)[0]
        self.assertIn("http://hub:18765/login/verify?t=", text)
        self.assertFalse(hubauth.request_link(now=5010, send=self.send)[0])  # 一分钟内不重发
        self.assertFalse(hubauth.consume_link("wrong", now=5020))
        self.assertTrue(hubauth.consume_link(token, now=5020))
        self.assertFalse(hubauth.consume_link(token, now=5021))  # 只能用一次

    def test_link_expires(self):
        hubauth.request_link(now=9000, send=self.send)
        token = self.sent[0][1].split("t=", 1)[1].split(")", 1)[0]
        self.assertFalse(hubauth.consume_link(token, now=9000 + hubauth.LINK_TTL + 1))

    def test_short_secret_rejected(self):
        os.environ["ODO_SESSION_SECRET"] = "short"
        self.assertFalse(hubauth.valid_session("123.abc"))


if __name__ == "__main__":
    unittest.main()
