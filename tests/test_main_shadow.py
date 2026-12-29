"""odo 命令入口：某个分支里再 import 一次文件顶上已有的模块，会让整个 _main 里别的分支都拿不到它。

    python3 -m unittest tests.test_main_shadow -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import ast
import contextlib
import io
import json
import os
import unittest
from unittest import mock

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import __main__ as cli, knowledge, userauth  # noqa: E402

WHO = ["--reason", "找报价", "--flow", "test.search", "--identity", "测试助手"]


def names(node):
    return {(a.asname or a.name).split(".")[0] for a in node.names}


class MainShadowTest(unittest.TestCase):
    def run_cmd(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._main(list(argv))
        return json.loads(out.getvalue())

    def test_main_never_reimports_top_level_name(self):
        with open(cli.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        imports = (ast.Import, ast.ImportFrom)
        top = set().union(*(names(n) for n in tree.body if isinstance(n, imports)))
        self.assertIn("userauth", top)
        body = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_main")
        again = [(n.lineno, sorted(names(n) & top)) for n in ast.walk(body) if isinstance(n, imports) and names(n) & top]
        self.assertEqual(again, [], "文件顶上已经 import 过，_main 里别再 import 一次")

    def test_user_search(self):
        with mock.patch.object(userauth, "user_search", return_value={"id": 1, "status": "done"}) as f:
            r = self.run_cmd("user-search", "--user", "ou_a", "--query", "报价", *WHO)
        self.assertEqual(r["status"], "done")
        self.assertEqual(f.call_args[0][:2], ("ou_a", "报价"))

    def test_query_and_result(self):
        with mock.patch.object(userauth, "get_query", return_value={"id": 7, "status": "running"}):
            self.assertEqual(self.run_cmd("query", "7")["status"], "running")
        with mock.patch.object(userauth, "wait_query", return_value={"id": 7, "status": "done"}):
            self.assertEqual(self.run_cmd("query", "7", "--wait", "5")["status"], "done")
        with mock.patch.object(userauth, "send_query_result", return_value="om_x"):
            self.assertEqual(self.run_cmd("query-result", "7", "--conclusion", "报价在这份表里")["message_id"], "om_x")

    def test_knowledge_waits_for_auth(self):
        with mock.patch.object(knowledge, "search", return_value={"id": 9, "status": "waiting_auth"}), \
                mock.patch.object(userauth, "wait_query", return_value={"id": 9, "status": "done"}):
            r = self.run_cmd("knowledge", "--user", "ou_a", "--query", "报价", "--wait", "5", *WHO)
        self.assertEqual(r["status"], "done")

    def test_auth_card_still_works(self):
        with mock.patch.dict(os.environ), \
                mock.patch.object(userauth, "resend_card", return_value={"status": "authorized"}) as f:
            os.environ.pop("ODO_DRY_RUN", None)
            r = self.run_cmd("auth-card", "--to", "ou_a", "--what", "搜消息", "--reason", "找报价", "--flow", "test.auth")
        self.assertEqual(r["status"], "authorized")
        f.assert_called_once()


if __name__ == "__main__":
    unittest.main()
