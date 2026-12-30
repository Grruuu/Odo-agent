"""devreq.py：开发需求总结好放开发需求列表（odo dev list），主人自己领（主人 11-25）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import devreq, store, todos  # noqa: E402


class DevReqTest(unittest.TestCase):
    def setUp(self):
        devreq._db().execute("DELETE FROM dev_requests")
        store.db().execute("DELETE FROM todos")

    def _add(self, **kw):
        args = dict(system="crm", title="订单页能批量改地址", why="小禾 11-25 15:00：一次改 20 个地址要点 20 次",
                    brief="订单页多选后一次改地址",
                    have="订单页能逐条改地址，批量栏只有改渠道，没有改地址", for_name="张小雨（Zoe）", chat_id="oc_zoe", message_id="om_1")
        args.update(kw)
        with mock.patch("odo.send.send_note") as sn:
            rid = devreq.add(**args)
        sn.assert_not_called()  # 只放平台，不私聊主人
        return rid

    def test_add_and_listing(self):
        rid = self._add()
        rows = devreq.listing()
        self.assertEqual([r["id"] for r in rows], [rid])
        r = rows[0]
        self.assertEqual((r["status_label"], r["system_label"]), ("待领", "CRM"))
        self.assertIn(f"#{rid}", r["prompt"])
        self.assertIn("等我确认了再动代码", r["prompt"])
        self.assertIn(f"odo dev done {rid}", r["prompt"])
        self.assertIn(f"odo dev claim {rid}", r["prompt"])          # 先领，撞车的会话一领就知道
        self.assertIn(f"分支 dev-{rid}", r["prompt"])                # 改 odo/ 代码不在主目录

    def test_needs_what_exists_now(self):
        """主人 12-17：系统里早就有的查法差点又开发一遍。登记要写现在有什么，给 Claude 的说明要先讲现有的"""
        for bad in (None, "", "没有", " 没查到 "):
            with self.assertRaisesRegex(devreq.DevError, "--have"):
                self._add(have=bad)
        self.assertEqual(devreq.listing(), [])
        r = devreq.get(self._add())
        p = devreq.prompt(r)
        self.assertIn("批量栏只有改渠道，没有改地址", p)
        self.assertLess(p.index("1. 现在有什么"), p.index("2. 为什么没覆盖到这次"))
        self.assertLess(p.index("2. 为什么没覆盖到这次"), p.index("3. 补哪一段"))

    def test_prompt_points_at_source_not_readonly_copy(self):
        from odo import systems
        real = systems.get
        copy = lambda k: ({**(real(k) or {}), "repo": "/srv/.odo-systems/oms", "source": "~/Projects/oms", "branch": "master"}
                          if k == "oms" else real(k))   # 副本型系统：服务端只有只读副本，源仓库在主人电脑上
        with mock.patch.object(systems, "get", side_effect=copy):
            p = devreq.prompt(devreq.get(self._add(system="oms", title="OMS 的")))
        self.assertIn("`~/Projects/oms`（主线 `master`", p)
        self.assertIn("`odo/handbook.md`", p)
        self.assertNotIn(".odo-systems", p)
        self.assertIn("`/tmp/odo-test-systems/crm`", devreq.prompt(devreq.get(self._add(title="CRM 的"))))
        self.assertIn("先读仓库的 AGENTS.md", devreq.prompt(devreq.get(self._add(system="odo", title="Odo 的"))))

    def test_old_rows_without_have_still_prompt(self):
        rid = self._add()
        devreq._db().execute("UPDATE dev_requests SET have=NULL WHERE id=?", (rid,))
        self.assertNotIn("Odo 登记时查的", devreq.prompt(devreq.get(rid)))

    def test_plus_counts_and_appends(self):
        rid = self._add()
        n = devreq.plus(rid, "Zeke 11-25 18:00：也想批量改", for_name="老周（Zeke）")
        self.assertEqual(n, 2)
        r = devreq.get(rid)
        self.assertEqual(r["hits"], 2)
        self.assertIn("又一次（老周（Zeke））：Zeke 11-25 18:00", r["why"])
        self.assertEqual(r["for_name"], "张小雨（Zoe）")  # 第一次提的人留着
        self.assertIn("2 次有人要", devreq.prompt(r))
        with self.assertRaises(devreq.DevError):
            devreq.plus(rid, " ")
        devreq.drop(rid, "先不做")
        with self.assertRaises(devreq.DevError):
            devreq.plus(rid, "又要")

    def _hist(self, now, ages_ready):
        """[(多久前登记, 用了多久做好 / None 没做完)]"""
        for i, (age, took) in enumerate(ages_ready):
            rid = self._add(title=f"历史 {age} {took} {i}")
            created = now - age
            devreq._db().execute("UPDATE dev_requests SET created_at=?, status=?, closed_at=? WHERE id=?",
                                 (created, "done" if took is not None else "claimed",
                                  created + took if took is not None else None, rid))

    def test_speed_from_real_requests(self):
        now = int(__import__("datetime").datetime(2026, 12, 1, 15, 0, tzinfo=devreq.BJ).timestamp())
        self.assertIsNone(devreq.speed(now))                     # 没样本不说
        self.assertIn("不说多久", devreq.speed_note(now))
        day = 86400
        self._hist(now, [(2 * day, 1200)] * 4 + [(2 * day, None)] * 2 + [(60, None)] * 5)   # 刚提的不算没做完
        self.assertEqual(devreq.speed(now), {"label": "一小时内", "ok": 4, "total": 6})
        self.assertIn("一般一小时内就能做好", devreq.speed_note(now))
        self.assertIn("不是上班时间", devreq.speed_note(now + 8 * 3600))
        self._hist(now, [(3 * day, None)] * 6)                   # 没做完的多了就不吹快
        self.assertIsNone(devreq.speed(now))

    def test_plus_does_not_move_ready_time(self):
        rid = self._add()
        devreq.deployed(rid, "上线了")
        at = devreq.get(rid)["deployed_at"]
        self.assertTrue(at)
        devreq._db().execute("UPDATE dev_requests SET deployed_at=? WHERE id=?", (at - 100, rid))
        devreq.plus(rid, "又要", same=True)
        devreq.deployed(rid, "再发一版")
        self.assertEqual(devreq.get(rid)["deployed_at"], at - 100)

    def test_plus_on_deployed_must_say_which(self):
        """主人 12-20：待验收时补了要开发的新内容，状态没变，看板上看不出有新活"""
        rid = self._add()
        devreq.deployed(rid, "上线了")
        with self.assertRaisesRegex(devreq.DevError, "--same.*--more"):
            devreq.plus(rid, "又要")
        self.assertEqual((devreq.get(rid)["hits"] or 1, devreq.get(rid)["status"]), (1, "deployed"))   # 没记
        self.assertEqual(devreq.plus(rid, "也想要", for_name="老周（Zeke）", same=True), 2)
        r = devreq.get(rid)
        self.assertEqual((r["status"], r["result"], r["more"]), ("deployed", "上线了", None))
        self.assertIn("后来也要过这件的：老周（Zeke）", devreq._others_note(r))

    def test_reopen_goes_back_to_pending_with_what_is_new(self):
        rid = self._add()
        devreq.claim(rid, "local_a")
        devreq.deployed(rid, "能批量改地址了")
        devreq._db().execute("UPDATE dev_requests SET deployed_at=5 WHERE id=?", (rid,))
        n = devreq.plus(rid, "Zeke 12-20 10:00：渠道也要一起改", for_name="老周（Zeke）", chat_id="oc_zeke", message_id="om_9",
                        more="批量改地址时能一起改渠道", title="订单页批量改地址和渠道")
        r = devreq.get(rid)
        self.assertEqual((n, r["status"], r["title"], r["more"]), (2, "pending", "订单页批量改地址和渠道", "批量改地址时能一起改渠道"))
        self.assertEqual((r["for_name"], r["chat_id"], r["source_message_id"]), ("老周（Zeke）", "oc_zeke", "om_9"))
        self.assertEqual((r["claimed_by"], r["sent_at"], r["deployed_at"]), (None, None, 5))   # 速度按第一次能用算
        self.assertIn("上线后又要（老周（Zeke））：Zeke 12-20 10:00", r["why"])
        p = devreq.prompt(r)
        self.assertLess(p.index("这次只补这段：\n批量改地址时能一起改渠道"), p.index("已经上线的，别重做：\n能批量改地址了"))
        # 没领就标上线、标完成：是上一轮的人在收尾，别把新活盖掉
        for f in (devreq.deployed, devreq.done):
            with self.assertRaisesRegex(devreq.DevError, "dev claim"):
                f(rid, "补一句结果")
        self.assertEqual(devreq.claim(rid, "local_b"), "new")
        devreq.plus(rid, "Zeke 又说", for_name="老周（Zeke）", more="改完发回执")   # 正在做又补一段
        self.assertEqual(devreq.get(rid)["more"], "批量改地址时能一起改渠道\n改完发回执")
        devreq.deployed(rid, "渠道也能改了")
        r = devreq.get(rid)
        self.assertEqual((r["status"], r["more"], r["deployed_at"]), ("deployed", None, 5))
        self.assertNotIn("上线后又要的，这次只补", devreq.prompt(r))

    def test_reopen_needs_who_and_where(self):
        rid = self._add()
        devreq.deployed(rid, "上线了")
        with self.assertRaisesRegex(devreq.DevError, "--chat"):
            devreq.plus(rid, "又要", for_name="老周（Zeke）", more="加渠道")
        with self.assertRaisesRegex(devreq.DevError, "--for"):
            devreq.plus(rid, "又要", chat_id="oc_zeke", more="加渠道")
        with self.assertRaisesRegex(devreq.DevError, "--more"):
            devreq.plus(rid, "又要", same=True, title="新标题")
        other = self._add(title="另一件")
        with self.assertRaisesRegex(devreq.DevError, "另一件"):
            devreq.plus(rid, "又要", more="加渠道", title="另一件")
        self.assertEqual(devreq.get(rid)["status"], "deployed")
        devreq.plus(rid, "又要", more="加渠道")   # 不写是谁：提的人、会话不动
        r = devreq.get(rid)
        self.assertEqual((r["for_name"], r["chat_id"], r["source_message_id"]), ("张小雨（Zoe）", "oc_zoe", "om_1"))
        self.assertEqual(other, devreq.listing()[0]["id"])

    def test_reopened_then_deployed_wakes_codex_again(self):
        """上一轮的转交还开着、或者半小时内刚办完，都不能把这一轮的顶掉"""
        for finish in (False, True):
            store.db().execute("DELETE FROM todos")
            rid = self._add(title=f"第 {finish} 件")
            first = devreq.deployed(rid, "上线了")
            now = store.now()
            store.db().execute("UPDATE todos SET created_at=?, next_at=?, checks=1 WHERE id=?", (now - 600, now + 86400, first))
            if finish:
                todos.close(first, "告诉过了")
            devreq.plus(rid, "又要", for_name="张小雨（Zoe）", chat_id="oc_zoe", message_id="om_2", more="加渠道")
            devreq.claim(rid, "local_b")
            again = devreq.deployed(rid, "渠道也能改了")
            self.assertTrue(again)
            self.assertNotEqual(again, first)
            self.assertIn("这次补的是上线后又要的：加渠道", todos._row(todos.get(again), with_logs=True)["logs"][0]["text"])

    def test_drop_reopened_keeps_what_is_live(self):
        rid = self._add()
        devreq.deployed(rid, "能批量改地址了")
        store.db().execute("DELETE FROM todos")
        devreq.plus(rid, "又要", more="加渠道")
        tid = devreq.drop(rid, "渠道以后再说")
        t = todos._row(todos.get(tid), with_logs=True)
        self.assertIn("后来补的那段不开发了", t["title"])
        self.assertIn("之前上线的照常能用", t["logs"][0]["text"])
        self.assertIn("能批量改地址了", devreq.get(rid)["result"])

    FULL = ["--answer", "3 号箱标是 1907 共 30 件，清单把原箱 72 写成了 3 号", "--cut", "旧单不改", "--pending", "无"]

    def _cli(self, *argv):
        from odo import __main__ as m
        return devreq.main(m.build_parser().parse_args(["dev", *map(str, argv)]))

    def test_handover_needs_answer_cut_pending(self):
        """只写了上线什么、「旧单另外定」，Codex 又去问对方、又答应重新核对一遍"""
        rid = self._add()
        devreq.claim(rid)
        for cmd in ("deployed", "done"):
            for argv in ([], self.FULL[:2], self.FULL[:4], ["--answer", "好了", *self.FULL[2:]]):
                with self.assertRaises(devreq.DevError):
                    self._cli(cmd, rid, "--result", "已发版 abc123", *argv)
            with self.assertRaisesRegex(devreq.DevError, "另外定"):   # 说了没定，又写「没有待定的」
                self._cli(cmd, rid, "--result", "已发版。旧单怎么处理另外定", *self.FULL)
        self.assertEqual(devreq.get(rid)["status"], "claimed")   # 没写全就不动状态、不转交
        self.assertEqual(todos.listing(), [])

    def test_handover_puts_answer_first(self):
        for cmd in ("deployed", "done"):
            rid = self._add(title=f"批量改地址 {cmd}", for_name=f"同事{cmd}", chat_id=f"oc_{cmd}", message_id=f"om_{cmd}")
            devreq.claim(rid)
            self._cli(cmd, rid, "--result", "已发版 abc123", *self.FULL)
            self.assertTrue(devreq.get(rid)["result"].startswith("他这件事的结论：3 号箱标是 1907"))
            t = next(t for t in todos.listing(with_logs=True) if t["chat_id"] == f"oc_{cmd}")
            text = t["logs"][0]["text"]
            self.assertLess(text.index("3 号箱标是 1907"), text.index("已发版 abc123"))
            self.assertIn("没做的：旧单不改", text)
            self.assertIn("不重新查", text)

    def test_handover_not_needed(self):
        """已经告诉过的、没有提的人的、Codex 自己走通收尾的，不用写"""
        self._cli("done", self._add(title="a"), "--told", "--result", "真单走通")
        self._cli("deployed", self._add(title="b", for_name=None, chat_id=None, message_id=None), "--result", "已发版")
        with mock.patch("odo.owner.current", return_value="codex"):
            self._cli("done", self._add(title="c"), "--result", "真单走通，读回一致")

    def test_normal_wording_is_not_open_ended(self):
        r = devreq.get(self._add())
        self.assertIn("等她点确认", devreq.handover(r, "发卡后等她点确认就提交", "以后不用再说一遍，直接发卡给你", "无", "无"))

    def test_cli_plus_more(self):
        from odo import __main__ as m
        rid = self._add()
        devreq.deployed(rid, "上线了")
        a = m.build_parser().parse_args(["dev", "plus", str(rid), "--why", "又要", "--more", "加渠道"]) if hasattr(m, "build_parser") else None
        if a:
            self.assertIn("退回「待领」", devreq.main(a))

    def test_reassign_to_the_one_who_uses_it(self):
        """提的人只是引荐别的同事，上线不该再去告诉引荐的人"""
        rid = self._add()
        devreq.claim(rid)
        with self.assertRaises(devreq.DevError):
            devreq.reassign(rid, "木子", " ")
        devreq.reassign(rid, "木子（Vera/大木）", "oc_vera")
        r = devreq.get(rid)
        self.assertEqual((r["for_name"], r["chat_id"], r["source_message_id"]), ("木子（Vera/大木）", "oc_vera", None))
        todo = todos.get(devreq.done(rid, "走通了"))
        self.assertEqual(todo["for_name"], "木子（Vera/大木）")
        self.assertNotEqual(todo["chat_id"], "oc_zoe")
        with self.assertRaises(devreq.DevError):
            devreq.reassign(rid, "别人", "oc_x")

    def test_required_dup_and_unknown_system(self):
        with self.assertRaises(devreq.DevError):
            self._add(brief=" ")
        with self.assertRaises(devreq.DevError):
            self._add(system="nope")
        self.assertEqual(devreq.listing(), [])
        self._add()
        with self.assertRaises(devreq.DevError) as e:
            self._add()
        self.assertIn("别重复报", str(e.exception))
        self._add(system="odo", title="Odo 自己的问题")

    def test_claim_never_stops_codex_or_touches_takeover(self):
        """领了 Codex 照常回提的人（主人 11-27）。别人设的长期接管，领、不做都不动"""
        from odo import pending
        from odo.__main__ import main
        store.db().execute("DELETE FROM meta WHERE key LIKE 'takeover:%'")
        rid = self._add()
        devreq.claim(rid)
        self.assertIsNone(pending.takeover_owner(devreq.get(rid)["chat_id"]))
        self.assertNotIn("paused", devreq._row(devreq.get(rid)))
        for old in (["dev", "claim", "--pause", str(rid)], ["dev", "pause", str(rid)], ["dev", "resume", str(rid)]):
            with self.assertRaises(SystemExit) as e, mock.patch("sys.stderr"):
                main(old)
            self.assertEqual(e.exception.code, 2, old)
        store.set_meta("takeover:oc_noah", {"owner": "claude", "until": store.now() + 3600})
        other = self._add(title="另一件", chat_id="oc_noah")
        devreq.claim(other)
        devreq.drop(other, "不做", told=True)
        self.assertEqual(pending.takeover_owner("oc_noah"), "claude")

    def test_claim_after_platform_click_goes_to_session(self):
        """主人在平台点了「领了」再贴说明，会话第一步 claim 被当成撞车停手"""
        from odo.__main__ import main
        rid = self._add()
        devreq.claim(rid, devreq.PLATFORM)
        self.assertEqual(devreq.claim(rid, "local_aaa"), "took")
        self.assertEqual(devreq.get(rid)["claimed_by"], "local_aaa")
        self.assertEqual(devreq.claim(rid, "local_aaa"), "mine")
        with self.assertRaises(devreq.DevError) as e:
            devreq.claim(rid, "local_bbb")
        self.assertIn("另一个会话已领", str(e.exception))
        with self.assertRaises(devreq.DevError):
            devreq.claim(rid, devreq.PLATFORM)
        # 命令行带会话 ID：平台领的接过来，输出说清楚
        other = self._add(title="另一件")
        devreq.claim(other, devreq.PLATFORM)
        with mock.patch.dict("os.environ", {"ODO_OWNER": "local_ccc"}), mock.patch("builtins.print") as p:
            main(["dev", "claim", str(other)])
        self.assertIn("记为这个会话领的", p.call_args[0][0])
        # 会话之间仍然拦：先领的会话在做
        third = self._add(title="第三件")
        self.assertEqual(devreq.claim(third, "local_ddd"), "new")
        with self.assertRaises(devreq.DevError):
            devreq.claim(third, "local_eee")
        # 已上线的谁来都拦
        devreq.done(third, "已上线", told=True)
        with self.assertRaises(devreq.DevError):
            devreq.claim(third, "local_ddd")
        self.assertIn("平台上点过「领了」不算撞车", devreq.get(rid) and devreq._row(devreq.get(rid))["prompt"])

    def test_claim_done_creates_todo_for_requester(self):
        rid = self._add()
        devreq.claim(rid)
        self.assertEqual(devreq.get(rid)["status"], "claimed")
        with self.assertRaises(devreq.DevError):
            devreq.claim(rid)
        tid = devreq.done(rid, "已上线 abc123")
        self.assertEqual(devreq.get(rid)["status"], "done")
        t = todos.get(tid)
        self.assertEqual(t["chat_id"], "oc_zoe")
        self.assertIn("改好了", t["title"])
        self.assertTrue(t["title"].startswith(todos.HANDOFF_PREFIX))
        with self.assertRaises(devreq.DevError):
            devreq.drop(rid, "x")

    def test_done_told_skips_handoff(self):
        """Codex 走通真单时已经告诉过他：只收尾，不再转交去说第二遍（主人 11-30）"""
        rid = self._add()
        devreq.claim(rid)
        self.assertIsNone(devreq.done(rid, "BX-1024 走通", told=True))
        self.assertEqual(devreq.get(rid)["status"], "done")
        self.assertEqual(todos.listing(), [])

    def test_deployed_status_and_close(self):
        """已上线待真单验收（deployed），随后可 dev done --told 闭环（主人 11-30）"""
        rid = self._add()
        devreq.claim(rid)
        devreq.deployed(rid, "已发版 abc123，待第一封真单验收")
        r = devreq.get(rid)
        self.assertEqual(r["status"], "deployed")
        self.assertEqual(devreq.listing()[0]["status_label"], "待验收")
        self.assertIsNone(devreq.done(rid, "真单验收通过", told=True))
        self.assertEqual(devreq.get(rid)["status"], "done")

    def test_deployed_hands_to_codex_and_notes_waiting_todo(self):
        """主人 12-01：同事要的功能能办了，她那件在办还排在明早 10:00，没人叫醒"""
        rid = self._add()
        r = devreq.get(rid)
        mine = todos.add("等这个功能", r["for_name"], "功能可用", store.now() + 60000, "办完", goal="g", deliver_to="她",
                         chat_id=r["chat_id"], message_id=r["source_message_id"])
        other = todos.add("别人的", "孙悦", "仓库", store.now() + 60000, "办完", goal="g", deliver_to="她", chat_id="oc_xt",
                          note=f"也写着开发需求 #{rid}")
        devreq.claim(rid)
        tid = devreq.deployed(rid, "已发版，验收：建出新单")
        t = todos.get(tid)
        self.assertTrue(t["title"].startswith(todos.HANDOFF_PREFIX))
        self.assertEqual((t["chat_id"], t["source_message_id"]), (r["chat_id"], r["source_message_id"]))
        self.assertLessEqual(t["next_at"], store.now())
        text = todos.logs(tid)[0]["text"]
        self.assertIn(f"#{mine}", text)
        stuck = next(x for x in text.split("\n") if x.startswith("卡在这里的在办"))  # 只看这一行：在办号可能和需求号撞上
        self.assertNotIn(f"#{other}", stuck)
        self.assertIn("以这条为准", todos.logs(mine)[-1]["text"])
        self.assertIsNone(devreq.deployed(rid, "补一句结果"))  # 再标一次不重复转交

    def _expired(self, rid, r, **kw):
        tid = todos.add(f"印尼名单 {rid}", r["for_name"], f"等开发 #{rid}", store.now() + 60000, "交出名单", goal="g", deliver_to="她",
                        chat_id=r["chat_id"], message_id=r["source_message_id"], **kw)
        todos.close(tid, todos.EXPIRE_TAG + "挂了 7 天，没有明确日期", "dropped")
        return tid

    def test_deployed_revives_auto_expired_todo(self):
        """主人 12-14：同事的名单等开发，没交付就满 7 天被清掉，上线时要接回原单"""
        rid = self._add()
        r = devreq.get(rid)
        gone = self._expired(rid, r)
        manual = todos.add("她说不要了的", r["for_name"], f"等开发 #{rid}", store.now() + 60000, "办完", goal="g", deliver_to="她", chat_id=r["chat_id"])
        todos.close(manual, "她说不用了", "dropped")
        tid = devreq.deployed(rid, "已发版")
        self.assertEqual(todos.get(gone)["status"], "open")
        self.assertIn(f"#{gone}", todos.logs(tid)[0]["text"])
        self.assertIn("以这条为准", todos.logs(gone)[-1]["text"])
        self.assertEqual(todos.get(manual)["status"], "dropped")   # 人收的不动
        self.assertEqual(todos.expire(), [])

    def test_done_revives_auto_expired_todo_unless_told(self):
        for told in (False, True):
            rid = self._add(title=f"名单入口{told}", message_id=f"om_{told}", chat_id=f"oc_{told}")
            gone = self._expired(rid, devreq.get(rid))
            devreq.claim(rid)
            tid = devreq.done(rid, "已上线", told=told)
            self.assertEqual(todos.get(gone)["status"], "dropped" if told else "open")
            if not told:
                self.assertIn(f"#{gone}", todos.logs(tid)[0]["text"])

    def test_deployed_without_requester_wakes_todo_by_number(self):
        """在办写着等「开发 #N」，那条需求是 Codex 在群里登记的、没带提的人和会话：上线叫不醒"""
        rid = self._add(for_name=None, chat_id=None, message_id=None)
        stuck = todos.add("替 Iris 作废旧任务", "阿宁（Iris）", f"等开发 #{rid} 修正取消目标", store.now() + 1800, "办完",
                          goal="g", deliver_to="她", chat_id="oc_group", message_id="om_e")
        todos.add("不相干", "小唐", "仓库", store.now() + 1800, "办完", goal="g", deliver_to="她", chat_id="oc_xt")
        devreq.claim(rid)
        tid = devreq.deployed(rid, "已发版")
        t = todos.get(tid)
        self.assertEqual((t["chat_id"], t["source_message_id"]), ("oc_group", "om_e"))
        self.assertLessEqual(t["next_at"], store.now())
        self.assertIn(f"#{stuck}", todos.logs(tid)[0]["text"])
        self.assertIn("以这条为准", todos.logs(stuck)[-1]["text"])
        self.assertIsNone(devreq.deployed(rid, "补一句"))

    def test_done_without_requester_wakes_todo_by_number(self):
        rid = self._add(for_name=None, chat_id=None, message_id=None)
        stuck = todos.add("等修好", "阿宁（Iris）", f"等开发需求 #{rid}", store.now() + 1800, "办完",
                          goal="g", deliver_to="她", chat_id="oc_group")
        devreq.claim(rid)
        tid = devreq.done(rid, "已上线 abc")
        text = todos.logs(tid)[0]["text"]
        self.assertIn(f"#{stuck}", text)
        self.assertIn("不用再 dev done", text)

    def test_done_without_requester_or_waiting_todo_does_nothing(self):
        rid = self._add(for_name=None, chat_id=None, message_id=None)
        devreq.claim(rid)
        self.assertIsNone(devreq.done(rid, "已上线"))
        self.assertEqual(todos.listing(), [])

    def test_deployed_skips_when_session_already_handed_off(self):
        rid = self._add()
        r = devreq.get(rid)
        devreq.claim(rid)
        todos.handoff(r["for_name"], "确认卡发她", f"走通了 dev done {rid} --told", to=r["chat_id"])
        self.assertIsNone(devreq.deployed(rid, "已发版"))
        self.assertEqual(len(todos.listing()), 1)

    def test_deployed_not_fooled_by_other_requests_handoff(self):
        """别的交接里顺带提了一句这条需求，刚办完，这条标已上线就没转交、没叫醒 Codex"""
        first, second = self._add(), self._add(title="原单补款", message_id="om_2")
        for closed in (True, False):
            r = devreq.get(second)
            other = todos.handoff(r["for_name"], f"开发需求 #{first} 能办了，接着替他办", f"没做的：补 SKU 是需求 #{second}", to=r["chat_id"])[0]
            t = todos._row(todos.get(other), with_logs=True)
            if closed:
                todos.close(other, "告诉他了")
            self.assertNotIn(other, [x["id"] for x in devreq._related_todos(r, store.now())])
            self.assertIn(other, [x["id"] for x in devreq._related_todos(devreq.get(first), store.now())])
            self.assertTrue(t["title"].startswith(todos.HANDOFF_PREFIX))
        devreq.claim(second)
        tid = devreq.deployed(second, "已发版")
        self.assertIn(f"开发需求 #{second}", "".join(x["text"] for x in todos.logs(tid)))

    def test_deployed_skips_when_merged_handoff_was_about_it(self):
        """并进别的转交里的那一条，标题写着这条需求：算转交过，不再来第二遍"""
        first, second = self._add(), self._add(title="原单补款", message_id="om_2")
        r = devreq.get(second)
        for rid in (first, second):
            tid, merged, _ = todos.handoff(r["for_name"], f"开发需求 #{rid} 能办了，接着替他办", "已发版", to=r["chat_id"])
        self.assertTrue(merged)
        devreq.claim(second)
        self.assertIsNone(devreq.deployed(second, "已发版"))
        self.assertEqual([t["id"] for t in todos.listing()], [tid])

    def test_deployed_by_codex_itself_not_handed_back(self):
        rid = self._add()
        devreq.claim(rid)
        with mock.patch("odo.owner.current", return_value="codex"):
            self.assertIsNone(devreq.deployed(rid, "已发版"))

    def test_drop(self):
        rid = self._add()
        tid = devreq.drop(rid, "主人：先不做")
        self.assertEqual(devreq.listing(), [])
        self.assertEqual(devreq.listing(include_closed=True)[0]["status_label"], "不做")

        t = todos.listing()[0]   # 答应过做好告诉他，不做也要有交代（主人 12-01）
        self.assertEqual((t["id"], t["for_name"], t["chat_id"]), (tid, "张小雨（Zoe）", "oc_zoe"))

    def test_drop_text(self):
        rid = self._add()
        devreq.plus(rid, "也要", for_name="老周（Zeke）")
        with mock.patch("odo.todos.handoff", return_value=(1, False, 0)) as h:
            devreq.drop(rid, devreq.NO_REASON)
        text = h.call_args[0][2]
        self.assertIn("别替主人编", text)
        self.assertIn("老周（Zeke）", text)
        self.assertIn("没答应过做好告诉他", text)

    def test_drop_without_telling(self):
        self.assertIsNone(devreq.drop(self._add(), "重复", told=True))
        self.assertIsNone(devreq.drop(self._add(for_name=None, chat_id=None), "测试"))
        with mock.patch.dict("os.environ", {"FEISHU_OWNER_CHAT_ID": "oc_owner"}):
            self.assertIsNone(devreq.drop(self._add(for_name="主人", chat_id="oc_owner"), "不做"))
        self.assertEqual(todos.listing(), [])

    def test_done_mentions_others(self):
        rid = self._add()
        devreq.plus(rid, "也要", for_name="老周（Zeke）")
        with mock.patch("odo.todos.handoff", return_value=(1, False, 0)) as h:
            devreq.done(rid, "上线了")
        self.assertIn("老周（Zeke）", h.call_args[0][3] if len(h.call_args[0]) > 3 else h.call_args[0][2])

    def test_old_sent_status_becomes_claimed(self):
        rid = self._add()
        store.db().execute("UPDATE dev_requests SET status='sent' WHERE id=?", (rid,))
        self.assertEqual(devreq.listing()[0]["status"], "claimed")



