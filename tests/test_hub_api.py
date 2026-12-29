"""项目后端调 Odo 服务发消息（迁移第 3 步，11-24）：/hub/send 凭令牌、不看登录。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import atexit
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)

from odo import feishu, send, web  # noqa: E402

TOKEN = "t" * 40


class HubApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/hub/send"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ODO_HUB": "1", "ODO_HUB_TOKEN": TOKEN, "ODO_SESSION_SECRET": "s" * 40})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def post(self, body, token=TOKEN):
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_sends_with_identity_flow_uuid(self):
        with mock.patch.object(send, "send_message", return_value={"message_id": "om_1", "chat_id": "oc_1"}) as m:
            code, body = self.post({"to": "on_vito", "to_type": "union_id", "msg_type": "interactive", "content": {"schema": "2.0"},
                                    "identity": "Odo 是服务社媒运营的 AI 助手", "flow": "crm.feishu_send", "uuid": "u-1"})
        self.assertEqual((code, body), (200, {"message_id": "om_1", "chat_id": "oc_1"}))
        args, kw = m.call_args
        self.assertEqual(args, ("on_vito", "interactive", {"schema": "2.0"}))
        self.assertEqual((kw["to_type"], kw["flow"], kw["uuid"], kw["mood"]), ("union_id", "crm.feishu_send", "u-1", ""))

    def test_wrong_token(self):
        self.assertEqual(self.post({"to": "x", "msg_type": "text", "content": {}}, token="nope")[0], 401)

    def test_feishu_error_is_502(self):
        with mock.patch.object(send, "send_message", side_effect=feishu.FeishuError("发送消息", msg="不在可用范围")):
            code, body = self.post({"to": "on_x", "to_type": "union_id", "msg_type": "text", "content": {"text": "hi"}})
        self.assertEqual(code, 502)
        self.assertTrue(body["feishu"])

    def test_missing_fields(self):
        self.assertEqual(self.post({"to": "on_x"})[0], 400)


if __name__ == "__main__":
    unittest.main()
