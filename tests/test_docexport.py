"""以本人身份导出在线文档 / 表格（主人 12-05）。"""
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

from odo import cheatsheet, config, docexport, hubclient, knowledge, policy, store, userauth, web  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402
from test_drivefile import TOKEN, Upstream, xlsx_bytes  # noqa: E402

SHEET_URL = "https://x.feishu.cn/sheets/ShtTok123?sheet=ab12cd"
WIKI_URL = "https://x.feishu.cn/wiki/WikiNode1"


class ScopeTest(unittest.TestCase):

    def test_只读档_本机跑_进速查(self):
        self.assertEqual(policy.tool_of(["doc-export", "--user", "x"]), ("doc-export", "read"))
        self.assertIn("doc-export", hubclient.LOCAL_ONLY)
        self.assertIn("doc-export", cheatsheet.COMMANDS)

    def test_云盘原文件指去_drive_file(self):
        with self.assertRaisesRegex(ValueError, "drive-file"):
            knowledge.doc_export("ou_a", "r", "t", "Odo", url="https://x.feishu.cn/file/BoxF1le")


class FetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = xlsx_bytes()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.calls, self.gets = [], []
        self.status = [2, 0]          # 第一次查还在导，第二次好了
        self.create_err = None
        self.node = {"obj_type": "sheet", "obj_token": "ShtFromWiki", "title": "节点标题"}
        env = {"ODO_HUB": "1", "ODO_HUB_TOKEN": TOKEN, "ODO_SESSION_SECRET": "s" * 40,
               "ODO_HUB_URL": f"http://127.0.0.1:{self.httpd.server_address[1]}", "ODO_LOCAL": ""}

        def ureq(token, method, path, step, **kw):
            self.calls.append((token, method, path, kw))
            if method == "POST":
                if self.create_err:
                    raise FeishuError(step, *self.create_err)
                return {"ticket": "tk1"}
            st = self.status.pop(0) if self.status else 0
            return {"result": {"job_status": st, "file_token": "ExpF1le" if st == 0 else "", "file_name": "原表",
                               "file_size": len(self.data)}}

        def get(url, **kw):
            self.gets.append((url, kw["headers"]["Authorization"]))
            return Upstream(self.data, 200, {"Content-Type": "application/octet-stream"})

        def app_get(path, step, **params):
            if self.node is None:
                raise FeishuError(step, 131006, "no permission")
            return {"node": self.node}

        self.card = mock.Mock(return_value="om_auth")
        self.scopes = mock.Mock(return_value=True)
        fake = types.SimpleNamespace(session=types.SimpleNamespace(get=get), get=app_get)
        self.ps = [mock.patch.dict(os.environ, env),
                   mock.patch.object(userauth, "valid_token", mock.Mock(return_value="asker-token")),
                   mock.patch.object(userauth, "scopes_ok", self.scopes),
                   mock.patch.object(userauth, "send_auth_card", self.card),
                   mock.patch.object(userauth, "_ureq", ureq),
                   mock.patch.object(knowledge, "EXPORT_POLL", 0),
                   mock.patch.object(knowledge, "client", lambda: fake)]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in reversed(self.ps):
            p.stop()

    def fetch(self, **kw):
        a = types.SimpleNamespace(user="ou_a", url=SHEET_URL, type=None, token=None, format=None, sheet=None, title=None,
                                  reason="要原表", flow="t", identity="Odo", requested_by=None, out=self.out)
        for k, v in kw.items():
            setattr(a, k, v)
        return docexport.fetch(a)

    def test_表格导成xlsx_经服务下到本机_不记内容(self):
        r = self.fetch()
        with open(r["path"], "rb") as f:
            self.assertEqual(f.read(), self.data)
        self.assertEqual(r["name"], "原表.xlsx")
        token, method, path, kw = self.calls[0]
        self.assertEqual((token, method, path), ("asker-token", "POST", "/drive/v1/export_tasks"))
        self.assertEqual(kw["json"], {"file_extension": "xlsx", "token": "ShtTok123", "type": "sheet"})
        self.assertEqual(self.calls[-1][3]["params"], {"token": "ShtTok123"})
        self.assertTrue(self.gets[0][0].endswith("/drive/v1/export_tasks/file/ExpF1le/download"))
        self.assertEqual(self.gets[0][1], "Bearer asker-token")
        self.assertEqual(r["sheets"][0]["header"], ["站点", "品名", "编码"])
        row = store.db().execute("SELECT filters, status, result FROM user_queries ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((json.loads(row["filters"])["kind"], row["status"]), ("doc_export", "done"))
        self.assertNotIn("B0AAA", row["result"])

    def test_表里记的范围不对也列全(self):
        import io
        import zipfile
        src, buf = zipfile.ZipFile(io.BytesIO(self.data)), io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for i in src.infolist():
                d = src.read(i.filename)
                if i.filename.startswith("xl/worksheets/sheet"):
                    import re
                    d = re.sub(rb'<dimension ref="[^"]*"\s*/>', b'<dimension ref="A1:A1"/>', d)
                z.writestr(i, d)
        self.data = buf.getvalue()
        s = self.fetch()["sheets"][0]
        self.assertEqual((s["rows"], s["cols"]), (3, 3))

    def test_知识库节点用应用身份换出表格(self):
        self.fetch(url=WIKI_URL)
        self.assertEqual(self.calls[0][3]["json"]["token"], "ShtFromWiki")

    def test_知识库换不出又没标题_报错(self):
        self.node = None
        r = self.fetch(url=WIKI_URL)
        self.assertEqual(r["status"], "failed")
        self.assertIn("--title", r["error"])

    def test_csv_带分页_格式不配报错(self):
        self.fetch(format="csv")
        self.assertEqual(self.calls[0][3]["json"]["sub_id"], "ab12cd")
        r = self.fetch(format="docx")
        self.assertEqual(r["status"], "failed")
        self.assertIn("xlsx", r["error"])

    def test_文档关了导出_报错不发卡(self):
        self.status = [110]
        r = self.fetch()
        self.assertEqual(r["status"], "failed")
        self.assertIn("导出权限", r["error"])
        self.card.assert_not_called()
        self.assertEqual(self.gets, [])

    def test_没授导出权限发卡片_授权后接着导(self):
        self.scopes.side_effect = lambda oid, scope: "docs:document:export" not in scope
        r = self.fetch()
        self.assertEqual(r["status"], "waiting_auth")
        self.card.assert_called_once()
        self.assertIn("导出", self.card.call_args[0][1])
        self.assertEqual(self.calls, [])
        self.scopes.side_effect = None
        knowledge.resume("ou_a")
        self.assertEqual(userauth.get_query(r["id"])["status"], "done")

    def test_飞书说缺权限也发卡片(self):
        self.create_err = (99991679, "Unauthorized")
        self.assertEqual(self.fetch()["status"], "waiting_auth")
        self.card.assert_called_once()


if __name__ == "__main__":
    unittest.main()
