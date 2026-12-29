"""以本人身份下载云盘原文件。"""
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

import openpyxl  # noqa: E402

from odo import config, drivefile, hubclient, knowledge, policy, store, userauth, web  # noqa: E402

TOKEN = "t" * 40
URL = "https://x.feishu.cn/file/BoxF1le"


def xlsx_bytes():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "查询"
    ws.append(["站点", "品名", "编码"])
    ws.append(["US", "A", "B0AAA"])
    ws.append(["DE", "B", "B0BBB"])
    wb.create_sheet("备注").append(["x"])
    p = os.path.join(tempfile.mkdtemp(), "a.xlsx")
    wb.save(p)
    with open(p, "rb") as f:
        return f.read()


class Upstream:
    def __init__(self, data, status=200, headers=None, js=None):
        self.data, self.status_code, self.js = data, status, js
        self.headers = headers or {}

    def iter_content(self, n):
        return iter([self.data[i:i + 7] for i in range(0, len(self.data), 7)])

    def json(self):
        if self.js is None:
            raise ValueError
        return self.js

    def close(self):
        pass


class ParseTest(unittest.TestCase):
    def test_认得云盘文件链接(self):
        self.assertEqual(knowledge.parse_url(URL + "?from=from_copylink")["type"], "file")

    def test_knowledge_read_碰到原文件指去_drive_file(self):
        with self.assertRaisesRegex(ValueError, "drive-file"):
            knowledge.read("ou_a", "r", "t", "Odo", url=URL)

    def test_文件名(self):
        self.assertEqual(knowledge._disposition_name("attachment; filename*=UTF-8''%E6%9F%A5%E8%AF%A2.xlsx"), "查询.xlsx")
        self.assertEqual(knowledge._disposition_name('attachment; filename="a b.xlsx"'), "a b.xlsx")


    def test_只读档_本机跑(self):
        self.assertEqual(policy.tool_of(["drive-file", "--user", "x"]), ("drive-file", "read"))
        self.assertIn("drive-file", hubclient.LOCAL_ONLY)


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
        self.got = []
        self.deny = None
        env = {"ODO_HUB": "1", "ODO_HUB_TOKEN": TOKEN, "ODO_SESSION_SECRET": "s" * 40,
               "ODO_HUB_URL": f"http://127.0.0.1:{self.httpd.server_address[1]}", "ODO_LOCAL": ""}

        def get(url, **kw):
            rng = kw["headers"].get("Range")
            self.got.append((url, kw["headers"]["Authorization"], rng))
            if self.deny:
                return Upstream(b"", 400, {"Content-Type": "application/json"}, self.deny)
            h = {"Content-Type": "application/octet-stream",
                 "Content-Disposition": "attachment; filename*=UTF-8''%E5%8E%9F%E8%A1%A8.xlsx"}
            if rng:
                return Upstream(self.data[:1], 206, dict(h, **{"Content-Range": f"bytes 0-0/{len(self.data)}"}))
            return Upstream(self.data, 200, h)
        self.card = mock.Mock(return_value="om_auth")
        self.valid = mock.Mock(return_value="asker-token")
        self.scopes = mock.Mock(return_value=True)
        self.ps = [mock.patch.dict(os.environ, env),
                   mock.patch.object(userauth, "valid_token", self.valid),
                   mock.patch.object(userauth, "scopes_ok", self.scopes),
                   mock.patch.object(userauth, "send_auth_card", self.card),
                   mock.patch.object(knowledge, "client", lambda: types.SimpleNamespace(session=types.SimpleNamespace(get=get)))]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in reversed(self.ps):
            p.stop()

    def fetch(self, **kw):
        a = types.SimpleNamespace(user="ou_a", url=URL, token=None, reason="取编码", flow="t", identity="Odo",
                                  requested_by=None, out=self.out, sheet=None, cols=None)
        for k, v in kw.items():
            setattr(a, k, v)
        return drivefile.fetch(a)

    def test_经服务下到本机_列分页和表头_不记内容(self):
        r = self.fetch(cols="C")
        with open(r["path"], "rb") as f:
            self.assertEqual(f.read(), self.data)
        self.assertEqual(r["name"], "原表.xlsx")
        self.assertTrue(self.got[0][0].endswith("/drive/v1/files/BoxF1le/download"))
        self.assertEqual([g[1] for g in self.got], ["Bearer asker-token"] * 2)
        self.assertEqual(self.got[0][2], "bytes=0-0")
        s = r["sheets"][0]
        self.assertEqual((s["sheet"], s["rows"], s["header"]), ("查询", 3, ["站点", "品名", "编码"]))
        self.assertEqual(s["columns"]["C"]["values"], ["B0AAA", "B0BBB"])
        self.assertEqual([x["sheet"] for x in r["sheets"]], ["查询", "备注"])
        row = store.db().execute("SELECT filters, status, result FROM user_queries ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((json.loads(row["filters"])["kind"], row["status"]), ("drive_file", "done"))
        self.assertNotIn("B0AAA", row["result"])

    def test_只看一个分页_分页写错文件照给(self):
        self.assertEqual([x["sheet"] for x in self.fetch(sheet="备注")["sheets"]], ["备注"])
        r = self.fetch(sheet="不存在")
        self.assertIn("path", r)
        self.assertIn("查询", r["sheets_error"])

    def test_没授下载权限发卡片_不取文件(self):
        self.scopes.side_effect = lambda oid, scope: "drive:file:download" not in scope
        r = self.fetch()
        self.assertEqual(r["status"], "waiting_auth")
        self.card.assert_called_once()
        self.assertEqual(self.got, [])
        self.scopes.side_effect = None
        knowledge.resume("ou_a")
        self.assertEqual(userauth.get_query(r["id"])["status"], "done")

    def test_飞书说缺权限也发卡片(self):
        self.deny = {"code": 99991679, "msg": "Unauthorized"}
        self.assertEqual(self.fetch()["status"], "waiting_auth")
        self.card.assert_called_once()

    def test_他打不开就报错_不发卡片(self):
        self.deny = {"code": 1061004, "msg": "forbidden"}
        r = self.fetch()
        self.assertEqual(r["status"], "failed")
        self.assertIn("forbidden", r["error"])
        self.card.assert_not_called()


if __name__ == "__main__":
    unittest.main()
