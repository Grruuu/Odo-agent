"""主人的授权回调转给服务端（主人 11-24：服务端发的授权卡片回调地址是 127.0.0.1:8765，点完本机镜像显示「已失效」）。

    python3 -m unittest tests.test_callback_forward -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import os
import unittest
import urllib.error
import urllib.request

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import store, userauth  # noqa: E402


class Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ForwardTest(unittest.TestCase):
    def setUp(self):
        self.urls = []
        self._open = urllib.request.urlopen
        urllib.request.urlopen = lambda url, timeout=None: self.urls.append(url) or Resp("授权好了（服务端）".encode())

    def tearDown(self):
        urllib.request.urlopen = self._open
        os.environ.pop("ODO_HUB_URL", None)
        os.environ.pop("ODO_HUB", None)

    def test_本机镜像_不认识的卡片转给服务端(self):
        os.environ["ODO_HUB_URL"] = "http://hub.test:18765/"
        code, html = userauth.handle_callback({"state": ["s_from_hub"], "code": ["c1"]})
        self.assertEqual((code, html), (200, "授权好了（服务端）"))
        self.assertEqual(self.urls, ["http://hub.test:18765/oauth/callback?state=s_from_hub&code=c1"])

    def test_服务端_自己不再转(self):
        os.environ["ODO_HUB_URL"] = "http://hub.test:18765"
        os.environ["ODO_HUB"] = "1"
        code, html = userauth.handle_callback({"state": ["nope"], "code": ["c1"]})
        self.assertEqual(code, 400)
        self.assertEqual(self.urls, [])

    def test_没配_服务端_照旧显示已失效(self):
        code, html = userauth.handle_callback({"state": ["nope"]})
        self.assertEqual(code, 400)
        self.assertIn("失效", html)

    def test_本机认识的卡片照旧本机处理(self):
        os.environ["ODO_HUB_URL"] = "http://hub.test:18765"
        old = store.now() - userauth.STATE_TTL - 10   # 本机认识、但过了 90 天
        store.db().execute("INSERT INTO auth_states(state, open_id, created_at, used_at) VALUES('used1','ou_x',?,?)",
                           (old, old))
        store.db().commit()
        code, _ = userauth.handle_callback({"state": ["used1"]})
        self.assertEqual(code, 400)
        self.assertEqual(self.urls, [])

    def test_服务端_返回错误页原样带回(self):
        os.environ["ODO_HUB_URL"] = "http://hub.test:18765"
        def boom(url, timeout=None):
            raise urllib.error.HTTPError(url, 403, "x", {}, io.BytesIO("不是本人".encode()))
        urllib.request.urlopen = boom
        self.assertEqual(userauth.handle_callback({"state": ["s"]}), (403, "不是本人"))


if __name__ == "__main__":
    unittest.main()
