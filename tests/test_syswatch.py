"""syswatch.py：在办等系统里的单子变，本机代回进程查到变了就叫起来（主人 12-03）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import subprocess
import unittest
from unittest import mock

from odo import store, syswatch, todos  # noqa: E402

T = "CG-2031"


def _info(*tasks):
    return {"query": T, "found": len(tasks), "tasks": [dict(task_id=f"t{i}", group="其他", status=s, current_step=c, next_step=None, cancelled=None)
                                                     for i, (s, c) in enumerate(tasks)]}


class SysWatchTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM todos")
        store.db().execute("DELETE FROM todo_logs")
        try:
            _os.remove(syswatch._state_path())
        except OSError:
            pass
        self.calls, self.probe, self.probes = [], {}, []
        p = mock.patch("odo.systems.all_systems", return_value={"oms": {"label": "示例系统", "watch_cmd": "echo '{}'"}})
        p.start()
        self.addCleanup(p.stop)

    def _add(self, watch):
        return todos.add(title="小鹿这票发货详情限流", for_name="小鹿", waiting="这票在示例系统里建单完成", next_at=store.now() + 86400,
                         done_when="建成并告诉小鹿", goal="小鹿能接着发货", deliver_to="小鹿", watch=watch)

    def run_odo(self, *args):
        self.calls.append(args)
        if args[:2] == ("todo", "list"):
            return subprocess.CompletedProcess(args, 0, json.dumps([dict(r) for r in todos.listing()]), "")
        if args[:2] == ("todo", "note"):
            kw = dict(zip(args[3::2], args[4::2]))
            todos.note(int(args[2]), kw["--text"], next_at=todos.parse_when(kw["--next"]) if "--next" in kw else None,
                       shipped=kw.get("--shipped"), ship_sync=json.loads(kw["--ship-sync"]) if "--ship-sync" in kw else None)
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ("todo", "beat"):
            ids, dark = (args[2:args.index("--blind")], args[args.index("--blind") + 1:]) if "--blind" in args else (args[2:], ())
            todos.watch_beat([int(x) for x in ids], blind=[int(x) for x in dark])
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "watch-probe":
            self.probes.append(args)
            d = self.probe.get(args[2] if args[1] == "mail" else args[args.index("--record") + 1])
            return subprocess.CompletedProcess(args, 0 if d else 1, json.dumps(d or {"ok": False, "why": "读不了"}, ensure_ascii=False), "")
        raise AssertionError(args)

    def _quiet(self, now, **kw):
        return syswatch.tick(self.run_odo, now, log=lambda *_: None, **kw)

    def test_parse_watch_system(self):
        w = json.loads(todos.parse_watch([f"oms|{T}", "oc_g|ou_a|好了"], 1))
        self.assertEqual(w["rules"][0], {"type": "oms", "ticket": T})
        with self.assertRaises(todos.TodoError):
            todos.parse_watch(["oms|随便写"], 1)

    def test_wake_on_change_only(self):
        tid = self._add([f"oms|{T}"])
        now = store.now()
        state = {"info": _info()}
        fetch = lambda kind, ticket: state["info"]  # noqa: E731
        self.assertEqual(syswatch.tick(self.run_odo, now, fetch=fetch, log=lambda *_: None), [])   # 第一次只记下
        self.assertEqual(syswatch.tick(self.run_odo, now + 60, fetch=fetch, log=lambda *_: None), [])  # 没到间隔不查
        self.assertEqual(syswatch.tick(self.run_odo, now + 400, fetch=fetch, log=lambda *_: None), [])  # 没变不叫
        state["info"] = _info(("validated", "读取送达时段"))
        self.assertEqual(syswatch.tick(self.run_odo, now + 800, fetch=fetch, log=lambda *_: None), [tid])
        r = todos.get(tid)
        self.assertLessEqual(r["next_at"], store.now())
        self.assertIn("读取送达时段", todos.logs(tid)[-1]["text"])

    def test_skip_while_codex_checking_and_failed_fetch(self):
        tid = self._add([f"oms|{T}"])
        now = store.now()
        syswatch.tick(self.run_odo, now, fetch=lambda k, t: _info(), log=lambda *_: None)
        store.db().execute("UPDATE todos SET checking_until=? WHERE id=?", (now + 9999, tid))
        self.assertEqual(syswatch.tick(self.run_odo, now + 400, fetch=lambda k, t: _info(("succeeded", None)), log=lambda *_: None), [])
        store.db().execute("UPDATE todos SET checking_until=NULL WHERE id=?", (tid,))
        self.assertEqual(syswatch.tick(self.run_odo, now + 800, fetch=lambda k, t: None, log=lambda *_: None), [])  # 查不成不算变
        self.assertEqual(syswatch.tick(self.run_odo, now + 1200, fetch=lambda k, t: _info(("succeeded", None)), log=lambda *_: None), [tid])

    def test_chat_rules_ignore_system_rules(self):
        """hub 上按群消息叫的那套不碰 oms 规则"""
        tid = self._add([f"oms|{T}"])
        w = json.loads(todos.get(tid)["watch"])
        with store.tx() as c:
            self.assertEqual(todos._watched(c, w), [])

    # ---- 给某个系统单独定规矩：CONFIRM、EVERY / PIPE_EVERY 这几张登记表 ----

    def test_confirm_kind_needs_two_same_reads(self):
        """登记进 CONFIRM 的系统（偶尔读不全的）：连着两次查到同一个新状态才叫；等确认的那次下一趟就查，不等满间隔"""
        tid = self._add([f"oms|{T}"])
        now = store.now()
        state, n = {"info": _info(("running", "待审核"))}, []

        def fetch(kind, ticket):
            n.append(ticket)
            return state["info"]

        def q(t):
            return syswatch.tick(self.run_odo, t, fetch=fetch, log=lambda *_: None)
        with mock.patch.object(syswatch, "CONFIRM", {"oms"}), mock.patch.dict(syswatch.EVERY, {"oms": 3600}):
            self.assertEqual(q(now), [])                                 # 第一次只记下
            state["info"] = _info(("running", None))                     # 这次当前步骤没读到
            self.assertEqual(q(now + 1300), [])                          # 没到一小时不查
            self.assertEqual(len(n), 1)
            self.assertEqual(q(now + 3700), [])                          # 先记着，不叫
            state["info"] = _info(("running", "待审核"))
            self.assertEqual(q(now + 4100), [])                          # 下一趟读全了、和原来一样：不算变
            self.assertEqual(len(n), 3, "等确认的那次不等满一小时")
            self.assertEqual(q(now + 6000), [])                          # 没到一小时不查
            self.assertEqual(len(n), 3)
            state["info"] = _info(("succeeded", None))
            self.assertEqual(q(now + 7800), [])
            self.assertEqual(q(now + 8200), [tid])                       # 连着两次都是已完成
        self.assertIn("示例系统", todos.logs(tid)[-1]["text"])
        self.assertIn("在系统里变了", todos.logs(tid)[-1]["text"])

    def test_pipeline_todos_can_keep_a_shorter_interval(self):
        """流水线管的在办（提的人正等着回填）可以比只是盯着的查得勤（主人 12-09）；没登记的系统每趟都查"""
        with mock.patch.dict(syswatch.EVERY, {"oms": 3600}), mock.patch.dict(syswatch.PIPE_EVERY, {"oms": 1200}):
            self.assertEqual(syswatch.every("oms"), 3600)
            self.assertEqual(syswatch.every("oms", {"tool": "ship"}), 1200)
            self.assertEqual(syswatch.every("mail", {"tool": "ship"}), syswatch.EVERY["mail"])
        self.assertEqual(syswatch.every("oms"), syswatch.INTERVAL)

    def test_rule_user_wins_and_no_user_is_skipped(self):
        kw = dict(waiting="对方回信", next_at=store.now() + 86400, done_when="回了")
        a = todos.add(title="替阿澄看小唐的往来", for_name="阿澄", for_open_id="ou_acheng", watch=["mail|th3124|ou_xiaotang"], **kw)
        b = todos.add(title="没写是谁的", for_name="群里", watch=["mail|th3124"], **kw)
        self.probe["th3124"] = {"ok": True, "last_in_id": 10, "last_in_at": "2026-12-08 10:00", "last_in_from": "pat@x.com"}
        self._quiet(store.now())
        self.assertEqual([c[c.index("--user") + 1] for c in self.probes], ["ou_xiaotang"])
        self.assertIn("sys_ok", json.loads(todos.get(a)["watch"]))
        self.assertNotIn("sys_ok", json.loads(todos.get(b)["watch"]), "查不了的不能报成在盯")

    # ---- 邮件回信、表格这一行也能盯（走服务端的只读探针）----

    def test_parse_watch_mail_and_sheet(self):
        w = json.loads(todos.parse_watch(["mail|th3124", "mail|th0088|ou_cy", "sheet|bascnAAAAAAAA|tblBBBBBB|recAAAAAA1|运单号, 发货状态",
                                          "sheet|bascnAAAAAAAA|tblBBBBBB|recAAAAAA2|签收|ou_xiaotang"], 1))
        self.assertEqual(w["rules"], [
            {"type": "mail", "ticket": "th3124"}, {"type": "mail", "ticket": "th0088", "user": "ou_cy"},
            {"type": "sheet", "ticket": "recAAAAAA1", "app": "bascnAAAAAAAA", "table": "tblBBBBBB", "fields": ["运单号", "发货状态"]},
            {"type": "sheet", "ticket": "recAAAAAA2", "app": "bascnAAAAAAAA", "table": "tblBBBBBB", "fields": ["签收"], "user": "ou_xiaotang"}])
        for bad in ("mail|hana@x.com", "mail|th3124|cy", "sheet|https://x.feishu.cn/base/abc?table=tbl1|recAAAAAA1|运单号",
                    "sheet|bascnAAAAAAAA|tblBBBBBB|recAAAAAA1", "sheet|bascnAAAAAAAA|tblBBBBBB|recAAAAAA1|a,b,c,d,e,f"):
            with self.assertRaises(todos.TodoError, msg=bad):
                todos.parse_watch([bad], 1)

    def test_mail_wakes_on_new_incoming_and_tells_probe_what_it_saw(self):
        tid = todos.add(title="等 Hana 回档期", for_name="阿澄", for_open_id="ou_acheng", waiting="Hana 在原线程回信", next_at=store.now() + 86400,
                        done_when="拿到档期告诉阿澄", watch=["mail|th3124"])
        now = store.now()
        self.probe["th3124"] = {"ok": True, "last_in_id": 10, "last_in_at": "2026-12-08 10:00", "last_in_from": "hana@x.com", "subject": "Re: sample"}
        self.assertEqual(self._quiet(now), [])
        self.assertNotIn("--seen", self.probes[-1], "第一次没有上次")
        self.assertEqual(self.probes[-1][:5], ("watch-probe", "mail", "th3124", "--user", "ou_acheng"))
        self.assertEqual(self._quiet(now + 700), [])
        self.assertEqual(self.probes[-1][-2:], ("--seen", "10"))
        self.probe["th3124"] = {**self.probe["th3124"], "last_in_id": 13, "last_in_at": "2026-12-09 21:30"}
        self.assertEqual(self._quiet(now + 1400), [tid])
        text = todos.logs(tid)[-1]["text"]
        self.assertIn("hana@x.com 2026-12-09 21:30 来信了", text)
        self.assertIn("在系统里变了", text)

    def test_sheet_wakes_when_cell_filled_and_unreadable_is_not_watched(self):
        tid = todos.add(title="等仓库在表里填运单号", for_name="小唐", for_open_id="ou_xiaotang", waiting="协作表这一行填上运单号", next_at=store.now() + 86400,
                        done_when="读到运单号回小唐", watch=["sheet|bascnAAAAAAAA|tblBBBBBB|recAAAAAA1|运单号,发货状态"])
        now = store.now()
        self.assertEqual(self._quiet(now), [])                               # 读不了：不算变，也不报在盯
        self.assertNotIn("sys_ok", json.loads(todos.get(tid)["watch"]))
        self.assertIn("还没盯上", todos.show([tid])["watch_text"])
        self.probe["recAAAAAA1"] = {"ok": True, "values": {"运单号": "", "发货状态": "待发货"}}
        self.assertEqual(self._quiet(now + 1000), [])
        self.assertEqual(self.probes[-1], ("watch-probe", "sheet", "--user", "ou_xiaotang", "--app", "bascnAAAAAAAA", "--table", "tblBBBBBB",
                                           "--record", "recAAAAAA1", "--fields", "运单号,发货状态"))
        self.assertIn("盯着呢", todos.show([tid])["watch_text"])
        self.probe["recAAAAAA1"] = {"ok": True, "values": {"运单号": "EX-7731", "发货状态": "已发货"}}
        self.assertEqual(self._quiet(now + 2000), [tid])
        self.assertIn("运单号：EX-7731", todos.logs(tid)[-1]["text"])

    def test_sheet_watch_on_shortcut_column_refused_when_set(self):
        kw = dict(title="等播放数出来", for_name="阿宁", for_open_id="ou_aning", waiting="捷径跑出播放数", next_at=store.now() + 86400,
                  done_when="读到数回阿宁")
        rule = "sheet|bascnAAAAAAAA|tblBBBBBB|recAAAAAA1|"
        seen = []

        def problem(user, app, table, fields):
            seen.append(user)
            return "「播放数」改盯引用它的公式列「Views」" if "播放数" in fields else None
        with mock.patch("odo.watchprobe.sheet_watch_problem", side_effect=problem):
            with self.assertRaises(todos.TodoError) as e:
                todos.add(watch=[rule + "播放数"], **kw)
            self.assertIn("Views", str(e.exception))
            self.assertFalse(store.db().execute("SELECT 1 FROM todos WHERE title='等播放数出来'").fetchone(), "退回就不建")
            tid = todos.add(watch=[rule + "Views"], **kw)
            with self.assertRaises(todos.TodoError):
                todos.note(tid, "换一格盯", watch=[rule + "播放数|ou_other"])
        self.assertEqual(seen, ["ou_aning", "ou_aning", "ou_other"])
        self.assertEqual(json.loads(todos.get(tid)["watch"])["rules"][0]["fields"], ["Views"])

    def test_beat_marks_watched_and_precheck_uses_long_gap(self):
        tid = self._add([f"oms|{T}"])
        now = store.now()
        syswatch.tick(self.run_odo, now, fetch=lambda k, t: _info(), log=lambda *_: None)
        self.assertIn(("todo", "beat", str(tid)), self.calls)
        r = dict(store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone())
        self.assertTrue(todos.sys_watched(r, now + 60))
        self.assertFalse(todos.sys_watched(r, now + todos.SYS_OK_FRESH + 1), "太久没报就当没盯")
        # 查不通的那趟不报
        self.calls.clear()
        syswatch.tick(self.run_odo, now + 4000, fetch=lambda k, t: None, log=lambda *_: None)
        self.assertNotIn(("todo", "beat", str(tid)), self.calls)
        # 预检：盯着的空等 8 小时才再看；没盯着回到 2 小时
        with mock.patch.dict(_os.environ, {"ODO_OWNER": "codex"}):
            todos.note(tid, "查过了，还没建成")
        store.db().execute("UPDATE todos SET checks=3, next_at=? WHERE id=?", (now - 1, tid))
        r = dict(store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone())
        last = todos.logs(tid)[-1]["at"]
        self.assertEqual(todos.precheck(store.db(), r, now + 60), last + todos.PRECHECK_GAP_WATCHED)
        self.assertEqual(todos.precheck(store.db(), r, now + todos.SYS_OK_FRESH + 60), last + todos.PRECHECK_GAP_SYS)

    def _gap(self, tid, now):
        """这件在办现在的空等间隔（预检顺延到哪 − 上一轮查完的时间）"""
        with mock.patch.dict(_os.environ, {"ODO_OWNER": "codex"}):
            todos.note(tid, "查过了，还在等")
        c = store.db()   # 进展按真实钟点记，同一秒里分不出先后：把这条「查过了」排到最后
        c.execute("UPDATE todo_logs SET at=(SELECT MAX(at) FROM todo_logs WHERE todo_id=?)+1 WHERE id=(SELECT MAX(id) FROM todo_logs WHERE todo_id=?)", (tid, tid))
        real = store.now()   # 报在盯记的是真实钟点（不是 tick 传进来的 now），预检也按真实钟点算
        c.execute("UPDATE todos SET checks=3, next_at=? WHERE id=?", (real - 1, tid))
        r = dict(c.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone())
        self.assertTrue(todos.sys_watched(r, real + 60), "这几个用例都是盯上了的：间隔短只能是因为看不全")
        return todos.precheck(c, r, real + 60) - todos.logs(tid)[-1]["at"]

    def test_gap_is_judged_by_what_the_watch_can_see(self):
        """监控看得全 8 小时；登记了 BLIND 的系统查到有一段这边看不到，回到 2 小时"""
        tid = todos.add(title="等这张单发出并签收", for_name="阿澄", for_open_id="ou_acheng", waiting="等仓库出库、承运商揽收",
                        next_at=store.now() + 86400, done_when="签收后告诉阿澄", watch=[f"oms|{T}"])
        now = store.now()
        info = _info(("running", "待发货"))
        fetch = lambda k, t: info  # noqa: E731
        for p in (mock.patch.dict(syswatch.BLIND, {"oms": lambda i: bool(i.get("no_track"))}),   # 这个系统自己接了查轨迹，除非它说这票没轨迹
                  mock.patch.object(todos, "CARRIER_KINDS", {"oms"})):
            p.start()
            self.addCleanup(p.stop)
        syswatch.tick(self.run_odo, now, fetch=fetch, log=lambda *_: None)
        self.assertEqual(self._gap(tid, now), todos.PRECHECK_GAP_WATCHED, "还没出库：承运商那头本来就没东西，监控看得全")
        self.assertIn("一变就叫你", todos.show([tid])["watch_text"])
        info["no_track"] = True                                                         # 发出去了、系统里没有这票的轨迹
        syswatch.tick(self.run_odo, now + 2000, fetch=fetch, log=lambda *_: None)      # 状态没变：报在盯，带上看不全
        self.assertTrue(json.loads(todos.get(tid)["watch"]).get("blind"))
        self.assertEqual(self._gap(tid, now + 2000), todos.PRECHECK_GAP_SYS)
        self.assertIn("承运商那头这边看不到", todos.show([tid])["watch_text"])
        info["no_track"] = False                                                        # 系统里有这票的轨迹了：又看得全
        syswatch.tick(self.run_odo, now + 4000, fetch=fetch, log=lambda *_: None)
        self.assertNotIn("blind", json.loads(todos.get(tid)["watch"]))
        self.assertEqual(self._gap(tid, now + 4000), todos.PRECHECK_GAP_WATCHED)

    def test_mail_watch_does_not_cover_carrier_waits(self):
        """只挂了邮件 / 表格监控，等的却是承运商那头：不拉长；等的就是回信：8 小时"""
        now = store.now()
        self.probe["th4454"] = {"ok": True, "last_in_id": 1, "last_in_at": "2026-12-08 18:38", "last_in_from": "m@x.de"}
        a = todos.add(title="等 Otto 取件", for_name="阿澄", for_open_id="ou_acheng", waiting="等 Otto 取件回信或扫描、另两包妥投", next_at=now + 86400,
                      done_when="都妥投后告诉阿澄", watch=["mail|th4454"])
        b = todos.add(title="等 Otto 回档期", for_name="阿澄", for_open_id="ou_acheng", waiting="等 Otto 在原线程回档期", next_at=now + 86400,
                      done_when="拿到档期告诉阿澄", watch=["mail|th4454"])
        self._quiet(now)
        self.assertEqual(self._gap(a, now), todos.PRECHECK_GAP_SYS)
        self.assertEqual(self._gap(b, now), todos.PRECHECK_GAP_WATCHED)

    def test_wake_note_is_not_deferred_by_precheck(self):
        """系统盯单叫醒的那条进展是代回进程以 codex 身份记的，被当成「刚查过」又顺延了两小时"""
        tid = self._add([f"oms|{T}"])
        now = store.now()
        store.db().execute("UPDATE todos SET checks=3 WHERE id=?", (tid,))
        with mock.patch.dict(_os.environ, {"ODO_OWNER": "codex"}):
            syswatch.tick(self.run_odo, now, fetch=lambda k, t: _info(), log=lambda *_: None)
            self.assertEqual(syswatch.tick(self.run_odo, now + 400, fetch=lambda k, t: _info(("succeeded", None)), log=lambda *_: None), [tid])
        self.assertEqual([t["id"] for t in todos.due(claim=True, now=store.now() + 1)], [tid])

    # ---- 应寄范围、逐包发出（rush.apply_ship）：盯单的工具用 todo note --ship-sync 把子单交进来，这里由用例自己喂 ----
    WHO = "ou_acheng"   # 登记成按拿到地址起算的人

    def _parcels(self):
        """一票拆成四张子单：三张要寄，D-4 缺货待配"""
        from odo import rush
        p = mock.patch.dict(rush.ADDRESS_CLOCK, {self.WHO: "阿澄"})
        p.start()
        self.addCleanup(p.stop)
        tid = todos.add(title="阿宁 灯光样品寄出", for_name="阿澄", for_open_id=self.WHO, waiting="等仓库交寄", next_at=store.now() + 86400,
                        done_when="六款发出并跟到签收", address_at=todos.parse_when("2026-12-01 16:53"), address_src="om_addr000001")
        self.pkgs = {"D-1": {"skus": ["A1", "A2", "A3", "A4"], "track": "311478271213"}, "D-2": {"skus": ["B1"], "track": None},
                     "D-3": {"skus": ["C1"], "track": "311478230867"}, "D-4": {"skus": ["R1"], "track": None}}
        todos.note(tid, "盯单对上这票的子单", ship_sync={"pkgs": self.pkgs, "parcels": []})
        return tid

    def _out(self, tid, code, lo, hi):
        """盯单连着两趟查到这张子单已发货：lo 最后一次查到没发，hi 第一次查到已发"""
        todos.note(tid, f"{code} 已出库", ship_sync={"pkgs": self.pkgs, "parcels": [
            dict(self.pkgs[code], code=code, lo=lo, hi=hi, src=f"示例系统 {code}「已发货」")]})

    def test_ship_scope_per_parcel(self):
        """留单的款按决定排除；首包出库继续盯余包、计时不停；要寄的都实发后停计时，末包对时限判逾期，自动判的急件撤掉"""
        from odo import rush
        tid = self._parcels()
        at = lambda s: todos.parse_when(f"2026-12-{s}")  # noqa: E731
        k = todos.show([tid])["ship_info"]
        self.assertEqual(len(k["pkgs"]), 4)
        self.assertIn("D-4", k["todo"])                          # 没排除之前，缺货那张也算要寄：不能自己判它不寄
        with self.assertRaises(todos.TodoError):
            todos.note(tid, "x", ship_exclude="R1", exclude_src="R1 缺货")                    # 缺货不是依据
        with self.assertRaises(todos.TodoError):
            todos.note(tid, "x", ship_exclude="R1", exclude_src="她说先不寄")                  # 没写原话 om / 编号
        todos.note(tid, "按 #307 R1 留单", ship_exclude="R1", exclude_src="#307 阿澄明确 R1 留单不寄")
        k = todos.show([tid])["ship_info"]
        self.assertEqual(k["todo"], ["D-1", "D-2", "D-3"])
        with self.assertRaises(todos.TodoError) as e:
            todos.note(tid, "四款出了", shipped="示例系统 D-1 已发货")                          # 三包要寄，不写哪包不收
        self.assertIn("--parcel", str(e.exception))
        with self.assertRaises(todos.TodoError):
            todos.note(tid, "x", shipped="示例系统已发货", parcel="D-4")                       # 留单那包

        self._out(tid, "D-1", at("16 17:30"), at("16 18:00"))
        k = todos.show([tid])["ship_info"]
        self.assertIsNone(k["out_at"])
        self.assertEqual([c for c, _ in k["sent"]], ["D-1"])
        self.assertEqual(k["todo"], ["D-2", "D-3"])
        why = rush.judge(store.db(), todos.get(tid), at("16 18:20"))
        self.assertIn("还没出库或揽收", why)                       # 首包出了，计时照旧
        self.assertIn("只发了一部分", rush.ship_lines(todos.show([tid]))[0])
        store.db().execute("UPDATE todos SET urgent=? WHERE id=?", (json.dumps({"by": "auto", "reason": why}, ensure_ascii=False), tid))

        self._out(tid, "D-3", at("16 18:10"), at("17 10:00"))
        self._out(tid, "D-2", at("16 18:10"), at("17 10:00"))
        r = todos.get(tid)
        k = todos.show([tid])["ship_info"]
        self.assertEqual(k["out_at"], at("17 10:00"))           # 末包第一次查到已发货的时间
        self.assertEqual(k["verdict"], "late")                   # 12-16 18:10 还没发，早过了 12-03 16:53
        self.assertIsNone(rush.judge(store.db(), r, at("17 11:00")))
        self.assertIsNone(r["urgent"], "两天没发出判的急件，发出以后撤掉")
        lines = rush.ship_lines(todos.show([tid]))[0]
        self.assertIn("逾期发出", lines)
        self.assertNotIn("时限已满足", lines)

    def test_ship_scope_not_excluded_stays_open(self):
        """没有提的人的决定，缺货待配的那张照样要寄：别的三包都发了也不算整件发出"""
        tid = self._parcels()
        at = lambda s: todos.parse_when(f"2026-12-{s}")  # noqa: E731
        for c in ("D-1", "D-2", "D-3"):
            self._out(tid, c, at("16 17:30"), at("16 18:00"))
        k = todos.show([tid])["ship_info"]
        self.assertIsNone(k["out_at"])
        self.assertEqual(k["todo"], ["D-4"])

    def test_ship_verdict_manual(self):
        """手工逐包记；带实际时间的按时限判按时，不带时间、查到时已过时限的写「没核实」，不说达标"""
        from odo import rush
        tid = self._parcels()
        at = lambda s: todos.parse_when(f"2026-12-{s}")  # noqa: E731
        todos.note(tid, "留单", ship_exclude="R1", exclude_src="om_keep000001 R1 留单")
        todos.note(tid, "承运商揽收", shipped="承运商 311478271213 揽收", parcel="311478271213", shipped_at=at("02 15:00"))
        todos.note(tid, "C1 揽收", shipped="承运商 311478230867 揽收", parcel="D-3", shipped_at=at("03 11:00"))
        with mock.patch.object(store, "now", return_value=at("16 12:00")):
            todos.note(tid, "B1 出库", shipped="示例系统 D-2「已发货」", parcel="D-2")
        k = todos.show([tid])["ship_info"]
        self.assertEqual(k["verdict"], "unknown")
        self.assertIn("没核实", rush.ship_lines(todos.show([tid]))[0])
        todos.note(tid, "补揽收时间", shipped="承运商揽收", parcel="D-2", shipped_at=at("03 16:00"))
        k = todos.show([tid])["ship_info"]
        self.assertEqual((k["out_at"], k["verdict"]), (at("03 16:00"), "ontime"))
        self.assertIn("按时", rush.ship_lines(todos.show([tid]))[0])


if __name__ == "__main__":
    unittest.main()
