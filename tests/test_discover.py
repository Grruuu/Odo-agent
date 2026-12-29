"""回完一条后的发掘复查（discover.py）：哪些回话要追问 Codex 补登记开发需求 / 提议能力。

主人 11-26：同事问「你有对接企业微信不」，Odo 回「我这边还没接企业微信～」就结束了，没登记也没告诉他。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest

from odo import discover


class TriggerTest(unittest.TestCase):
    def test_wecom(self):
        t = discover.triggers(["我这边还没接企业微信～有哪条消息想让我看，贴到这个飞书对话里就行，截图也可以"], ["你有对接企业微信不"])
        self.assertEqual([k for k, _ in t], ["cant"])

    def test_signed_reminder(self):
        t = discover.triggers(["可以～查到签收就提醒你"], ["可以跟进已经发出去的包裹的物流状态吗，签收了给我提醒？"])
        self.assertEqual([k for k, _ in t], ["recur"])

    def test_cant_phrases(self):
        for s in ["这个暂时做不了", "得你自己去ERP点删除", "只能你本人在页面上作废", "我这边没有这个权限",
                  "发过截个图给我，我来记", "去亚马逊后台导出明细发我", "你在CRM里发就行", "麻烦用平时的邮件问一下",
                  "先在ERP取消物流单", "复制这段发给客户"]:
            self.assertEqual([k for k, _ in discover.triggers([s], [])], ["cant"], s)

    def test_relay_phrases(self):
        for s in ["我去找小唐调一下虚拟仓", "请审批人去ERP审一下"]:
            self.assertEqual([k for k, _ in discover.triggers([s], [])], ["relay"], s)
        self.assertEqual([k for k, _ in discover.need_followup([("relay", "找小唐调一下虚拟仓")], {"dev": 0, "abilities": 0})], ["relay"])
        self.assertEqual(discover.need_followup([("relay", "找小唐调一下虚拟仓")], {"dev": 1, "abilities": 0}), [])
        self.assertIn("确认卡", discover.build_prompt("小唐", [("relay", "找小唐调一下虚拟仓")]))

    def test_asked_send_group(self):
        """同事问「是你帮我发到群里吗？还是需要我自己操作」，Odo 回「发群这步你来就行」，没登记成开发需求"""
        ask = "OK 到时候是你帮我发到群里吗？还是需要我自己操作?"
        said = "12 箱和 34 箱两票的面单都齐啦\n\n发群这步你来就行。在 OMS 下载面单，保存货代渠道后点“复制群发文本”，把文件和文字一起发群里"
        self.assertEqual([k for k, _ in discover.triggers([said], [ask])], ["cant"])
        said2 = "面单都齐啦，你在 OMS 下载面单，复制群发文本一起发群里"
        t = discover.triggers([said2], [ask])
        self.assertEqual([k for k, _ in t], ["ask"])
        self.assertEqual([k for k, _ in discover.need_followup(t, {"dev": 0, "abilities": 0})], ["ask"])
        p = discover.build_prompt("小禾", t)
        self.assertIn("让 Odo 能替用户做", p)
        self.assertIn("dev card", p)

    def test_ask_answered_by_doing_no_trigger(self):
        """他问能不能帮他，Odo 直接替他办了：不追问"""
        for said in ["发好了，已经替你发到群里啦", "查到了：这票 12-08 签收"]:
            self.assertEqual(discover.triggers([said], ["你能帮我发到群里吗"]), [], said)
        self.assertEqual(discover.triggers(["你在 OMS 下载面单就行"], ["面单好了吗"]), [])  # 他没要 Odo 替他做

    def test_check_from_message_and_user(self):
        from odo import devreq, store
        devreq._db().execute("DELETE FROM dev_requests")
        c = store.db()
        now = store.now()
        c.execute("INSERT OR REPLACE INTO messages (message_id, chat_id, msg_type, create_time, sender_type, content) VALUES (?,?,?,?,?,?)",
                  ("om_ask", "oc_xh", "text", (now - 600) * 1000, "user", '{"text": "是你帮我发群吗"}'))
        got = discover.check("oc_xh", now - 5, "om_ask")
        self.assertIn("是你帮我发群吗", got["user"])
        rid = devreq.add("oms", "替用户发群", "原话", "说明", "小禾", "oc_xh", "om_ask", have="查过手册和现有命令，都办不了这一步")
        c.execute("UPDATE dev_requests SET created_at=? WHERE id=?", (now - 3600, rid))
        devreq.deployed(rid, "上线了")   # 别的会话把旧需求标上线，不算这一轮登记了
        self.assertEqual(discover.check("oc_xh", now - 5)["dev"], 0)
        devreq.add("odo", "别人会话的", "原话", "说明", "别人", "oc_other", "om_9", have="查过手册和现有命令，都办不了这一步")
        self.assertEqual(discover.check("oc_xh", now - 5)["dev"], 0)   # 别的会话刚登记的，不算这里交代了

    def test_plain_reply_no_trigger(self):
        t = discover.triggers(["Chris 的电池今天才打包，周一上午再查通邮轨迹"], ["还没那么快，仓库今天才打包"])
        self.assertEqual(t, [])

    def test_need_followup(self):
        trig = [("cant", "还没接企业微信"), ("recur", "签收了提醒我")]
        self.assertEqual([k for k, _ in discover.need_followup(trig, {"dev": 0, "abilities": 0})], ["cant", "recur"])
        self.assertEqual([k for k, _ in discover.need_followup(trig, {"dev": 1, "abilities": 0})], [])  # 登记了开发需求，两类都算交代了
        self.assertEqual([k for k, _ in discover.need_followup(trig, {"dev": 0, "abilities": 1})], ["cant"])

    def test_prompt(self):
        p = discover.build_prompt("老周（Zeke）", [("cant", "我这边还没接企业微信～")])
        self.assertIn("dev add", p)
        self.assertIn("复查：", p)
        self.assertIn("还没接企业微信", p)

    def test_untold(self):
        """登记了开发需求，只说「已经记给主人了」，同事追问「为什么你不能代办」才知道在开发"""
        got = {"dev": 1, "abilities": 0, "told_needed": ["让 Odo 复制样品领用单"]}
        bad = ["BX-1024 这张我还没建。样品领用单我还不能代办，已经记给主人了\n\n这次得你在ERP复制一张自己领用的旧单"]
        good = ["样品领用单我现在还不会建，已经交给我的开发老大主人去做啦，他一般一小时内就能做好，好了我马上告诉你"]
        self.assertEqual([k for k, _ in discover.need_followup([], {**got, "odo": bad})], ["untold"])
        self.assertEqual(discover.need_followup([], {**got, "odo": good}), [])
        self.assertEqual(discover.need_followup([], {**got, "odo": []}), [])  # 这一轮没说话
        self.assertEqual(discover.need_followup([], {**got, "odo": bad, "told_needed": []}), [])
        self.assertIn("做好了你来告诉他", discover.build_prompt("阿澄", [("untold", "让 Odo 复制样品领用单")]))

    def test_untold_group_reply_back(self):
        """群里：交给主人查 / 核、说了查到会回群，不再追问；只说「记给主人了」照样追问"""
        got = {"dev": 1, "abilities": 0, "told_needed": ["工单系统识别自动回信"]}
        for good in (["老周这封已交给主人查，查到会回群，急件先手动贴原文"],
                     ["主人会核对周末这几封来信，核好后回群"],
                     ["这个已经在开发了，做完会回群跟大家说"]):
            self.assertEqual(discover.need_followup([], {**got, "odo": good}), [], good)
        self.assertEqual([k for k, _ in discover.need_followup([], {**got, "odo": ["这个我记给主人了，先手动处理一下"]})], ["untold"])

    def test_check_lists_dev_of_this_chat(self):
        from odo import devreq, store
        devreq._db().execute("DELETE FROM dev_requests")
        t = store.now() - 5
        rid = devreq.add("odo", "建样品领用单", "阿澄原话", "说明", "阿澄", "oc_ac", "om_1", have="查过手册和现有命令，都办不了这一步")
        devreq.add("odo", "别人的", "原话", "说明", "别人", "oc_other", "om_2", have="查过手册和现有命令，都办不了这一步")
        self.assertEqual(discover.check("oc_ac", t)["told_needed"], ["建样品领用单"])
        devreq.deployed(rid, "上线了")
        self.assertEqual(discover.check("oc_ac", t)["told_needed"], [])  # 已能用，不用再说在开发


if __name__ == "__main__":
    unittest.main()
