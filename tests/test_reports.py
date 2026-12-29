"""reports.py：日报周报只存管理命令、不发人（主人 11-24 减少 AI 感）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from odo import __main__ as cli, reports, store  # noqa: E402


class ReportsTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM reports")

    def test_save_and_list(self):
        rid = reports.save("ops-morning", "11-25 早报", "张小雨（Nina）", "今天要盯的 1 件", for_open_id="ou_c")
        rows = reports.listing()
        self.assertEqual(rows[0]["id"], rid)
        self.assertEqual(rows[0]["for_name"], "张小雨（Nina）")
        self.assertEqual(rows[0]["kind"], "daily")
        with self.assertRaises(ValueError):
            reports.save("x", "t", "主人", "  ")

    def test_cli_does_not_send(self):
        f = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        f.write("**办成的**：2 件")
        f.close()
        with mock.patch("odo.send.send_message") as send, mock.patch.dict(os.environ, {"ODO_OWNER": "codex"}):
            out = io.StringIO()
            with redirect_stdout(out):
                cli.main(["report", "--job", "weekly-review", "--kind", "weekly", "--title", "这周小结", "--for", "主人", "--body-file", f.name])
            send.assert_not_called()
        self.assertIn("没有发给任何人", out.getvalue())
        r = reports.listing(job="weekly-review")[0]
        self.assertEqual((r["kind"], r["by_owner"], r["body"]), ("weekly", "codex", "**办成的**：2 件"))



if __name__ == "__main__":
    unittest.main()
