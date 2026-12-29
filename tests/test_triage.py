"""统一事类定性与权限矩阵 + 30 天误伤复盘防线（triage / forwork / rush / reactions / urgent，主人 12-18）。人名单号全编。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import contextlib
import datetime
import io
import os
import time
import types
import unittest
from unittest import mock

from odo import forwork, reactions, runs, rush, store, think, todos, triage, urgent  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))


def ts(*a):
    return int(datetime.datetime(*a, tzinfo=BJ).timestamp())


class TriagePolicyTest(unittest.TestCase):
    def setUp(self):
        for t in ("sends", "messages", "meta", "chats", "todos", "todo_logs", "users"):
            store.db().execute(f"DELETE FROM {t}")
        runs.db().execute("DELETE FROM agent_runs")
        runs.db().execute("DELETE FROM agent_events")
        for k, n in (("jia", "季甲（Jia）"), ("zi", "周乙"), ("wu", "吴丙"), ("zhang", "张丁")):
            store.register_chat(f"oc_{k}", "event", "p2p", f"ou_{k}")
            store.upsert_user(f"ou_{k}", n)
        store.register_chat("oc_owner", "event", "p2p", "ou_owner")
        store.upsert_user("ou_owner", "主人")
        p = mock.patch.dict(os.environ, {
            "ODO_RUN": "r_t1", "ODO_OWNER": "codex",
            "FEISHU_OWNER_OPEN_ID": "ou_owner", "FEISHU_OWNER_CHAT_ID": "oc_owner",
            "ODO_TODO_EXPIRE_DAYS": "3650",
        })
        p.start()
        self.addCleanup(p.stop)
        runs.db().execute(
            "INSERT OR REPLACE INTO agent_runs(id, agent, chat_id, subject, message_id, started_at, status) "
            "VALUES('r_t1','reply','oc_jia','季甲（Jia）','',?,'running')", (int(time.time()),)
        )

    def _forwork_blocked(self, to, text, work=None, intent=None, reply_to=None):
        a = types.SimpleNamespace(cmd="send-note", to=to, work=work, intent=intent, reply_to=reply_to, flow="odo.reply", to_type="chat_id")
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                forwork.gate(a, text)
        except SystemExit as e:
            self.assertEqual(e.code, 6)
            return err.getvalue()
        return ""

    def test_non_work_locks_side_effects_but_never_warmth_or_owner(self):
        """non_work 锁建在办 / 问第三人 / 标急件 / 加急，但不锁热情回本人，也不锁转达赞赏给主人"""
        think.save("oc_jia", "codex", intent="chat", kind="non_work",
                   need="闲聊夸奖并顺口打听", block="无", unasked="无", say="暖回本人，不问第三人")
        # 1) 回本人 & 给主人转达赞赏：一律放行
        self.assertEqual(self._forwork_blocked("oc_jia", "嘿嘿谢谢夸奖，这就把你的表扬转达给老板～"), "")
        self.assertEqual(self._forwork_blocked("oc_owner", "同事夸你这次新上的自动化太好用啦～"), "")
        # 2) 问第三人：即便话里碰巧出现 GPT520 / 202612 也硬拦
        self.assertIn("非工作", self._forwork_blocked("oc_zi", "你用 GPT520 开发了几个智能体呀？"))
        self.assertIn("非工作", self._forwork_blocked("oc_zi", "202612 他找过你吗？"))
        # 3) 建在办：拒绝
        with self.assertRaises(todos.TodoError) as e:
            todos.add("统计智能体总数", "季甲（Jia）", "等周乙回", store.now() + 600, "告诉季甲", chat_id="oc_jia")
        self.assertIn("非工作", str(e.exception))
        # 4) 应用内加急：拒绝
        store.log_send(message_id="om_fake1", chat_id="oc_zi", receive_id="ou_zi", receive_id_type="open_id", msg_type="text", content="hi", flow="x")
        with self.assertRaises(urgent.UrgentError) as e:
            urgent.urgent("om_fake1", "对方催问智能体总数", now=datetime.datetime(2026, 12, 18, 15, 0, tzinfo=BJ))
        self.assertIn("非工作", str(e.exception))

    def test_think_triage_inherits_work_and_kind_downstream(self):
        """think 里写过 --kind 和 --work，本轮下游找第三人和建在办自动沿用，消除无单号正事的重试摩擦"""
        think.save("oc_jia", "codex", intent="delegate", kind="coord", work="北美周报第 50 周曝光口径核对",
                   need="核对第 50 周曝光出处", block="需要后台截图", unasked="无", say="去问周乙后台取数口径")
        self.assertEqual(self._forwork_blocked("oc_zi", "第 50 周的曝光是从哪儿取的呀？方便截张图吗"), "")
        tid = todos.add("核北美周报第 50 周曝光口径", "季甲（Jia）", "等周乙截图", store.now() + 3600, "告诉季甲", chat_id="oc_jia")
        self.assertEqual(todos.get(tid)["kind"], "coord")

    def test_courtesy_closure_and_praise_relay_never_false_blocked(self):
        """认错、撤消打扰、致谢、纯单向夸奖同事不误拦；带索取/派活或纯八卦仍须有工作事由"""
        # 1) 真实历史案例：撤消原请求 / 认错 / 纯夸奖同事（无提问派活）→ 放行
        self.assertEqual(self._forwork_blocked("oc_zi", "原表链接不用找啦，我直接按原单配好发货后给你"), "")
        self.assertEqual(self._forwork_blocked("oc_zi", "搞错啦，那个不用找了，打扰啦～", intent="correction"), "")
        self.assertEqual(self._forwork_blocked("oc_zhang", "张丁，同事托我夸一下你这版功能太好用啦，辛苦啦～"), "")
        # 2) 带请求/审批/派活的夸奖：仍需工作事由
        self.assertTrue(self._forwork_blocked("oc_zi", "可欣，特别想夸夸你这份细心～方便时麻烦看下待审批的付款申请，辛苦啦"))
        self.assertEqual(self._forwork_blocked("oc_zi", "可欣，特别想夸夸你这份细心～方便时麻烦看下待审批的付款申请，辛苦啦",
                                               work="提醒审批 12 月供应商付款申请"), "")
        # 3) 纯闲聊捎话（「小唐已经在上班啦～」）和带伪编号的八卦（换新对象 oc_wu，避免沿用上面 oc_zi 已记的审批工作事由）→ 仍拦
        self.assertTrue(self._forwork_blocked("oc_wu", "小唐已经在上班啦～"))
        self.assertTrue(self._forwork_blocked("oc_wu", "你用 GPT520 做了几个智能体呀？"))
        self.assertTrue(self._forwork_blocked("oc_wu", "202612 他找过你吗？"))
        # 4) 否定前缀不反杀合理说明
        self.assertEqual(self._forwork_blocked("oc_wu", "今天活动页面能上线吗？", work="非闲聊，北美大促活动页上线核对"), "")

    def test_non_work_chatter_not_waved_through_by_courtesy(self):
        """闲聊代问前面加句客气话、标 correction 都不放行；一句没在问的道谢、转达夸奖照发"""
        think.save("oc_jia", "codex", intent="chat", kind="non_work", need="闲聊打听", block="无", unasked="无", say="暖回")
        for t in ("谢谢啦，那你们各自开发了哪些智能体呀", "不好意思打扰啦，季甲今天是不是找你聊过", "打扰啦，想了解下你平时用来做智能体的工具"):
            self.assertIn("非工作", self._forwork_blocked("oc_zi", t), t)
            self.assertIn("非工作", self._forwork_blocked("oc_zi", t, intent="correction"), t)
        for t in ("周乙，季甲托我夸夸你，这版功能太好用啦～", "刚才搞错啦，打扰你了", "没什么事啦，刚才打扰了～"):
            self.assertEqual(self._forwork_blocked("oc_zi", t), "", t)

    def test_courtesy_with_hidden_ask_needs_work(self):
        """不带问号、不写麻烦的问话和派活，不算单纯道谢"""
        for t in ("抱歉打扰，这周五之前把主图给到我哈", "辛苦了，记得把仓库地址补上", "谢谢啦，这批是谁在跟"):
            self.assertFalse(triage.is_courtesy_or_closure(t), t)
        for t in ("谢谢你昨天给我的截图，已经用上啦", "辛苦啦，我把原单配好了", "不管怎么样都谢谢你", "仓库地址已经补上啦，谢谢",
                  "原表链接不用找啦，我直接按原单配，发出后把跟踪号给你", "不用找啦，等下把图发给你"):
            self.assertTrue(triage.is_courtesy_or_closure(t), t)

    def test_inherited_kind_does_not_hide_overdue_sample(self):
        """寄件要找人调货，这一轮多半定成 coord：在办没写 --kind 时照寄件算，两天没发照判急；写明的照写的算"""
        now, old = ts(2026, 12, 18, 15, 0), ts(2026, 12, 10, 10, 0)
        clocked = "ou_acheng"   # 登记成按拿到地址起算的人
        p = mock.patch.dict(rush.ADDRESS_CLOCK, {clocked: "阿澄"})
        p.start()
        self.addCleanup(p.stop)

        def judged(title, oid=None, kind=None):
            tid = todos.add(title, "陈丙", "等周乙调货", now + 3600, "发出并告知", for_open_id=oid, chat_id="oc_jia", kind=kind, now=now)
            store.db().execute("UPDATE todos SET created_at=? WHERE id=?", (old, tid))
            r = store.db().execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()
            store.db().execute("DELETE FROM todos")
            return r["kind"], rush.judge(store.db(), r, now)

        for k in ("coord", "exec", "query", "ack"):
            think.save("oc_jia", "codex", intent="delegate", kind=k, need="寄件", block="等调货", unasked="无", say="去调货")
            for oid in (None, clocked):
                kind, why = judged("阿宁 灯光样品寄出", oid)
                self.assertIsNone(kind)
                self.assertIn("2 个工作日", why or "")
        self.assertEqual(judged("阿宁 灯光样品寄出", kind="coord"), ("coord", None))   # 在这件上写明的照写的算
        think.save("oc_jia", "codex", intent="delegate", kind="query", need="对账", block="无", unasked="无", say="对账")
        self.assertEqual(judged("样品费用统计"), ("query", None))   # 统计、对账、通知配置照旧不判

    def test_reactions_never_swallows_directives_or_heartfelt_praise(self):
        """30 天复盘真实误吞用例：指令「好哦，你谢谢他吧」和真心夸 Odo 绝不静默吞成纯表情"""
        for msg in (
            "好哦，你谢谢他吧",
            "帮我夸一下开发，今天这功能太好用了",
            "你太棒了",
            "@_user_1 你好棒哦",
            "好爱你，太棒了！",
            "谢谢你太棒了",
            "你好聪明呀！",
            "厉害[赞]",
        ):
            self.assertFalse(reactions.is_pure_emotion(msg), f"不应被吞成纯表情：{msg}")
        # 纯贴纸和常规道谢大笑照旧静默收尾，不浪费额度
        for pure in ("谢谢啊", "好的谢谢", "哈哈哈哈", "thank you Odo..", "[赞]", "[比心]", "[鼓掌][鼓掌]"):
            self.assertTrue(reactions.is_pure_emotion(pure), f"应保持纯情绪：{pure}")

    def test_rush_cost_ok_allows_short_deadlines_blocks_empty_mood(self):
        """短期限写法（「今天17:00前发」「3点前要发」「今天截单」「加拿大仓在催」）不误拦，空喊急仍拦"""
        r = {"for_name": "季甲（Jia）"}
        for ok in ("今天17:00前发", "3点前要发", "今天截单", "下班前要交仓", "加拿大仓在催", "今天要回客户",
                   "客人在等", "仓库在催，两票今天要下推", "12 月内要送到印尼", "赛事 12-20 要用"):
            self.assertTrue(rush.cost_ok(ok, r), f"真后果不应被误拦：{ok}")
        for bad in ("", "急急急，Jia 在等答复", "他要马上知道结果", "急急急，约19:25前反馈", "即刻执行", "本人很急", "闲聊好奇"):
            self.assertFalse(rush.cost_ok(bad, r), f"空催/闲聊应被拦：{bad}")

    def test_rush_scan_stops_93pct_auto_urgent_false_positives(self):
        """30 天 14 次自动判急 13 次误判复盘：通知配置/历史对账/轨迹复查/等外部回信/刚撤急件不再误判，真寄件超时照判"""
        now = ts(2026, 12, 18, 15, 0)
        old_t = ts(2026, 12, 10, 10, 0)
        # 1) 四个真实历史误判标题（legacy kind=None）
        fp_cases = [
            ("海外仓群第 4 步与样品寄出进度通知", "等确认通知设置", "通知规则生效", None),
            ("两票样品核实际发货日期与运单归属", "Odo 复核发货日期", "对账完成", None),
            ("两笔澳洲样品寄出复查", "Odo 复查通邮轨迹", "轨迹正常", None),
            ("每周发货 2026-12-14", "等仓库下推", "下推完成", None),
            # 2) 明确标了 kind='query' 的查数任务，哪怕标题带样品也不按寄件超时判
            ("样品费用统计", "Odo 汇总本月样品费用", "出表告诉运营", "query"),
            # 3) #6 真实场景：等外部收件人本人回邮件核税号（无论开头写"等外部"还是"等 <名字> 在原信...回信"）
            ("Pat 西班牙样品包裹", "等外部收件人回信核对税号", "发出并告知", "ship"),
            ("Pat Moore 西班牙包裹", "等 Pat Moore 在原信 4089 对照证件回信", "发出并告知", "ship"),
        ]
        fp_ids = []
        for title, wait, done, kind in fp_cases:
            tid = todos.add(title, "林小澄（Tess）", wait, now + 3600, done, chat_id="oc_jia", kind=kind, now=now)
            store.db().execute("UPDATE todos SET created_at=? WHERE id=?", (old_t, tid))
            fp_ids.append(tid)

        # 4) 真·寄件超时且等内部调货：照常判急
        real_ship = todos.add("阿宁 灯光样品寄出", "周小禾（Nina）", "等木子调货", now + 3600, "发出并告知", chat_id="oc_jia", kind="ship", now=now)
        store.db().execute("UPDATE todos SET created_at=? WHERE id=?", (old_t, real_ship))

        got = [x["id"] for x in rush.scan(now, dry_run=True)]
        self.assertEqual(got, [real_ship], f"误判了非寄件/外部等待件：{got} vs expected {[real_ship]}")

        # 5) 被明确 --urgent none 撤过的寄件，10 分钟后不再反复重判（修 #6 10 分钟内重判两次）
        rush.scan(now)
        with mock.patch.object(store, "now", return_value=now + 60):
            todos.note(real_ship, "核过暂时不用急", urgent="none")
        self.assertEqual(rush.scan(now + 600, dry_run=True), [])
        # 过了一个完整工作日还没发出才重新提醒
        self.assertEqual([x["id"] for x in rush.scan(ts(2026, 12, 22, 10, 0), dry_run=True)], [real_ship])


if __name__ == "__main__":
    unittest.main()
