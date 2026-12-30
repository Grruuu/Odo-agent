"""codeleak.py：项目源码只发给主人（主人 12-21）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

from odo import codeleak as c  # noqa: E402

CODE = """import os

def ship_label(order, box_count):
    rows = [make_row(order, i) for i in range(box_count)]
    if not rows:
        raise ValueError("no rows for " + order.code)
    return render_pdf(rows, size=(100, 150))
"""
OTHER = """def add_tax(price, rate):
    total_price = round(price * (1 + rate), 2)
    print("total with tax:", total_price)
    return total_price
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "proj")
        os.makedirs(self.repo)
        self.put("proj/label.py", CODE)
        self.put("proj/handbook.md", "# 手册\n先查单再回话\n")
        self.put("proj/logo.png", b"\x89PNG\0\0")
        for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", self.repo, *cmd], check=True, capture_output=True)
        for p in (mock.patch.object(c, "repos", lambda: [self.repo]),
                  mock.patch.dict(os.environ, {"ODO_OWNER": "codex", "FEISHU_OWNER_CHAT_ID": "oc_owner", "FEISHU_OWNER_OPEN_ID": "ou_owner"})):
            p.start()
            self.addCleanup(p.stop)

    def put(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def zip(self, name, files):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        return path

    def file(self, path, to="oc_x", *more):
        return c.find(["send-file", "--to", to, "--flow", "odo.reply", "--attach", path, *more])


class Files(Base):
    def test_repo_files_blocked_media_fine(self):
        self.assertIn("proj", self.file(f"{self.repo}/label.py"))
        self.assertIn("proj", self.file(f"{self.repo}/handbook.md"))
        self.assertEqual(self.file(f"{self.repo}/logo.png"), "")

    def test_owner_gets_source(self):
        self.assertEqual(self.file(f"{self.repo}/label.py", "oc_owner"), "")
        self.assertEqual(self.file(f"{self.repo}/label.py", "ou_owner"), "")

    def test_copied_or_renamed_source(self):
        self.assertTrue(self.file(self.put("a.py", CODE)))
        self.assertTrue(self.file(self.put("说明.txt", CODE)))
        self.assertTrue(self.file(self.put("a.png", CODE)))
        self.assertTrue(self.file(self.put("b.txt", CODE), "oc_x", "--name", "b.pdf"))

    def test_archives_and_word(self):
        z = self.zip("包.zip", {"readme.md": "hi", "src/label.py": CODE})
        self.assertIn("label.py", self.file(z))
        with open(z, "rb") as f:
            self.assertTrue(self.file(self.zip("套.zip", {"in.zip": f.read()})))
        xml = "<w:document>" + "".join(f"<w:p><w:t>{x.replace('<', '&lt;')}</w:t></w:p>" for x in CODE.splitlines()) + "</w:document>"
        self.assertTrue(self.file(self.zip("说明.docx", {"word/document.xml": xml})))
        self.assertEqual(self.file(self.zip("技能.zip", {"SKILL.md": "# 像同事一样回消息\n先给结果"})), "")

    def test_code_written_for_them_is_fine(self):
        self.assertEqual(self.file(self.put("算税.py", OTHER)), "")
        self.assertEqual(self.file(self.zip("算税.zip", {"算税.py": OTHER})), "")

    def test_html_template_script_is_fine_shown_code_is_not(self):
        self.assertEqual(self.file(self.put("报告.html", f"<h1>周报</h1><script>\n{CODE}</script>")), "")
        self.assertTrue(self.file(self.put("代码.html", f"<pre>{CODE}</pre>")))

    def test_grep_failure_holds_source_only(self):
        with mock.patch.object(c, "_grep", side_effect=OSError("x")):
            self.assertTrue(self.file(self.put("a.py", OTHER)))
            self.assertEqual(self.file(self.put("a.txt", CODE)), "")

    def test_mail_attachment(self):
        body = self.put("b.md", "见附件")
        argv = ["usermail", "send", "--user", "ou_x", "--to", "a@b.c", "--subject", "s", "--body-file", body, "--attach"]
        self.assertTrue(c.find([*argv, self.put("a.py", CODE)]))
        self.assertEqual(c.find([*argv, self.put("ok.py", OTHER)]), "")


class Text(Base):
    def note(self, text, to="oc_x"):
        return c.find(["send-note", "--to", to, "--flow", "odo.reply", "--text", text])

    def test_pasted_source(self):
        self.assertTrue(self.note("代码是这样：\n" + CODE))
        self.assertEqual(self.note("代码是这样：\n" + CODE, "oc_owner"), "")
        self.assertEqual(self.note("你可以这么写：\n" + OTHER), "")

    def test_one_line_is_fine(self):
        self.assertEqual(self.note("报错在这行：\nraise ValueError(\"no rows for \" + order.code)"), "")

    def test_plain_text_never_searches(self):
        with mock.patch.object(c, "_grep", side_effect=AssertionError):
            self.assertEqual(self.note("这票明天发～\n运单号出来我发你\nUL749734403YP"), "")

    def test_card_json_and_stdin(self):
        card = self.put("card.json", json.dumps({"elements": [{"tag": "markdown", "content": CODE}]}))
        self.assertTrue(c.find(["send-raw", "--to", "oc_x", "--content-file", card]))
        old = sys.stdin
        self.addCleanup(setattr, sys, "stdin", old)
        sys.stdin = io.StringIO("普通的话")
        self.assertEqual(c.find(["send-note", "--to", "oc_x", "--text-file", "-"]), "")
        self.assertEqual(sys.stdin.read(), "普通的话")   # 查过之后转发还读得到

    def test_only_outgoing_commands_from_sessions(self):
        self.assertEqual(c.find(["todo", "note", "3", "--text", CODE]), "")
        self.assertEqual(c.find(["handoff", "--to", "oc_x", "--text", CODE]), "")
        with mock.patch.dict(os.environ):
            del os.environ["ODO_OWNER"]
            self.assertEqual(self.note(CODE), "")

    def test_no_repo_on_server(self):
        with mock.patch.object(c, "repos", lambda: []):
            self.assertEqual(self.note(CODE), "")


class Gate(Base):
    def test_exit_code_and_record(self):
        from odo import __main__ as m
        err = io.StringIO()
        with mock.patch("odo.guard.record") as rec, mock.patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as e:
            m.main(["send-file", "--to", "oc_x", "--flow", "odo.reply", "--attach", f"{self.repo}/label.py"])
        self.assertEqual(e.exception.code, 5)
        self.assertEqual(rec.call_args[0][0], "源码外发")
        self.assertIn("没发", err.getvalue())


    def test_broken_check_does_not_stop_talking(self):
        with mock.patch("odo.guard.record") as rec, mock.patch.object(c, "find", side_effect=ValueError("x")), \
                mock.patch.object(sys, "stderr", io.StringIO()):
            c.gate(["send-note", "--to", "oc_x", "--text", "hi"])
            with self.assertRaises(SystemExit):
                c.gate(["send-file", "--to", "oc_x", "--attach", "a.py"])
        self.assertEqual(rec.call_args_list[0][0][-1], "observe")


class Repos(unittest.TestCase):
    def test_worktree_counts_once(self):
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(f"{t}/a/.git/worktrees/b")
            os.makedirs(f"{t}/b")
            with open(f"{t}/b/.git", "w") as f:
                f.write(f"gitdir: {t}/a/.git/worktrees/b\n")
            self.assertEqual(c._git_common(f"{t}/a"), c._git_common(f"{t}/b"))


if __name__ == "__main__":
    unittest.main()
