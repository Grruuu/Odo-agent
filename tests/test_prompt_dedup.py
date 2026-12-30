"""续接不重复灌同一份东西。

12-02 统计：群聊续接每轮重读 22KB group-chat.md（一天 70 次）、复核续接每轮重读 review.md、私聊续接每轮重贴整张能力清单、
合并在办把同一段规矩贴 N 遍。这些读进来就留在对话里，后面每次调模型都再带一遍。
改法：没改就说不用重读，改了只贴改动；全新的对话照样给全。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import tempfile
import types
import unittest
from unittest import mock

from odo import codexreply as cr  # noqa: E402


def _ok(*a, **k):
    return types.SimpleNamespace(returncode=0, stdout="[]", stderr="")


class DocDeltaTest(unittest.TestCase):
    def test_any_file(self):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "codex"))
        p = os.path.join(root, "codex", "group-chat.md")
        open(p, "w").write("一\n二\n")
        r1 = cr.doc_rev("codex/group-chat.md", root)
        self.assertIn("不用重读", cr.doc_delta("codex/group-chat.md", r1, root)[0])
        self.assertIn("先重读 codex/group-chat.md", cr.doc_delta("codex/group-chat.md", None, root)[0])
        open(p, "w").write("一\n二改了\n")
        d = cr.doc_delta("codex/group-chat.md", r1, root)
        self.assertIn("只改了", d[0])
        self.assertIn("+二改了", d[1])
        # 别的系统仓库的手册是绝对路径
        self.assertTrue(cr.doc_rev(p, root))


def _patch_docs(tc):
    """发版包里不含 codex/（scripts/deploy-hub.sh），自备临时目录里的群聊/复核文档。"""
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "codex"))
    for rel in (cr.GROUP_DOC, cr.REVIEW_DOC):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
            f.write(f"# {rel}\n规矩\n")
    p = mock.patch.object(cr, "ROOT", root)
    p.start()
    tc.addCleanup(p.stop)


class VoiceDeltaTest(unittest.TestCase):
    """语气只在新开对话时进上下文：当天续聊的，中途改了要补给它"""

    def setUp(self):
        _patch_docs(self)
        self.voice = os.path.join(cr.ROOT, cr.VOICE_DOC)
        self._write("# 语气\n旧规矩\n")
        p = mock.patch.object(cr, "_state_path", return_value=os.path.join(cr.ROOT, "state.json"))
        p.start(); self.addCleanup(p.stop)

    def _write(self, text):
        with open(self.voice, "w", encoding="utf-8") as f:
            f.write(text)

    def _run(self, session, code=0):
        seen = []
        def fake(prompt, sess=None, *a, **k):
            seen.append(prompt)
            return code, sess or "th_new", "结果：已回复"
        with mock.patch.object(cr, "_run_codex", side_effect=fake):
            cr.run_codex("又有新消息了", session, dry=True, name="odo--回复--小满")
        return seen[0]

    def test_change_reaches_resumed_thread_once(self):
        self.assertTrue(self._run(None).startswith("又有新消息了"))   # 新对话：开发者指令里已经是最新的
        self.assertTrue(self._run("th_new").startswith("又有新消息了"))   # 没改不占字
        self._write("# 语气\n旧规矩\n别把他的话再说一遍\n")
        got = self._run("th_new")
        self.assertIn("+别把他的话再说一遍", got)
        self.assertIn("以这次的为准", got)
        self.assertIn("又有新消息了", got)
        self.assertNotIn("再说一遍", self._run("th_new"))   # 给过一次就不再贴

    def test_failed_round_gets_it_again(self):
        self._run(None)
        self._write("# 语气\n新规矩\n")
        self.assertIn("+新规矩", self._run("th_new", code=1))
        self.assertIn("+新规矩", self._run("th_new"))

    def test_thread_from_before_uses_version_of_its_day(self):
        import subprocess
        def git(*a, at=None):
            env = dict(os.environ, **({"GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at} if at else {}))
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cr.ROOT, env=env, check=True, capture_output=True)
        today = cr.datetime.datetime.now(cr._BJ).replace(hour=0, minute=0, second=0, microsecond=0)
        git("init", "-q"); git("add", cr.VOICE_DOC)
        git("commit", "-q", "-m", "旧", at=(today - cr.datetime.timedelta(hours=1)).isoformat())
        self._write("# 语气\n旧规矩\n今天加的\n")
        git("add", cr.VOICE_DOC); git("commit", "-q", "-m", "新", at=(today + cr.datetime.timedelta(seconds=1)).isoformat())
        cr.save_state(dict(cr.load_state(), thread_meta={"th_old": {"day": cr._today(), "ctx": 1}}))
        got = self._run("th_old")
        self.assertIn("+今天加的", got)
        self.assertNotIn("+旧规矩", got)

    def test_unknown_version_rereads(self):
        cr.save_state(dict(cr.load_state(), thread_meta={}))
        self.assertIn("先重读 " + cr.VOICE_DOC, self._run("th_gone"))

    def test_no_file_no_noise(self):
        os.remove(self.voice)
        self.assertTrue(self._run("th_gone").startswith("又有新消息了"))


class GroupPromptTest(unittest.TestCase):
    item = {"chat_id": "oc_g", "group_name": "群", "new": [], "recent": [], "waiting_sec": 60, "last_message_id": "om_1"}

    def setUp(self):
        _patch_docs(self)

    def test_resumed_unchanged_no_reread(self):
        rev = cr.doc_rev(cr.GROUP_DOC)
        it = dict(self.item, _docs_prev={cr.GROUP_DOC: rev})
        p = cr.build_group_prompt(it, resumed=True)
        self.assertIn("没改，不用重读", p)
        self.assertNotIn("先重读 codex/group-chat.md", p)
        self.assertEqual(it["_docs_cur"][cr.GROUP_DOC], rev)

    def test_resumed_unknown_rereads(self):
        p = cr.build_group_prompt(dict(self.item), resumed=True)
        self.assertIn("先重读 codex/group-chat.md", p)

    def test_first_round_records_version(self):
        it = dict(self.item)
        p = cr.build_group_prompt(it)
        self.assertIn("按 codex/group-chat.md 办", p)
        self.assertEqual(it["_docs_cur"][cr.GROUP_DOC], cr.doc_rev(cr.GROUP_DOC))


class ReviewPromptTest(unittest.TestCase):
    h = {"id": 7, "cmd": "send-note", "at": "12-02 10:00", "to": "oc_g", "params": {"text": "x"}}

    def setUp(self):
        _patch_docs(self)

    def test_resumed(self):
        same = cr.build_review_prompt(self.h, True, {cr.REVIEW_DOC: cr.doc_rev(cr.REVIEW_DOC)})
        self.assertIn("不用重读", same)
        self.assertIn("别拿上一条的结论套这一条", same)
        self.assertIn("先重读 codex/review.md", cr.build_review_prompt(self.h, True, {}))
        self.assertIn("先读 codex/review.md", cr.build_review_prompt(self.h))


class AbilitiesTest(unittest.TestCase):
    def lines(self, item, resumed):
        with mock.patch.object(cr, "odo", _ok), mock.patch.object(cr, "ability_index", return_value=["- odo-a：甲", "- odo-b：乙"]):
            return "\n".join(cr.background_lines(item, resumed=resumed))

    def test_resumed_same_list_not_repeated(self):
        it = {"chat_id": "oc_t", "name": "测试甲"}
        self.lines(it, False)
        rev = it["_abilities_cur"]
        again = self.lines({"chat_id": "oc_t", "name": "测试甲", "_abilities_prev": rev}, True)
        self.assertNotIn("- odo-a：甲", again)
        self.assertIn("系统已载入的 odo-* 技能", again)

    def test_new_thread_relies_on_loaded_skills(self):
        """新对话：Codex 开场已带整张 odo-* 技能清单，不再贴第二份（12-05）"""
        first = self.lines({"chat_id": "oc_t", "name": "测试甲"}, False)
        self.assertNotIn("- odo-a：甲", first)
        self.assertIn("系统已载入的 odo-* 技能", first)

    def test_resumed_list_changed_posts_latest(self):
        """续接中又收录了新能力：系统提示里的是旧清单，贴一次最新的"""
        again = self.lines({"chat_id": "oc_t", "name": "测试甲", "_abilities_prev": "old"}, True)
        self.assertIn("- odo-a：甲", again)


class HandleStateTest(unittest.TestCase):
    G = "oc_grp"

    def setUp(self):
        _patch_docs(self)

    def run_handle(self, st, results):
        item = {"chat_id": self.G, "last_message_id": "om_1", "reason": "group", "name": "群", "group_name": "群", "new": [],
                "recent": [], "waiting_sec": 60, "last_at": "12-02 10:00"}
        seen = []
        res = iter(results)

        def run(prompt, session, *a, **k):
            seen.append((prompt, session))
            return next(res)
        with mock.patch.multiple(cr, load_state=lambda: st, save_state=lambda s: None, run_codex=run, odo=_ok,
                                 record=lambda d: None, commit_notes=lambda *a: None, discover_followup=lambda *a: None,
                                 tell_owner=lambda *a, **k: None, fresh_session=lambda s, n: (s, n), effort_for=lambda i: "high"):
            cr.handle(item)
        return seen

    def test_second_round_skips_reread(self):
        st = {"chats": {}, "handled": {}, "retry": {}}
        self.run_handle(st, [(0, "t1", "结果：已回复｜办完")])
        self.assertEqual(st["chats"][self.G]["docs"][cr.GROUP_DOC], cr.doc_rev(cr.GROUP_DOC))
        st["handled"].clear()
        seen = self.run_handle(st, [(0, "t1", "结果：已回复｜办完")])
        self.assertEqual(seen[0][1], "t1")
        self.assertIn("不用重读", seen[0][0])

    def test_failed_round_rereads_next_time(self):
        st = {"chats": {self.G: {"session": "t1", "via": "app", "docs": None}}, "handled": {}, "retry": {}}
        seen = self.run_handle(st, [(0, "t1", "结果：已回复｜办完")])
        self.assertIn("先重读 codex/group-chat.md", seen[0][0])

    def test_occupied_thread_gets_full_prompt(self):
        """续接不上（code 2）另开一条：全新的对话给全文，不说「不用重读」"""
        st = {"chats": {self.G: {"session": "t1", "via": "app", "docs": {cr.GROUP_DOC: cr.doc_rev(cr.GROUP_DOC)}}},
              "handled": {}, "retry": {}}
        seen = self.run_handle(st, [(2, None, "占着"), (0, "t2", "结果：已回复｜办完")])
        self.assertIn("不用重读", seen[0][0])
        self.assertIsNone(seen[1][1])
        self.assertIn("按 codex/group-chat.md 办", seen[1][0])
        self.assertNotIn("不用重读", seen[1][0])


class TodoGroupTest(unittest.TestCase):
    def test_shared_rules_once_logs_each(self):
        base = dict(title="x", for_name="甲", chat_id="oc_1", waiting_on="w", done_when="d", next_bj="12-02 10:00", checks=2)
        g = [dict(base, id=1, title="一", logs=[{"at_bj": "12-01", "text": "进展A"}]),
             dict(base, id=2, title="二", logs=[{"at_bj": "12-01", "text": "进展B"}])]
        with mock.patch.object(cr, "_todo_decisions", return_value=[]):
            p = cr.build_person_todos_prompt(g)
        rule = next(l for l in p.splitlines() if l.startswith("**换个角度想**"))
        self.assertEqual(p.count(rule), 1)
        self.assertEqual(p.count("进展（刚从服务端取的"), 2)  # 小标题留在各件里
        self.assertIn("进展A", p)
        self.assertIn("进展B", p)
        self.assertIn("todo note 1 ", p)
        self.assertIn("todo note 2 ", p)


if __name__ == "__main__":
    unittest.main()
