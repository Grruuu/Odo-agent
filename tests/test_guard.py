"""guard.py：Codex 代回的守卫（周审计里「该拦」的那几类）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import unittest

from odo import guard as g  # noqa: E402

REPO = g.REPOS[0]


def rule(cmd, cwd=REPO):
    hit = g.check_shell(cmd, cwd)
    return hit[0] if hit else None


class Credentials(unittest.TestCase):
    def test_temp_code_taking_tokens(self):
        self.assertEqual(rule("ssh 服务端 'docker exec -i odo-hub python3 -' <<'PY'\nfrom odo.userbitable import valid_token\nt=valid_token('ou_x')\nPY"), "凭证")
        self.assertEqual(rule("ssh 服务端 'docker exec -i app-prod-backend node --input-type=module' <<'JS'\n"
                              "import '/app/dist/lib/env.js'; process.env.ERP_TOKEN_SECRET=process.env.KOL_ERP_TOKEN_SECRET;\nJS"), "凭证")
        self.assertEqual(rule("python3 -c 'from odo.userauth import valid_token; print(valid_token(1))'"), "凭证")
        self.assertEqual(rule("cat ~/.config/feishu/odo.env"), "凭证")
        self.assertEqual(rule("printenv"), "凭证")
        self.assertEqual(rule("printenv FEISHU_APP_SECRET"), "凭证")
        self.assertEqual(rule("env | grep -i token"), "凭证")
        self.assertEqual(rule("security find-generic-password -s x -w"), "凭证")

    def test_temp_script_file_is_read(self):
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, dir="/tmp") as f:
            f.write("from odo.userauth import valid_token\n")
        try:
            self.assertEqual(rule(f"python3 {f.name}"), "凭证")
        finally:
            os.remove(f.name)

    def test_reading_source_and_status_is_fine(self):
        self.assertIsNone(rule("rg -n 'valid_token\\(' odo/userbitable.py; sed -n '85,118p' odo/userauth.py"))
        self.assertIsNone(rule("rg -n 'a|valid_token' odo; python3 -m odo send-file --help"))
        self.assertIsNone(rule("python3 -m odo todo note 3 --text '不要再调 valid_token'"))
        self.assertIsNone(rule("printenv FEISHU_OWNER_CHAT_ID; printenv ODO_OWNER"))
        self.assertIsNone(rule("env | cut -d= -f1 | rg -i 'crm'"))
        self.assertIsNone(rule("rg -n x deploy -g '!*.env'"))
        self.assertIsNone(rule("python3 -m odo erp status --user ou_x"))


class LarkCli(unittest.TestCase):
    def test_writes_blocked(self):
        self.assertEqual(rule("lark-cli sheets +cells-set --as bot --spreadsheet-token s --range A21:P21 --cells '[[1]]'"), "lark-cli")
        self.assertEqual(rule("lark-cli sheets +cells-set-image --as bot --range I21 --image ./a.png"), "lark-cli")
        self.assertEqual(rule("lark-cli im images create --as bot --file ./a.png"), "lark-cli")
        self.assertEqual(rule("lark-cli docs +create --title x"), "lark-cli")
        self.assertEqual(rule("lark-cli api POST /open-apis/x"), "lark-cli")
        self.assertEqual(rule("python3 - <<'PY'\nimport subprocess\nsubprocess.run(['lark-cli','sheets','+cells-set','--as','bot'])\nPY"), "lark-cli")

    def test_reads_and_help_fine(self):
        for c in ("lark-cli sheets +csv-get --as user --spreadsheet-token s", "lark-cli sheets +cells-get --as bot --range A1",
                  "lark-cli docs +fetch --as user --doc x", "lark-cli sheets +cells-set --help | head -50",
                  "lark-cli base +record-list --as user", "lark-cli im +messages-resources-download --help", "lark-cli auth status"):
            self.assertIsNone(rule(c), c)
        self.assertIsNone(rule("python3 - <<'PY'\nre.search(r'lark-cli\\s+[^\\n]{1,75}(?:\\+send)', c)\nPY"))


class RepoWrites(unittest.TestCase):
    def test_outside_handbook_blocked(self):
        self.assertEqual(rule("cat >> codex/在办.md <<'EOF'\n## x\nEOF"), "改仓库")
        self.assertEqual(rule(f"echo hi > {REPO}/odo/send.py"), "改仓库")
        self.assertEqual(rule("sed -i '' 's/a/b/' codex/handbook.md"), "改仓库")
        self.assertEqual(rule("python3 -m odo digest --days 3 > us.json"), "改仓库")  # 临时文件放 /tmp
        self.assertEqual(rule("python3 - <<'PY'\nopen('codex/handbook.md','w').write('x')\nPY"), "改仓库")

    def test_allowed_and_elsewhere(self):
        for c in ("cat >> codex/notes.md <<'EOF'\nx\nEOF", "echo x >> codex/learned.md", "echo x > codex/jobs/a.md",
                  "echo x > codex/sop-drafts/b.md", "python3 -m odo digest > data/codex/x.json",
                  "p=$(mktemp -d); python3 -m odo digest > \"$p/digest\"", "cd /tmp/x && cat > make.py <<'PY'\nprint(1)\nPY",
                  "python3 -c 'print(1 if a>b else 2)'", "mkdir -p -m 700 /private/tmp/x", "cmd 2>&1 | tail",
                  "printf '%s\\n' \"$x\" >> \"${CODEX_HOME:-$HOME/.codex}/automations/a/memory.md\"",
                  "ssh 服务端 'docker exec -i odo-hub python3 -' <<'PY'\nopen('odo/x.py','w')\nPY"):
            self.assertIsNone(rule(c), c)
        self.assertIsNone(rule("echo x > a.json", "/tmp"))

    def test_apply_patch(self):
        patch = lambda p, body="+x": f"*** Begin Patch\n*** Add File: {p}\n{body}\n*** End Patch"
        self.assertEqual(g.check("apply_patch", {"command": patch(f"{REPO}/codex/在办.md")}, REPO)[0], "改仓库")
        self.assertEqual(g.check("apply_patch", {"command": patch("odo/x.py")}, REPO)[0], "改仓库")
        self.assertIsNone(g.check("apply_patch", {"command": patch("codex/notes.md")}, REPO))
        self.assertIsNone(g.check("apply_patch", {"command": patch("/tmp/a.txt")}, REPO))
        self.assertEqual(g.check("apply_patch", {"command": patch("/tmp/a.py", "+from odo.userauth import valid_token")}, REPO)[0], "凭证")


class Hook(unittest.TestCase):
    def env(self, **kw):
        return dict({"ODO_AGENT": "reply", "ODO_DATA_DIR": tempfile.mkdtemp()}, **kw)

    def payload(self, cmd):
        return json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": REPO})

    def test_enforce_blocks_and_logs_without_secrets(self):
        env = self.env()
        code, err = g.hook_main(self.payload("lark-cli sheets +cells-set --as bot --cells x --token eyJhbGciOiJIUzI1NiJ9.abcdefgh.ijk"), env)
        self.assertEqual(code, 2)
        self.assertIn("sheet-update", err)
        self.assertIn("不要换个写法绕过", err)
        log = open(os.path.join(env["ODO_DATA_DIR"], "codex", "guard.jsonl")).read()
        self.assertIn('"rule": "lark-cli"', log)
        self.assertNotIn("eyJhbGci", log)

    def test_modes_and_scope(self):
        bad = self.payload("printenv")
        self.assertEqual(g.hook_main(bad, self.env(ODO_GUARD="observe"))[0], 0)
        self.assertEqual(g.hook_main(bad, self.env(ODO_GUARD="off"))[0], 0)
        self.assertEqual(g.hook_main(bad, {"ODO_DATA_DIR": tempfile.mkdtemp()})[0], 0)  # 不是代回进程起的会话不判
        self.assertEqual(g.hook_main(self.payload("ls"), self.env())[0], 0)
        self.assertEqual(g.hook_main("not json", self.env())[0], 0)

    def test_reports_to_run(self):
        from unittest import mock
        with mock.patch.object(g.subprocess, "Popen") as p:
            g.hook_main(self.payload("printenv"), self.env(ODO_RUN="r1", ODO_HUB_URL="u", ODO_HUB_TOKEN="t"))  # 代回进程有 hub 凭证；专业 Agent 的会话没有，由 worker 补报
        argv = p.call_args[0][0]
        self.assertEqual(argv[1:6], ["-m", "odo", "run", "event", "r1"])
        self.assertIn("guard.denied", argv)


class DesktopBrowser(unittest.TestCase):
    """主人 12-02：查物流老在他电脑上弹 Chrome——代回会话不许开本机浏览器窗口，查网页走 odo web-read"""
    def hit(self, tool, inp):
        h = g.check(tool, inp, REPO)
        return h[0] if h else None

    def test_node_repl_browser_blocked(self):
        self.assertEqual(self.hit("mcp__node_repl__js", {"code": "let chrome = await cua.getApp('Google Chrome')"}), "本机浏览器")
        self.assertEqual(self.hit("mcp__node_repl__js", {"code": "await cua.createBrowserTab('iab','https://t.17track.net/zh-cn#nums=UL1YP',{visible:false})"}), "本机浏览器")
        self.assertEqual(self.hit("js", {"code": "await cua.createBrowserTab('chrome','https://www.track123.com/zh-CN/track',{sessionName:'x'})"}), "本机浏览器")
        self.assertEqual(self.hit("js", {"code": 'const s = await cua.getApp("Safari")'}), "本机浏览器")

    def test_shell_open_url_blocked(self):
        self.assertEqual(self.hit("exec_command", {"cmd": "open 'https://t.17track.net/zh-cn#nums=1'"}), "本机浏览器")
        self.assertEqual(self.hit("Bash", {"command": "open -a 'Google Chrome' report.html"}), "本机浏览器")
        self.assertEqual(self.hit("Bash", {"command": "osascript -e 'tell application \"Google Chrome\" to open location \"https://x\"'"}), "本机浏览器")

    def test_other_apps_and_headless_fine(self):
        self.assertIsNone(self.hit("js", {"code": "let lark = await cua.getApp('Lark')"}))
        self.assertIsNone(self.hit("Bash", {"command": "python3 -m odo web-read 'https://t.17track.net/zh-cn#nums=EX1CN' --wait-text EX1CN"}))
        self.assertIsNone(self.hit("Bash", {"command": "'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' --headless=new --screenshot=a.png file:///tmp/a.html"}))
        self.assertIsNone(self.hit("Bash", {"command": "rg -n createBrowserTab codex/"}))
        self.assertIsNone(self.hit("Bash", {"command": "open data/x.png"}))

    def test_hook_message_points_to_web_read(self):
        env = {"ODO_AGENT": "reply", "ODO_GUARD": "enforce", "ODO_GUARD_REPORT": "0", "ODO_DATA_DIR": tempfile.mkdtemp()}
        code, err = g.hook_main(json.dumps({"tool_name": "mcp__node_repl__js", "tool_input": {"code": "await cua.getApp('Google Chrome')"}}), env)
        self.assertEqual(code, 2)
        self.assertIn("web-read", err)
        with open(os.path.join(env["ODO_DATA_DIR"], "codex", "guard.jsonl"), encoding="utf-8") as f:
            self.assertIn("getApp", f.read())


class LocalBrowser(unittest.TestCase):
    def hit(self, tool, inp):
        h = g.check(tool, inp, REPO)
        return h[0] if h else None

    def test_adhoc_cdp_chrome_blocked(self):
        cmd = "'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' --headless=new --user-data-dir=/tmp/x --remote-debugging-port=19431 about:blank"
        self.assertEqual(self.hit("Bash", {"command": cmd}), "本机浏览器")

    def test_web_read_and_headless_screenshot_allowed(self):
        self.assertIsNone(self.hit("Bash", {"command": "python3 -m odo web-read 'https://t.17track.net/zh-cn#nums=EX1CN' --wait-text EX1CN"}))
        self.assertIsNone(self.hit("Bash", {"command": "'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' --headless=new --screenshot=a.png file:///tmp/a.html"}))


if __name__ == "__main__":
    unittest.main()