class DoerTest(unittest.TestCase):
    """换人开发（主人 12-28：需求改由别的同事做）"""

    def setUp(self):
        devreq._db().execute("DELETE FROM dev_requests")
        self.rid = devreq.add("odo", "导入报价原表", "小艾 12-28 原话", "说明", for_name="小艾", chat_id="oc_x", have="查过导入页和现有命令，都没有这一项")

    def test_others_do_not_claim_it(self):
        me, other = "local_" + "a" * 8, "local_" + "b" * 8
        with mock.patch("odo.devreq._is_session", side_effect=lambda b: bool(b) and b != devreq.PLATFORM):
            devreq.claim(self.rid, me)
            devreq.set_doer(self.rid, " Orson ")
            self.assertEqual(devreq.claim(self.rid, me), "mine")   # 领它的会话照旧跟着
            with self.assertRaisesRegex(devreq.DevError, "现在是 Orson 在做"):
                devreq.claim(self.rid, other)
        self.assertIn("现在是 Orson 在做，不是我们写代码", devreq.prompt(devreq.get(self.rid)))

    def test_back_and_same(self):
        with self.assertRaises(devreq.DevError):
            devreq.set_doer(self.rid, devreq.OWNER_NAME)   # 本来就是
        devreq.set_doer(self.rid, "Orson")
        with self.assertRaises(devreq.DevError):
            devreq.set_doer(self.rid, "Orson")
        devreq.set_doer(self.rid)
        self.assertIsNone(devreq.get(self.rid)["doer"])
        self.assertNotIn("不是我们写代码", devreq.prompt(devreq.get(self.rid)))
        with mock.patch("odo.todos.handoff", return_value=(1,)):
            devreq.done(self.rid, "上线了")
        with self.assertRaisesRegex(devreq.DevError, "已经已上线"):
            devreq.set_doer(self.rid, "Orson")

    def test_reopen_and_speed(self):
        devreq.set_doer(self.rid, "Orson")
        with mock.patch("odo.todos.handoff", return_value=(1,)):
            devreq.deployed(self.rid, "上线了")
        self.assertIsNone(devreq.speed())   # 别人做的不算我们的开发速度
        devreq.plus(self.rid, "还差一段", more="退款也导")
        self.assertIsNone(devreq.get(self.rid)["doer"])   # 退回待领，谁做重新定

    def test_plus_does_not_say_owner(self):
        devreq.set_doer(self.rid, "Orson")
        out = devreq.main(mock.Mock(dev_cmd="plus", id=self.rid, why="小贝也要", for_name="小贝", chat="oc_y", message=None,
                                    same=False, more=None, title=None))
        self.assertIn("现在是 Orson 在做：不说多久", out)
        self.assertNotIn("开发速度", out)


if __name__ == "__main__":
    unittest.main()
