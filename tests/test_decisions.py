"""已经定下来的事（decisions.py，主人 12-02）+ 问之前必须写查过哪儿（think --checked）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import codexreply, decisions, semantic, store, think  # noqa: E402

G = "oc_group_tts"


class DecisionTest(unittest.TestCase):
    def setUp(self):
        decisions._db().execute("DELETE FROM decisions")
        store.db().execute("DELETE FROM meta WHERE key LIKE 'think:%'")

    def test_add_list_replace_drop(self):
        a, same = decisions.add(f"小禾 {G}", "直播排期", "上午 9 点、晚上 8 点开播，开播 5 分钟后起排", "11-30 16:11 小禾：九点和八点开播")
        self.assertEqual(same, [])
        b, same = decisions.add(f"小禾 {G}", "直播排期", "开播 10 分钟后起排，一场 15 分钟、空 10 分钟，循环到下播",
                                "12-01 10:05 小禾：开播后 10 分钟按节奏循环", replaces=a)
        self.assertEqual(same, [], "顶掉的旧条目不再作数")
        got = decisions.listing("小禾")
        self.assertEqual([d["id"] for d in got], [b])
        self.assertEqual([d["id"] for d in decisions.listing(G)], [b], "按群 chat_id 也能查到")
        self.assertEqual(decisions.listing("阿简"), [])
        self.assertEqual(decisions.get(a)["status"], "replaced")
        c, same = decisions.add("小禾", "模板", "只复制已有活动改时间，别的不动", "11-30 16:11 小禾：模板已建好")
        decisions.drop(c, "事情结束")
        self.assertEqual([d["id"] for d in decisions.listing("小禾")], [b])
        self.assertEqual(len(decisions.listing("小禾", all=True)), 3)

    def test_same_topic_warns(self):
        decisions.add("小禾", "直播排期", "九点开播", "11-30 16:11 小禾：九点")
        _, same = decisions.add("小禾", "直播排期", "十点开播", "12-01 10:05 小禾：十点")
        self.assertEqual(len(same), 1, "同一件事两条都作数时提醒去顶掉旧的")

    def test_needs_quote_and_owner(self):
        with self.assertRaises(decisions.DecisionError):
            decisions.add("小禾", "直播排期", "十点开播", "她说的")  # 没日期没原话
        with self.assertRaises(decisions.DecisionError):
            decisions.add("", "直播排期", "十点开播", "12-01 10:05 小禾：十点")

    def test_prompt_carries_decisions(self):
        decisions.add(f"小禾 {G}", "模板", "只复制已有活动改时间", "11-30 16:11 小禾：模板已建好")
        with mock.patch.object(codexreply, "_background_rows", side_effect=lambda *a: decisions.listing(a[-1])):
            text = "\n".join(codexreply.decision_lines(["小禾"]))
            self.assertIn("只复制已有活动改时间", text)
            self.assertIn("别再问", text)
            self.assertEqual(codexreply.decision_lines(["阿简"]), [])
            t = {"id": 9, "for_name": "小禾", "chat_id": G, "watch": "", "title": "秒杀排期", "logs": []}
            self.assertIn("只复制已有活动改时间", "\n".join(codexreply._todo_decisions(t)))
        with mock.patch.object(codexreply, "_background_rows", return_value=None):
            self.assertIn("decision list", "\n".join(codexreply.decision_lines(["小禾"])), "没取到时让它自己查")


class TodoDecisionsTest(unittest.TestCase):
    """主人 12-21：跟进一件在办时，只带提的人说过的，物流答过的没带，照旧方案又去问物流"""
    seq = 0

    def setUp(self):
        decisions._db().execute("DELETE FROM decisions")

    @staticmethod
    def _rows(*a):
        p = dict(zip(a[2::2], a[3::2])) if "--with-about" not in a else None
        if p is None:
            return decisions.listing(with_about=True, limit=500)
        return decisions.listing(who=p.get("--who"), todo=p.get("--todo"), limit=int(p.get("--limit") or 30))

    def _todo(self, **kw):
        from odo import todos
        TodoDecisionsTest.seq += 1
        tid = todos.add(f"样品寄葡萄牙 {TodoDecisionsTest.seq}", "阿初", "等物流", store.now() + 3600, "寄出")
        return tid, {"id": tid, "for_name": "阿初", "title": "样品寄葡萄牙", "logs": [], **kw}

    def test_others_words_on_this_todo_are_carried(self):
        tid, t = self._todo()
        a, _ = decisions.add("阿初", "改走快线", "核好后改走快线", "12-17 17:02 阿初：改快线", kind="once", todo=tid)
        b, _ = decisions.add("阿俊 ou_aj", "公司没有税号", "快线要的税号公司没有，走慢线", "12-18 10:33 阿俊：公司没有", kind="once", todo=tid)
        c, _ = decisions.add("阿俊 ou_aj", "别的票", "那票走海运", "12-18 10:40 阿俊：海运", kind="once", todo=self._todo()[0])
        with mock.patch.object(codexreply, "_background_rows", side_effect=self._rows):
            text = "\n".join(codexreply._todo_decisions(t))
        self.assertIn("快线要的税号公司没有", text, "物流说的也带上")
        self.assertLess(text.index(f"#{b}"), text.index(f"#{a}"), "新的在前")
        self.assertEqual(text.count(f"#{a}〔"), 1, "提的人名下那段不重复")
        self.assertNotIn("那票走海运", text)

    def test_parent_and_open_children_included(self):
        tid, t = self._todo()
        kid, pid, old = self._todo()[0], self._todo()[0], self._todo()[0]
        for x, word in ((kid, "子项的话"), (pid, "主线的话"), (old, "收了的话")):
            decisions.add("阿俊", word, word, "12-18 10:33 阿俊：好", kind="once", todo=x)
        t.update(parent={"id": pid, "title": "主线"}, children=[{"id": kid, "status": "open"}, {"id": old, "status": "done"}])
        with mock.patch.object(codexreply, "_background_rows", side_effect=self._rows):
            text = "\n".join(codexreply._todo_own_decisions(t)[0])
        self.assertIn("子项的话", text)
        self.assertIn("主线的话", text)
        self.assertNotIn("收了的话", text)

    def test_cap_and_failed_fetch(self):
        tid, t = self._todo()
        for n in range(codexreply.TODO_DECISIONS_MAX + 3):
            decisions.add("阿俊", f"第{n}件", f"内容{n}", "12-18 10:33 阿俊：好", kind="once", todo=tid)
        with mock.patch.object(codexreply, "_background_rows", side_effect=self._rows):
            lines, shown = codexreply._todo_own_decisions(t)
        self.assertEqual(len(shown), codexreply.TODO_DECISIONS_MAX)
        self.assertTrue(any("另有 3 条" in x for x in lines))
        with mock.patch.object(codexreply, "_background_rows", return_value=None):
            self.assertIn(f"decision list --todo {tid}", "\n".join(codexreply._todo_own_decisions(t)[0]), "没取到时让它自己查")

    def test_add_lists_others_on_same_todo(self):
        import argparse
        tid, _ = self._todo()
        a, _ = decisions.add("阿初", "改走快线", "核好后改走快线", "12-17 17:02 阿初：改快线", kind="once", todo=tid)
        ap = argparse.ArgumentParser()
        decisions.add_parser(ap.add_subparsers(dest="cmd"))
        msg = decisions.main(ap.parse_args(["decision", "add", "--who", "阿俊", "--topic", "公司没有税号", "--text", "走慢线",
                                            "--said", "12-18 10:33 阿俊：公司没有", "--kind", "once", "--todo", str(tid)]))
        self.assertIn(f"#{a}【改走快线】", msg)
        self.assertIn("decision drop", msg)


class LongRulesTest(unittest.TestCase):
    """两周前定的规矩被几十条单票记录挤出开场，又拿老问题去问他"""

    def setUp(self):
        decisions._db().execute("DELETE FROM decisions")

    @staticmethod
    def _rows(*a):
        if "--with-about" in a:
            return decisions.listing(with_about=True, limit=500)
        return decisions.listing(who=a[a.index("--who") + 1], limit=int(a[a.index("--limit") + 1]) if "--limit" in a else 30)

    def _text(self, said, **kw):
        with mock.patch.object(codexreply, "_background_rows", side_effect=self._rows):
            return "\n".join(codexreply.decision_lines(["阿俊", "ou_aj"], text=said, **kw))

    def _fill(self, n=40):
        """n 条单票，压在长期规则上面"""
        r, _ = decisions.add("阿俊 ou_aj", "异常件查人", "异常件按运单号查销售单，再找建单人", "12-15 16:44 阿俊：按单号查", kind="rule")
        o, _ = decisions.add("阿俊 ou_aj", "改址", "改地址归客服", "12-15 16:50 阿俊：客服改", kind="owner", about="改址")
        once = [decisions.add("阿俊 ou_aj", f"第{i}票", f"仅 DD2612990{i:04d}，等付款", "12-16 10:00 阿俊：等付款", kind="once")[0] for i in range(n)]
        return r, o, once

    def test_long_rules_survive_many_tickets(self):
        r, o, once = self._fill()
        text = self._text("KD990000001 那票异常，换单号")
        self.assertIn(f"#{r}【异常件查人】", text)
        self.assertIn(f"#{o}〔分工〕", text)
        self.assertIn(f"#{once[-1]}〔", text, "最近几条单票还在")
        self.assertNotIn(f"#{once[0]}〔", text)
        self.assertEqual(text.count("〔本次〕"), codexreply.ONCE_RECENT)
        self.assertIn(f"另有 {len(once) - codexreply.ONCE_RECENT} 条只管别的单票的没列", text)
        self.assertIn("--kind once --limit 500", text, "写明怎么查")

    def test_ticket_in_question_comes_back(self):
        r, o, once = self._fill()
        self.assertIn(f"#{once[3]}〔", self._text("DD26129900003 付了吗"), "说到那票，再早也带上")
        old, _ = decisions.add("阿俊 ou_aj", "西班牙渠道", "Jonas 那票走快线", "12-14 10:00 阿俊：快线", kind="once")
        decisions._db().execute("UPDATE decisions SET id=-1 WHERE id=?", (old,))   # 排到最后
        self.assertIn("#-1〔", self._text("西班牙那个取到号了"))
        self.assertIn("#-1〔", self._text("jonas 的呢"))
        self.assertNotIn("#-1〔", self._text("英国那个取到号了"))

    def test_quoted_message_brings_its_todo(self):
        from odo import todos
        tid = todos.add("引用带出单票", "阿初", "等物流", store.now() + 3600, "寄出")
        a, _ = decisions.add("阿俊 ou_aj", "渠道", "走慢线", "12-14 10:00 阿俊：慢线", kind="once", todo=tid)
        self._fill()
        self.assertNotIn(f"#{a}〔", self._text("好了"))
        new = [{"text": "好了", "quoted": {"text": "这票今天能取号嘛"}, "quoted_todos": [{"id": tid, "parent_id": None}]}]
        self.assertIn(f"#{a}〔", self._text("好了", new=new))
        new = [{"text": "好了", "quoted": {"text": "DD26129900001 今天能取号嘛"}}]
        self.assertIn("DD26129900001，", self._text("好了", new=new), "引用那条里的单号也算")

    def test_too_many_long_rules_says_so(self):
        first, _ = decisions.add("阿俊 ou_aj", "老规矩", "巴厘岛走快线", "12-01 10:00 阿俊：快线", kind="rule", about="巴厘岛")
        for i in range(codexreply.LONG_MAX + 4):
            decisions.add("阿俊 ou_aj", f"规矩{i}", f"内容{i}", "12-02 10:00 阿俊：好", kind="rule")
        text = self._text("在吗")
        self.assertIn("另有 5 条以后照做的没列", text)
        self.assertNotIn("巴厘岛走快线", text)
        self.assertIn("巴厘岛走快线", self._text("巴厘岛那票"), "跟这次对得上的不被砍")

    def test_few_decisions_unchanged(self):
        a, _ = decisions.add("阿俊 ou_aj", "渠道", "走慢线", "12-14 10:00 阿俊：慢线", kind="once")
        text = self._text("在吗")
        self.assertIn(f"#{a}〔本次〕", text)
        self.assertNotIn("另有", text)


class DocRefsTest(unittest.TestCase):
    """决定作废了，经验里还写着照它走"""

    def test_after_drop_lists_lines(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "codex", "handbook"))
            with open(os.path.join(root, "codex", "pitfalls.md"), "w", encoding="utf-8") as f:
                f.write("| 巴厘岛 | 走快线 | 阿俊，决定 #675 |\n| 别的 | 决定 #6751 |\n在办 #675 不算\n")
            with open(os.path.join(root, "codex", "handbook", "x.md"), "w", encoding="utf-8") as f:
                f.write("（决定 #12、#675）\n")
            got = decisions.after(["decision", "drop", "675", "--reason", "被退了"], root)
            self.assertIn("codex/pitfalls.md:1", got)
            self.assertIn("codex/handbook/x.md:1", got)
            self.assertNotIn("pitfalls.md:2", got)
            self.assertNotIn("pitfalls.md:3", got)
            self.assertIn("pitfalls.md:1", decisions.after(["decision", "drop", "--reason", "3", "675"], root))
            self.assertIn("pitfalls.md:1", decisions.after(["decision", "add", "--who", "x", "--replaces", "675"], root))
            self.assertIn("pitfalls.md:1", decisions.after(["decision", "add", "--replaces=675"], root))
            for argv in (["decision", "drop", "9", "--reason", "x"], ["decision", "add", "--who", "x"], ["decision", "list"], ["todo", "drop", "675"]):
                self.assertEqual(decisions.after(argv, root), "")
        self.assertEqual(decisions.after(["decision", "drop", "675"], "/nonexistent"), "", "服务端没有手册，不出声")


class KindTest(unittest.TestCase):
    """本次 / 以后 / 分工三类；本次随在办作废；分工按事查，不管是谁说的"""
    def setUp(self):
        decisions._db().execute("DELETE FROM decisions")

    def test_guess_kind(self):
        a, _ = decisions.add("阿简", "本票渠道", "本票走香港U记", "12-10 17:49 阿简：U记")
        b, _ = decisions.add("阿简", "扣仓", "推广送样单都扣独立站HWS", "12-01 17:08 阿简：都走HWS")
        self.assertEqual(decisions.get(a)["kind"], "once")
        self.assertEqual(decisions.get(b)["kind"], "rule")
        with self.assertRaises(decisions.DecisionError):   # 写了 about 不写类别：原来静默记成分工
            decisions.add("小岛", "Q9 分货", "Q9 归满月", "12-10 15:33 小岛：Q9是满月负责", about="Q9")
        with self.assertRaises(decisions.DecisionError):
            decisions.add("小岛", "分货", "归满月", "12-10 15:33 小岛：…", kind="owner")  # 分工没写按什么查
        with self.assertRaises(decisions.DecisionError):
            decisions.add("小岛", "分货", "归满月", "12-10 15:33 小岛：…", kind="rule", todo=3)

    def test_once_expires_with_todo(self):
        from odo import todos
        tid = todos.add("测试本次作废", "阿简", "等物流", store.now() + 3600, "物流回了")
        a, _ = decisions.add("阿简", "本票渠道", "本票走香港U记", "12-10 17:49 阿简：U记", kind="once", todo=tid)
        b, _ = decisions.add("阿简", "扣仓", "推广送样单都扣独立站HWS", "12-01 17:08 阿简：都走HWS", kind="rule")
        self.assertEqual({d["id"] for d in decisions.listing("阿简")}, {a, b})
        todos.close(tid, "物流回了")
        self.assertEqual([d["id"] for d in decisions.listing("阿简")], [b], "在办关了，本次跟着作废")
        self.assertEqual(decisions.get(a)["status"], "expired")

    def test_once_without_todo_expires_later(self):
        a, _ = decisions.add("阿简", "本票渠道", "本票走香港U记", "12-10 17:49 阿简：U记")
        decisions._db().execute("UPDATE decisions SET created_at=? WHERE id=?", (store.now() - 15 * 86400, a))
        self.assertEqual(decisions.listing("阿简"), [])
        self.assertEqual(decisions.get(a)["status"], "expired")

    def test_owner_found_by_thing_not_person(self):
        c, _ = decisions.add("小岛 ou_xd", "Q9 分货", "Q9 无云台款归 GTM 满月", "12-10 15:33 小岛：Q9是满月负责", kind="owner", about="Q9 TT43")
        decisions.add("小岛 ou_xd", "扣仓", "都扣HWS", "12-01 17:08 小岛：HWS")
        self.assertEqual([d["id"] for d in decisions.listing(kind="owner", about="q9")], [c])
        self.assertEqual([d["id"] for d in decisions.owners_in("帮我问下 Q9 北美能分几件")], [c])
        self.assertEqual(decisions.owners_in("帮我问下 XK101 能分几件"), [])
        with mock.patch.object(codexreply, "_background_rows",
                               side_effect=lambda *a: [] if "--who" in a else decisions.listing(kind="owner", limit=500)):
            lines = codexreply.decision_lines(["阿初", "ou_ac"], text="Q9 北美能分几件")
        self.assertTrue(any("#%d" % c in x and "分工" in x for x in lines), "替阿初办 Q9，也带上小岛说的分工")

    def test_rule_with_about_follows_the_thing(self):
        """主人 12-17：物流同事定的渠道规矩只挂在他名下，替别的同事寄件选渠道时看不到"""
        r, _ = decisions.add("阿俊 ou_aj", "巴厘岛渠道", "巴厘岛带电灯走顺丰航空件-特货", "12-17 14:50 阿俊：选这个便宜点",
                             kind="rule", about="巴厘岛 印尼+寄")
        self.assertEqual(decisions.get(r)["kind"], "rule", "写了 --kind rule 的 about 不改成分工")
        plain, _ = decisions.add("阿俊 ou_aj", "回复方式", "先私聊再进群", "12-01 10:00 阿俊：私聊我")
        o, _ = decisions.add("小岛 ou_xd", "Q9 分货", "Q9 归满月", "12-10 15:33 小岛：Q9是满月负责", kind="owner", about="Q9")
        with self.assertRaises(decisions.DecisionError):
            decisions.add("阿俊", "本票", "本票走顺丰", "12-17 14:50 阿俊：这票走顺丰", kind="once", about="印尼+寄")
        self.assertEqual({d["id"] for d in decisions.listing(with_about=True)}, {r, o}, "没写 about 的规矩不按事带")
        self.assertEqual([d["id"] for d in decisions.owners_in("巴厘岛 Q9", decisions.listing(with_about=True))], [o], "分工清单里不混规矩")
        rows = lambda *a: [] if "--who" in a else decisions.listing(with_about=True, limit=500)
        with mock.patch.object(codexreply, "_background_rows", side_effect=rows):
            text = "\n".join(codexreply.decision_lines(["阿初", "ou_ac"], text="客户在印尼巴厘岛，赶紧发"))
            self.assertIn("顺丰航空件-特货", text)
            self.assertIn("阿俊 定的", text)
            self.assertNotIn("先私聊再进群", text)
            self.assertNotIn("分工", text)
            self.assertNotIn("顺丰", "\n".join(codexreply.decision_lines(["阿初"], text="寄去泰国")))
        # 回立规矩的本人时已在上面那段，不重复
        with mock.patch.object(codexreply, "_background_rows",
                               side_effect=lambda *a: decisions.listing(a[-1]) if "--who" in a else decisions.listing(with_about=True, limit=500)):
            text = "\n".join(codexreply.decision_lines(["阿俊"], text="印尼那票"))
            self.assertEqual(text.count("顺丰航空件-特货"), 1)

    def test_rules_ranked_by_matched_words(self):
        """泛词（「报价」）只沾一个的别挤掉对得最准的（试跑时泛的报价规矩把印尼渠道挤出了前 8 条）"""
        best, _ = decisions.add("阿俊", "印尼渠道", "印尼带电走U记", "12-11 18:42 阿俊：U记", kind="rule", about="印尼+寄 巴厘岛 带电")
        for n in range(3):
            decisions.add("阿芝", f"报价{n}", f"原表新线路{n}", "12-04 11:25 阿芝：新增", kind="rule", about="原表线路")
        got = decisions.about_in("巴厘岛带电那票等原表线路", decisions.listing(with_about=True))
        self.assertEqual(got[0]["id"], best)
        self.assertEqual(len(got), 4)

    def test_private_reply_matches_open_todos(self):
        """他这次只说「赶紧发」，国家写在他的在办里，也要带上"""
        decisions.add("阿俊 ou_aj", "巴厘岛渠道", "巴厘岛带电灯走顺丰航空件-特货", "12-17 14:50 阿俊：选这个", kind="rule", about="巴厘岛")
        seen = {}
        def fake(keys, heading=None, text=None, background=None, pre=None, **kw):
            seen["text"] = f"{text} {background}"
            return []
        item = {"name": "阿初", "open_id": "ou_ac", "chat_id": "oc_ac", "new": [{"text": "赶紧发"}]}
        with mock.patch.object(codexreply, "todo_items", return_value=["- #7 Richi 寄巴厘岛灯｜等渠道"]), \
             mock.patch.object(codexreply, "decision_lines", side_effect=fake), \
             mock.patch.object(codexreply, "_background_rows", return_value=[]):
            try:
                codexreply.background_lines(item)
            except Exception:
                pass
        self.assertIn("巴厘岛", seen.get("text") or "")

    def test_discover_uses_source_group(self):
        """主动发现：群里别人定的规矩、群里前面聊到的事都要带上；平常私聊不拿 recent 去对"""
        decisions.add("阿木 oc_qun", "补单时间", "补单当天 16:00 前建好", "12-18 10:00 阿木：四点前", kind="rule")
        decisions.add("阿俊 ou_aj", "巴厘岛渠道", "巴厘岛带电灯走顺丰航空件-特货", "12-17 14:50 阿俊：选这个", kind="rule", about="巴厘岛")
        item = {"reason": "discover", "as_reason": "message", "name": "阿初", "open_id": "ou_ac", "chat_id": "oc_ac",
                "group_id": "oc_qun", "group_name": "补单群", "system": "oms",
                "new": [{"at": "10:05", "from": "阿木", "open_id": "ou_am", "message_id": "om_d", "text": "手工建单吧"}],
                "recent": [{"at": "10:01", "who": "阿木", "text": "巴厘岛那盏灯"}], "dm_recent": []}
        def rows(*args):
            if args[0] != "decision":
                return []
            return decisions.listing(with_about=True) if "--with-about" in args else decisions.listing(who=args[args.index("--who") + 1])
        with mock.patch.object(codexreply, "todo_items", return_value=[]), mock.patch.object(codexreply, "_background_rows", side_effect=rows):
            text = codexreply.build_prompt(item)
            self.assertIn("16:00 前建好", text)
            self.assertIn("顺丰", text)
            self.assertNotIn("顺丰", "\n".join(codexreply.background_lines({k: v for k, v in item.items() if k != "group_id"})))


class CheckedTest(unittest.TestCase):
    CARD = dict(need="她要排期", block="开始时间", unasked="无", say="问开始时间")

    def setUp(self):
        store.db().execute("DELETE FROM meta WHERE key LIKE 'think:%'")

    def test_asking_needs_checked(self):
        with self.assertRaises(ValueError) as e:
            think.save("oc_x", "codex", intent="ask_decision", **self.CARD)
        self.assertIn("--checked", str(e.exception))
        think.save("oc_x", "codex", intent="ask_decision", checked="decision list 没有；她 12-01 原话没说周末", **self.CARD)
        self.assertTrue(think.latest("oc_x")["checked"])
        think.save("oc_y", "codex", intent="result", **self.CARD)  # 报结果不用写

    def test_send_flags_card_without_checked(self):
        card = dict(self.CARD, at=store.now())
        got = semantic.validate_send("开始时间你定一下？", intent="ask_decision", think_card=card)
        self.assertTrue(any("--checked" in p for p in got), got)
        self.assertEqual([p for p in semantic.validate_send("开始时间你定一下？", intent="ask_decision",
                                                             think_card=dict(card, checked="查过已定的事和她的原话，都没说"))
                          if "--checked" in p], [])
        self.assertEqual([p for p in semantic.validate_send("排好啦", intent="result", think_card=card) if "--checked" in p], [])


if __name__ == "__main__":
    unittest.main()


class AboutMatchTest(unittest.TestCase):
    """子串匹配 + 只能「任一个」时，一句「在吗」会带进 10 条别的部门的规矩"""

    def setUp(self):
        decisions._db().execute("DELETE FROM decisions")

    def hits(self, about, text):
        return decisions.about_hits({"about": about}, text.lower())

    def test_ascii_whole_word(self):
        self.assertFalse(self.hits("印尼+DHL", "印尼那边 DHLX20261024 寄了吗"), "DHL 不撞 DHLX 单号")
        self.assertTrue(self.hits("印尼+KOL", "印尼KOL 查重"))
        self.assertFalse(self.hits("POD 签收证明", "这个 tripod 什么时候到"), "POD 不撞 tripod")
        self.assertTrue(self.hits("POD", "要一下 POD"))
        self.assertFalse(self.hits("Yuguo9", "Yuguo95 账户"))
        self.assertTrue(self.hits("TK275", "TK275B 能分几件"), "数字结尾的 SKU 后面跟款式字母也算")
        self.assertFalse(self.hits("TK275", "TK2750"))

    def test_plus_means_all(self):
        self.assertFalse(self.hits("欧中非+视频", "北美视频登记一下"))
        self.assertEqual(self.hits("欧中非+视频", "欧中非的视频在哪看"), 2)
        self.assertEqual(self.hits("欧中非+视频 Vera+视频", "欧中非的视频 Vera 说了"), 4)

    def test_generic_rejected(self):
        for bad in ("amazon", "erp 报关", "印尼", "IG", "09", "渠道 报价"):
            with self.assertRaises(decisions.DecisionError, msg=bad):
                decisions.add("阿俊", "x", "y", "12-17 10:00 阿俊：好", kind="rule", about=bad)
        decisions.add("阿俊", "x", "y", "12-17 10:00 阿俊：好", kind="rule", about="amazon+重发 报关+材质")

    def test_edit_keeps_id_and_time(self):
        r, _ = decisions.add("阿俊", "印尼渠道", "印尼走U记", "12-11 18:42 阿俊：U记", kind="rule", about="巴厘岛")
        decisions._db().execute("UPDATE decisions SET created_at=1 WHERE id=?", (r,))
        d = decisions.edit(r, about="巴厘岛 印尼+寄")
        self.assertEqual((d["id"], d["created_at"], d["about"]), (r, 1, "巴厘岛 印尼+寄"))
        with self.assertRaises(decisions.DecisionError):
            decisions.edit(r, about="印尼")
        self.assertIsNone(decisions.edit(r, about="")["about"])
        o, _ = decisions.add("小岛", "Q9", "Q9 归满月", "12-10 15:33 小岛：Q9", kind="owner", about="Q9")
        with self.assertRaises(decisions.DecisionError):
            decisions.edit(o, about="")

    def test_background_only_tops_up(self):
        """这次的消息对上的在前；只在他的在办里对上的最多补 BACKGROUND_MAX 条"""
        now = [decisions.add("阿芝", f"凯鑫{n}", f"凯鑫规矩{n}", "12-04 11:25 阿芝：好", kind="rule", about="凯鑫")[0] for n in range(2)]
        bg = [decisions.add("阿俊", f"巴厘岛{n}", f"巴厘岛规矩{n}", "12-04 11:25 阿俊：好", kind="rule", about="巴厘岛")[0] for n in range(6)]
        rows = lambda *a: [] if "--who" in a else decisions.listing(with_about=True, limit=500)
        with mock.patch.object(codexreply, "_background_rows", side_effect=rows):
            text = "\n".join(codexreply.decision_lines(["阿初"], text="在吗", background="#7 Richi 寄巴厘岛灯"))
            self.assertEqual(sum(f"#{i}" in text for i in bg), codexreply.BACKGROUND_MAX)
            text = "\n".join(codexreply.decision_lines(["阿初"], text="凯鑫那批呢", background="#7 Richi 寄巴厘岛灯"))
            self.assertTrue(all(f"#{i}" in text for i in now))
            self.assertEqual(sum(f"#{i}" in text for i in bg), codexreply.BACKGROUND_MAX)
