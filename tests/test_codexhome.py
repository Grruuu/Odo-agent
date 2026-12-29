"""codexhome.py：Odo 自己的 Codex 目录（主人 12-01）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import tempfile
import unittest
from unittest import mock

from odo import codexhome as ch, codexreply as r  # noqa: E402


class CodexHomeTest(unittest.TestCase):
    def test_ensure_links_and_reports_split(self):
        with tempfile.TemporaryDirectory() as d:
            src, home = os.path.join(d, "a"), os.path.join(d, "b")
            os.makedirs(os.path.join(src, "skills"))
            open(os.path.join(src, "auth.json"), "w").close()
            self.assertEqual(ch.ensure(home, src), [])
            self.assertEqual(os.readlink(os.path.join(home, "auth.json")), os.path.join(src, "auth.json"))
            self.assertFalse(os.path.lexists(os.path.join(home, "sessions")))
            os.remove(os.path.join(home, "auth.json"))
            open(os.path.join(home, "auth.json"), "w").close()  # 被换成了独立文件：报出来，不动它
            self.assertEqual(ch.ensure(home, src), ["auth.json"])
            self.assertFalse(os.path.islink(os.path.join(home, "auth.json")))

    def test_agents_md_is_odo_own_short_version(self):
        with tempfile.TemporaryDirectory() as d:
            src, home = os.path.join(d, "a"), os.path.join(d, "b")
            os.makedirs(src)
            os.makedirs(home)
            open(os.path.join(src, "AGENTS.md"), "w").close()
            os.symlink(os.path.join(src, "AGENTS.md"), os.path.join(home, "AGENTS.md"))  # 12-03 以前链到主人的 ~/.codex
            self.assertEqual(ch.ensure(home, src), [])
            self.assertEqual(os.readlink(os.path.join(home, "AGENTS.md")), ch.AGENTS)
            self.assertTrue(os.path.exists(ch.AGENTS))
            os.remove(os.path.join(home, "AGENTS.md"))
            open(os.path.join(home, "AGENTS.md"), "w").close()  # 有人手改成了独立文件：报出来，不动它
            self.assertEqual(ch.ensure(home, src), ["AGENTS.md"])

    def test_own_hooks_replace_shared_link(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            src, home = os.path.join(d, "a"), os.path.join(d, "b")
            os.makedirs(src)
            with open(os.path.join(src, "hooks.json"), "w") as f:
                f.write('{"hooks": {}}')
            os.makedirs(home)
            os.symlink(os.path.join(src, "hooks.json"), os.path.join(home, "hooks.json"))  # 12-01 以前是软链
            self.assertEqual(ch.ensure(home, src), [])
            p = os.path.join(home, "hooks.json")
            self.assertFalse(os.path.islink(p))
            cmd = json.load(open(p))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertIn("guard.py", cmd)
            self.assertEqual(open(os.path.join(src, "hooks.json")).read(), '{"hooks": {}}')  # 主人那份不动

    def test_set_trust_only_touches_its_table(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.toml")
            with open(p, "w") as f:
                f.write('model = "x"\n\n[features]\nhooks = true\n')
            ch.set_trust(p, "/h/hooks.json:pre_tool_use:0:0", "sha256:aa")
            ch.set_trust(p, "/h/hooks.json:pre_tool_use:0:0", "sha256:bb")  # 守卫改了，hash 换新
            text = open(p).read()
            self.assertEqual(text.count('[hooks.state."/h/hooks.json:pre_tool_use:0:0"]'), 1)
            self.assertIn('trusted_hash = "sha256:bb"', text)
            self.assertNotIn("sha256:aa", text)
            self.assertTrue(text.startswith('model = "x"\n\n[features]\nhooks = true\n'))

    def test_bundled_plugins_come_along(self):
        from odo import codexapp
        with mock.patch.object(codexapp, "_Conn") as m:
            codexapp.connect("codex", {"CODEX_HOME": ch.HOME}, ".")
            codexapp.connect("codex", {}, ".")
        argv = m.call_args_list[0][0][0]
        self.assertTrue(any(ch.HOME + "/.tmp/bundled-marketplaces" in a for a in argv))
        self.assertEqual(m.call_args_list[1][0][0], ["codex", "app-server"])

    def test_codex_runs_in_own_home(self):
        with mock.patch("odo.codexapp.run_turn", return_value=(0, "t", "ok")) as m:
            r._run_codex("p")
        self.assertEqual(m.call_args[0][2]["CODEX_HOME"], ch.HOME)

    def test_args_turn_off_unused_skills_plugins_mcp(self):
        """代回用不到的个人技能、插件、MCP 启动时关掉；config.toml 照样共享，主人原来关掉的技能也要带上（-c 会整个替换数组）"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "skills", "lark-im"))
            open(os.path.join(d, "skills", "lark-im", "SKILL.md"), "w").close()
            os.makedirs(os.path.join(d, "skills", "empty"))
            cfg = os.path.join(d, "config.toml")
            with open(cfg, "w") as f:
                f.write('[[skills.config]]\npath = "/u/hatch-pet/SKILL.md"\nenabled = false\n\n[[skills.config]]\npath = "/u/keep/SKILL.md"\nenabled = true\n')
            argv = ch.args("/h", skills_src=os.path.join(d, "skills"), user_config=cfg)
        joined = " ".join(argv)
        self.assertNotIn("mcp_servers.crm-ops", joined)
        sk = argv[argv.index(next(a for a in argv if a.startswith("skills.config=")))]
        self.assertIn('{path="/u/hatch-pet/SKILL.md",enabled=false}', sk)
        self.assertIn(os.path.join(d, "skills", "lark-im", "SKILL.md"), sk)
        self.assertNotIn("keep", sk)
        self.assertNotIn("empty", sk)
        self.assertEqual(argv[:2], ["-c", 'marketplaces.openai-bundled.source="/h/.tmp/bundled-marketplaces/openai-bundled"'])

    def test_args_pin_local_pool_even_when_desktop_is_direct(self):
        """桌面端切成纯直连（config.toml 无 openai_base_url）时，配了模型代理的代回和专业 Agent 仍走自己配的本机代理。"""
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.toml")
            with open(cfg, "w") as f:
                f.write('model = "gpt-6.3-astra"\n')
            with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(ch.botconfig, "MODEL_PROXY", "127.0.0.1:10100"):
                os.environ.pop("ODO_CODEX_BASE_URL", None)
                os.environ.pop("ODO_CODEX_PROXY", None)
                argv = ch.args("/h", skills_src="/nonexistent", user_config=cfg)
                a_argv = ch.agent_args("/ha", user_config=cfg, skills_src="/nonexistent")
        for out in (argv, a_argv):
            self.assertIn('openai_base_url="http://127.0.0.1:10100/v1"', out)
            self.assertIn('experimental_realtime_ws_base_url="http://127.0.0.1:10100/v1"', out)

    def test_proxy_base_url_env_overrides(self):
        with mock.patch.dict(os.environ, {"ODO_CODEX_PROXY": "127.0.0.1:19999"}):
            os.environ.pop("ODO_CODEX_BASE_URL", None)
            self.assertEqual(ch.proxy_base_url(), "http://127.0.0.1:19999/v1")
        with mock.patch.dict(os.environ, {"ODO_CODEX_BASE_URL": "http://127.0.0.1:18888/v1/"}):
            self.assertEqual(ch.proxy_base_url(), "http://127.0.0.1:18888/v1")
        with mock.patch.dict(os.environ, {"ODO_CODEX_PROXY": "direct"}):
            os.environ.pop("ODO_CODEX_BASE_URL", None)
            self.assertEqual(ch.proxy_base_url(), "")
            argv = ch.args("/h", skills_src="/nonexistent", user_config="/nonexistent")
            self.assertFalse(any(a.startswith("openai_base_url=") for a in argv))


if __name__ == "__main__":
    unittest.main()
