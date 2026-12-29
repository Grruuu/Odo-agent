"""下载文档里的视频、大文件走云盘。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import bigfile, docmedia, hubclient, knowledge, later, policy, store, userauth, web  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402

FIG = '<figure view-type="Preview"><source name="演示 A.mp4" mime="video/mp4" size="10" token="TokA"/></figure>'
FIG2 = '<figure><source name="b.mp4" mime="video/mp4" size="3" token="TokB"/></figure>'
TOKEN = "t" * 40


class LabelTest(unittest.TestCase):
    def test_视频带名字大小和附件标识(self):
        big = FIG.replace('size="10"', 'size="57217386"')
        self.assertEqual(knowledge.tidy_markdown("前\n\n" + big), "前\n\n[视频：演示 A.mp4 · 54.6MB · TokA]")

    def test_没有附件标识还是只写视频(self):
        self.assertEqual(knowledge.tidy_markdown("<figure>x</figure>"), "[视频]")


class Upstream:
    status_code = 200
    headers = {"Content-Type": "video/mp4"}

    def __init__(self, parts):
        self.parts = parts

    def iter_content(self, n):
        return iter(self.parts)

    def close(self):
        pass


class FetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.got = []
        self.parts = [b"01234", b"56789"]
        env = {"ODO_HUB": "1", "ODO_HUB_TOKEN": TOKEN, "ODO_SESSION_SECRET": "s" * 40,
               "ODO_HUB_URL": f"http://127.0.0.1:{self.httpd.server_address[1]}", "ODO_LOCAL": ""}

        def get(url, **kw):
            self.got.append((url, kw["headers"]["Authorization"]))
            return Upstream(self.parts)
        self.card = mock.Mock(return_value="om_auth")
        self.valid = mock.Mock(return_value="asker-token")
        self.ps = [mock.patch.dict(os.environ, env),
                   mock.patch.object(userauth, "_ureq", lambda *a, **k: {"document": {"content": FIG + FIG2}}),
                   mock.patch.object(userauth, "valid_token", self.valid),
                   mock.patch.object(userauth, "scopes_ok", lambda *a: True),
                   mock.patch.object(userauth, "send_auth_card", self.card),
                   mock.patch.object(docmedia, "client", lambda: types.SimpleNamespace(session=types.SimpleNamespace(get=get)))]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in reversed(self.ps):
            p.stop()

    def fetch(self, *media, **kw):
        a = types.SimpleNamespace(user="ou_a", url="https://x.feishu.cn/wiki/Wik1", type=None, token=None, media=list(media),
                                  reason="打包素材", flow="t", identity="Odo", requested_by=None, out=self.out)
        return docmedia.fetch(a)

    def test_经服务下到本机_用本人令牌_记进查询记录(self):
        r = self.fetch("TokA")[0]
        with open(r["path"], "rb") as f:
            self.assertEqual(f.read(), b"0123456789")
        self.assertTrue(self.got[0][0].endswith("/drive/v1/medias/TokA/download"))
        self.assertEqual(self.got[0][1], "Bearer asker-token")
        f = store.db().execute("SELECT filters, status FROM user_queries ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((json.loads(f["filters"])["kind"], f["status"]), ("knowledge_media", "done"))

    def test_文件名也认(self):
        self.assertEqual(self.fetch("演示 A.mp4")[0]["token"], "TokA")

    def test_文档里没有的不去取(self):
        r = self.fetch("TokZ")[0]
        self.assertEqual(r["status"], "failed")
        self.assertIn("没有这个附件", r["error"])
        self.assertEqual(self.got, [])

    def test_没下全就报错_不留半截文件(self):
        self.parts = [b"0123"]
        with self.assertRaises(ValueError):
            self.fetch("TokA")
        self.assertEqual(os.listdir(self.out), [])

    def test_没授权发卡片_不取文件_授权后能续跑(self):
        self.valid.return_value = None
        r = self.fetch("TokA", "TokB")
        self.assertEqual([x["status"] for x in r], ["waiting_auth"])
        self.card.assert_called_once()
        self.valid.return_value = "asker-token"
        knowledge.resume("ou_a")
        self.assertEqual(userauth.get_query(r[0]["id"])["status"], "done")

    def test_飞书不给下就报错(self):
        bad = Upstream([])
        bad.status_code, bad.headers, bad.json = 403, {"Content-Type": "application/json"}, lambda: {"code": 1061004, "msg": "forbidden"}
        with mock.patch.object(docmedia, "client", lambda: types.SimpleNamespace(session=types.SimpleNamespace(get=lambda *a, **k: bad))):
            with self.assertRaisesRegex(ValueError, "forbidden"):
                self.fetch("TokA")

    def test_令牌不对进不来(self):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(os.environ["ODO_HUB_URL"] + "/hub/doc-media", data=b"{}", method="POST",
                                     headers={"Authorization": "Bearer nope"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 401)

    def test_只读档_不转发(self):
        self.assertEqual(policy.tool_of(["doc-media", "--user", "x"]), ("doc-media", "read"))
        self.assertIn("doc-media", hubclient.LOCAL_ONLY)


class Drive:
    """假的飞书客户端：记下调了什么"""
    def __init__(self, link="closed", mode="p2p"):
        self.calls, self.link, self.mode, self.parts = [], link, mode, []

    def request(self, method, path, step, **kw):
        self.calls.append((method, path, kw))
        if path.endswith("/meta"):
            return {"token": "root"}
        if path.endswith("upload_prepare"):
            return {"upload_id": "u", "block_size": 4, "block_num": 3}
        if path.endswith("upload_part"):
            self.parts.append(kw["files"]["file"][1])
        if path.endswith("upload_finish"):
            return {"file_token": "boxA"}
        if path.endswith("batch_query"):
            return {"metas": [{"title": "a.zip", "url": "https://x.feishu.cn/file/boxA"}]}
        if path.endswith("/public") and method == "GET":
            return {"permission_public": {"link_share_entity": self.link}}
        return {}

    def chat_info(self, chat):
        return {"chat_mode": self.mode}

    def did(self, method, tail):
        return [c for c in self.calls if c[0] == method and tail in c[1]]


class BigFileTest(unittest.TestCase):
    def setUp(self):
        self.drive = Drive()
        p = mock.patch.object(bigfile, "client", lambda: self.drive)
        p.start()
        self.addCleanup(p.stop)
        self.path = os.path.join(tempfile.mkdtemp(), "a.zip")
        with open(self.path, "wb") as f:
            f.write(b"0123456789")
        store.register_chat("oc_p", "t", "p2p", "ou_her")
        store.register_chat("oc_g", "t", "group")
        store.db().commit()

    def args(self, to="oc_p", to_type="chat_id"):
        return types.SimpleNamespace(to=to, to_type=to_type, drive_token="boxA", drive_size="90000000", name="a.zip",
                                     flow="t", uuid=None, reply_to="om_1")

    def test_分片上传(self):
        self.assertEqual(bigfile.upload(self.path), "boxA")
        self.assertEqual(self.drive.parts, [b"0123", b"4567", b"89"])

    def test_小文件照旧_大文件换成云盘(self):
        argv = ["send-file", "--to", "oc_p", "--attach", self.path, "--flow", "t"]
        self.assertEqual(bigfile.prepare(argv), argv)
        self.assertEqual(self.drive.calls, [])
        with mock.patch.object(bigfile, "IM_LIMIT", 5):
            self.assertEqual(bigfile.prepare(argv), ["send-file", "--to", "oc_p", "--flow", "t", "--drive-token", "boxA",
                                                     "--name", "a.zip", "--drive-size", "10"])
            got = bigfile.prepare(["send-file", f"--attach={self.path}", "--name=素材.zip"])
            self.assertEqual(got[got.index("--name") + 1], "素材.zip")
        self.assertEqual(self.drive.did("POST", "/members"), [])   # 上传时谁都没开

    def test_先关链接分享_只给对方本人开查看_再发链接(self):
        with mock.patch("odo.send.send_message", return_value={"message_id": "om_2"}) as m:
            self.assertEqual(bigfile.send(self.args())["message_id"], "om_2")
        add = self.drive.did("POST", "/members")
        self.assertEqual(len(add), 1)
        self.assertEqual(add[0][2]["json"], {"member_type": "openid", "member_id": "ou_her", "type": "user", "perm": "view"})
        order = [c[1] for c in self.drive.calls]
        self.assertLess(order.index("/drive/v2/permissions/boxA/public"), order.index("/drive/v1/permissions/boxA/members"))
        self.assertIn("https://x.feishu.cn/file/boxA", m.call_args[0][2])
        self.assertEqual(m.call_args[0][7], "om_1")

    def test_群给这个群开(self):
        self.drive.mode = "group"
        with mock.patch("odo.send.send_message", return_value={}):
            bigfile.send(self.args("oc_g"))
        self.assertEqual(self.drive.did("POST", "/members")[0][2]["json"]["member_type"], "openchat")

    def test_链接分享没关上就不开权限不发(self):
        self.drive.link = "tenant_readable"
        with mock.patch("odo.send.send_message") as m, self.assertRaises(FeishuError):
            bigfile.send(self.args())
        m.assert_not_called()
        self.assertEqual(self.drive.did("POST", "/members"), [])

    def test_发送被拦就收回权限(self):
        from odo.send import TakenSend
        with mock.patch("odo.send.send_message", side_effect=TakenSend("没发")), self.assertRaises(TakenSend):
            bigfile.send(self.args())
        self.assertEqual(len(self.drive.did("DELETE", "/members/ou_her")), 1)

    def test_名字对不上不发(self):
        a = self.args()
        a.name = "别的.zip"
        with mock.patch("odo.send.send_message") as m, self.assertRaises(ValueError):
            bigfile.send(a)
        m.assert_not_called()

    def test_复核压着的放行时带上云盘标识(self):
        row = {"cmd": "send-file", "to_id": "oc_p", "params": json.dumps({"drive_token": "boxA", "drive_size": "9", "name": "a.zip", "flow": "t"})}
        argv = later._argv(row)
        self.assertEqual(argv[argv.index("--drive-token") + 1], "boxA")
        self.assertEqual(argv[argv.index("--name") + 1], "a.zip")


if __name__ == "__main__":
    unittest.main()
