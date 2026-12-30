"""发前说话检查（style.py，codex/wording.md）：只兜底能机械认出来的 AI 腔，正常口语不能误拦。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from unittest import mock

from odo import style  # noqa: E402
from odo import __main__ as cli  # noqa: E402

TONE_MD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "codex", "tone.md")


class StyleTest(unittest.TestCase):
    def test_flags_report_tone(self):
        bad = "小唐已确认调货，Chris 的电池补寄单 **XSDS26112400018** 接下来需要核验库存、重新提交发货。如有疑问随时联系我"
        got = style.check(bad)
        self.assertTrue(any("核验" in p for p in got))
        self.assertTrue(any("客服腔" in p or "套话" in p for p in got))
        self.assertTrue(style.check("下面我来说明一下进度：已经发货了"))
        self.assertTrue(style.check("已进行提交"))
        self.assertTrue(style.check("结果出来了——审批过了——"))
        self.assertTrue(style.check("发出去啦！！"))
        self.assertEqual(style.check("发出去啦！运单号 **UL749734403YP**"), [], "单个感叹号可以")

    def test_flags_long_sentence_paren_and_inline_choice(self):
        # 段不长、全文不超，但一句串了几件事、括号里塞一串时间
        bad = ("直播每场 20 分钟，以后按你昨天说的开播后十分钟开始（北京早上十点十分起 5 场、下午两点十分起 7 场），"
               "还是照最近后台的整点、半点排（北京早上十点到十二点五十共 6 场，下午两点到五点五十共 8 场）？")
        got = style.check(bad)
        self.assertTrue(any(p.startswith("一句话") for p in got), got)
        self.assertTrue(any(p.startswith("括号里") for p in got), got)
        self.assertTrue(any("二选一" in p for p in got), got)
        good = ("直播每场 20 分钟，开始时间你定一下？\n"
                "1. 按你昨天说的开播后十分钟：早上十点十分起 5 场，下午两点十分起 7 场\n"
                "2. 照后台最近的整点、半点：早上十点到十二点五十 6 场，下午两点到五点五十 8 场")
        self.assertEqual(style.check(good), [])
        opts = ("上新每场 15 分钟，开始时间你定一下？\n1. 开场后五分钟：上午 9:05 起 4 场，晚上 20:05 起 6 场\n"
                "2. 整点排：上午 9:00–10:00 共 4 场，晚上 20:00–22:00 共 8 场")
        self.assertEqual(style.check(opts), [], "编号选项里的几点几分不算报时间")
        self.assertTrue(any("几点几分" in p for p in style.check("9:05 出的面单，20:05 又补了一张")))
        # 主人 12-08：要对方定建不建，两场的时间段都得写出来
        ask = "阿青，08:30–08:50 这场跟后台已有的 08:40–09:00 那场重叠 10 分钟，我还没建，要照样建吗？回我建或者不建就行"
        self.assertEqual(style.check(ask, intent="ask_decision"), [])
        self.assertTrue(any("几点几分" in p for p in style.check(ask)), "不是让对方决定的照旧拦")
        short = "阿青，08:30–08:50 这场跟后台已有的 08:40–09:00 那场重叠 10 分钟，我还没建。你看这场照样建，还是不建呀？"
        self.assertEqual(style.check(short, intent="ask_decision"), [], "二选一只量问的那句")
        self.assertTrue(any("二选一" in p for p in style.check(
            "我还没建。你看是照模板复制最近那一场、再把开始时间改到下午三点，还是干脆重新建一个二十分钟的新场次呀？")))
        three = "08:30–08:50、08:40–09:00、08:55–09:15 这三场排得很挤，要照样建吗？"
        self.assertTrue(any("几点几分" in p for p in style.check(three, intent="ask_decision")), "三个时间段还是太多")
        self.assertTrue(any("几点几分" in p for p in style.check("9:05 出的面单，20:05 又补了一张", intent="ask_decision")))
        for ok in ["三份（ML05、灯光、GL01）都写好啦", "还剩两张对不上，BX-1024 是 0068 还是 0069 呀？",
                   "直播复制最近一场可以吗，还是有固定模板？",
                   "至于那两条抖音……呜，是我随手搜到的，数据都没看就说推荐，被老周一问就露馅了😵 那两条算不上好内容，当我没发吧"]:
            self.assertEqual([p for p in style.check(ok) if p.startswith(("一句话", "括号里", "让对方"))], [], ok)

    def test_flags_too_many_sentences_in_paragraph(self):
        # 一段 80 字不超长，可塞了四句、四件事
        bad = ("北美客服停了自动派单，新来信和重开的旧单都不会派给个人\n\n"
               "阿青和小周看到的全部、未回复、已完成都是同一批单。一人回复或点完成，另一边也同步。"
               "之前派过的单，两人照样能在共享列表处理。以后手动派给自己的单才会进待我")
        got = style.check(bad)
        self.assertTrue(any("段 76 字" in p for p in got), got)
        good = ("北美客服停了自动派单，新来信和重开的旧单都不会派给个人\n\n"
                "阿青和小周现在看的是同一批单，谁回了另一边都看得到。只有手动派给自己的才进待我")
        self.assertEqual([p for p in style.check(good) if "句（" in p], [], style.check(good))

    def test_flags_unrequested_wording(self):
        # 真实发过的三条
        for bad in ["还没问过的可以发这句：\nHi! Is your post live?", "可以这样说：Hi sebocoach, dein Paket ist da!",
                    "换货的有三位。可以分别发这句：", "市场邮箱原信里可以这样问：", "你可以直接复制给客户"]:
            self.assertTrue(any("话术" in p for p in style.check(bad)), bad)
        for ok in ["7 位已经到货，可以发到货消息、聊视频脚本啦", "我昨天这样说：先等等", "可以跟客户说发货了"]:
            self.assertFalse(any("话术" in p for p in style.check(ok)), ok)

    def test_check_card(self):
        md = {"tag": "markdown", "content": "7 位已经到货"}
        self.assertEqual(style.check_card({"schema": "2.0", "body": {"elements": [md, {"tag": "table", "rows": [{"who": "a"}]}]}}), [])
        titled = {"header": {"title": {"tag": "plain_text", "content": "标题"}}, "body": {"elements": [md]}}
        self.assertTrue(any("标题栏" in p for p in style.check_card(titled)))
        titled["body"]["elements"].append({"tag": "button", "text": {"tag": "plain_text", "content": "确认"}})
        self.assertEqual(style.check_card(titled), [])
        nested = {"body": {"elements": [{"tag": "collapsible_panel", "elements": [{"tag": "markdown", "content": "可以这样说：Hi"}]}]}}
        self.assertTrue(any("话术" in p for p in style.check_card(nested)))

    def test_flags_report_template_and_clock_times(self):
        # 主人 11-25：一行一个「名目：值」+「下一步：」；一条里一串几点几分
        bad = "这单没发出去\n- 销售单：XSDS26112300022\n- 当前状态：已审核-配货中\n下一步：换 UPS 重新配"
        self.assertTrue(any("汇报模板" in p for p in style.check(bad)))
        self.assertTrue(any("汇报模板" in p for p in style.check("下一步：我去问 老周")))
        self.assertTrue(any("几点几分" in p for p in style.check("16:22 请 老周 绑仓库，16:25 又试了一次")))
        for ok in ["运单号：**UL749734403YP**，这次走 USPS", "上班时间是 9:00–18:30", "明天 10:00 前给你",
                   "XSDS26112300022 没发出去，单子停在已审核-配货中。急的话我换 UPS 重新配，要我去问 老周 吗？",
                   "看这里 https://example.com/a:b"]:
            self.assertFalse(any("汇报模板" in p or "几点几分" in p for p in style.check(ok)), ok)

    def test_flags_log_tone(self):
        # 主人 11-24 第 8 条：写表后回「核对：读回一致 1 行」「联动：…」像系统日志
        for bad in ["改好了\n核对：读回一致 1 行", "联动：写完后其它字段也变了", "已读回确认，状态：已发货"]:
            self.assertTrue(any("系统日志腔" in p for p in style.check(bad)), bad)
        for ok in ["改好啦，改完又看了一遍，对得上", "表里自动化顺手把发货时间也改成今天了，同一天就不用改回",
                   "这单状态还是待发货，我盯着"]:
            self.assertFalse(any("系统日志腔" in p for p in style.check(ok)), ok)

    def test_flags_line_lists_and_bullets(self):
        # 发给同事的 brief 规律：冒号后三行看着怪；改成「·」又像 AI 写的
        lines = ("ML05、灯光、GL01 这三份 IG 版，都是这么写的：\n先交代拍什么、交几条、什么时候发\n"
                 "列卖点，贴产品链接\n按博主类型各给一个拍法\n\nAU05 那份你想照哪个写？")
        dots = "套路挺统一的～\n· IG 版：先交代拍什么\n· YouTube 版：口气更松"
        for bad in (lines, dots):
            self.assertTrue(any("清单" in p for p in style.check(bad)), bad)
        good = ("套路挺统一的～\n\nIG 版都是先交代拍什么、交几条，再列卖点和编号镜头\n\n"
                "YouTube 版口气松一些\n\nAU05 那份照哪个写？")
        options = "你看怎么发：\n1. 烟雾机改 R004\n2. 先只发灯"
        two_lines = "批啦～May 刚批的\n我这就提交发货"
        for ok in (good, options, two_lines):
            self.assertFalse(any("清单" in p for p in style.check(ok)), ok)

    def test_ranking_lines_allowed_short_lists_not(self):
        # 主人 12-02：高频问题那条 7 个类别挤一句难读；5 项以上的排名、统计可以一项一行
        rank = ("最常问的是订单，198 单～后面依次是\n补发 125\n退货退款 100\n物流 92\n保修 85\n"
                "取消订单 51\n修改订单 47\n\n范围是上周三个邮箱有来信的工单")
        self.assertFalse(any("清单" in p for p in style.check(rank)), style.check(rank))
        with_colon = "按标签数排：\n订单 198\n补发 125\n退货 100\n物流 92\n保修 85"
        self.assertFalse(any("清单" in p for p in style.check(with_colon)), style.check(with_colon))
        few = "按标签数排：\n订单 198\n补发 125\n退货 100"
        self.assertTrue(any("清单" in p for p in style.check(few)), "三四项还是写成一句")
        mixed = "这几张：\n订单 198\n补发 125\n退货 100\n物流 92\n保修那几张售后已经回过客户了，可以点完成"
        self.assertTrue(any("清单" in p for p in style.check(mixed)), "夹了整句的不算排名")

    def test_more_than_two_paras_go_blocks(self):
        # 超出两大段的发成富文本
        prose = "有一张要你回，#8125 客户又来信了\n\n维修单还在未回复，售后回过的点已完成\n\n其余都理好了，Kim 那单已退款"
        self.assertTrue(any("改成分块" in p for p in style.check(prose)), style.check(prose))
        blocks = ("**要你处理**\n1. **#8125** 充电支架：客户说寄错颜色，回他\n2. 维修单 #8031、#8040、#8052：售后回过的点 **已完成**\n\n"
                  "**已理好**\n- Kim（ULZ5501）已全额退款，客户同意；#7990 并进 #8002\n- 阿里已回的 4 张移出未回复\n"
                  "- 周末来信阿里都回过，不用补")
        self.assertEqual(style.check(blocks), [])
        wordy = "**要你处理**\n1. #8125 有新来信，麻烦回他一下就行啦\n2. 维修单 #8031 售后回过的就可以点已完成"
        self.assertTrue(any("软化词" in p for p in style.check(wordy)), style.check(wordy))
        long_item = ("**已理好**\n- Kim 那单不用再回了，因为已经全额退款，客户也回信同意了，往来都并进了同一张，已经移出未回复了\n"
                     "- 阿里已回的 4 张移出")
        self.assertTrue(any(p.startswith("分块第") for p in style.check(long_item)), style.check(long_item))
        self.assertEqual([p for p in style.check("收到～\n\n我这就去查") if "分块" in p], [])

    def test_bold_at_most_two(self):
        # 主人 12-02：#6512 加粗、同句 #6245 不加，「198 单」「#42」也加，分不清哪个要他动手
        bad = "**#6946** 要你回一下，**#6245** 并进了 **#6512**，已经移出未回复"
        self.assertTrue(any(p.startswith("加粗") for p in style.check(bad)))
        ok = "有一张要你回：**#6946** 客户又来信了。售后回过的点 **已完成** 就行"
        self.assertFalse(any(p.startswith("加粗") for p in style.check(ok)), style.check(ok))

    def test_real_good_messages_pass(self):
        for ok in ["收到～我去翻一下北美表，马上告诉你还有哪些没发货",
                   "电池单批下来了，但提交发货卡住：一号仓实物有 1 个，店铺虚拟仓是 0，ERP报<font color='red'>库存不足</font>\n\n我已经请小唐调 1 个过去，调好就接着发 🌥️",
                   "老周，麻烦帮忙给 **USPS_GA_电池** 绑一下仓库，选 **<font color='blue'>二号仓</font>** 就行～",
                   "主人这会儿在忙～你找他什么事？我先记下转给他"]:
            self.assertEqual(style.check(ok), [], ok)

    def test_gate_for_any_session_to_colleagues(self):
        a = type("A", (), {"style_ok": False, "to": "oc_amy"})()
        with mock.patch.dict(os.environ, {"ODO_OWNER": "codex", "FEISHU_OWNER_CHAT_ID": "oc_owner"}):
            with self.assertRaises(SystemExit) as e:
                cli._style_gate(a, "ERP现为已审核-待发货")
            self.assertEqual(e.exception.code, 5)
            a.to = "oc_owner"
            cli._style_gate(a, "ERP现为已审核-待发货")  # 发给主人不查
            a.to, a.style_ok = "oc_amy", True
            cli._style_gate(a, "ERP现为已审核-待发货")  # --style-ok 放行
        # 主人 12-01：Claude 开发会话发给同事的也查，对同事来说都是 Odo 在说话
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_claude", "FEISHU_OWNER_CHAT_ID": "oc_owner"}):
            a.style_ok = False
            with self.assertRaises(SystemExit):
                cli._style_gate(a, "后台建了 6 场，你看下对不对：\n北美 23:00、23:30\n14:30 那场没建\n有不对的跟我说")
        with mock.patch.dict(os.environ, {}, clear=True):
            cli._style_gate(a, "ERP现为已审核-待发货")  # 分不清是谁发的不查


class StockRepeatTest(unittest.TestCase):
    """口头禅换着说"""

    def test_认得出口头禅(self):
        self.assertEqual([c for c, _, _ in style.stock_clauses("好嘞，收到～这单我来盯 :OnIt:")], ["好嘞", "收到"])
        self.assertEqual([c for c, _, _ in style.stock_clauses("记下啦，谢谢你指路")], ["记下啦", "谢谢你指路"])
        self.assertEqual(style.stock_clauses("谢谢木子～ 那批 K12 今天发"), [], "带名字、说事的句子不算")

    def test_这段对话刚说过就打回(self):
        msg = style.stock_repeat("好嘞，我去建单", ["好嘞，收到～这单我来盯"], [])
        self.assertIn("「好嘞」这段对话刚说过", msg)
        self.assertIn("没问题", msg, "给可以换的说法")
        self.assertIsNone(style.stock_repeat("行，我去建单", ["好嘞，收到"], []))

    def test_最近到处都在说也打回(self):
        recent = ["好嘞，谢谢你指路", "记下啦，谢谢你指路", "谢谢你指路～", "别的话"]
        self.assertIn("说了 3 次", style.stock_repeat("谢谢你指路", [], recent))
        self.assertIsNone(style.stock_repeat("谢谢你指路", [], recent[:2]), "两次还不拦")
        self.assertIsNone(style.stock_repeat("K12 今天发出", ["K12 今天发出"], []), "不是口头禅的交给句式检查")

    def test_笑声一个长度就打回(self):
        # 笑声要换长短，不能一直是同一个
        self.assertEqual(style.laughs("哈哈哈你小子，嘿嘿 hhhh"), ["哈哈哈", "嘿嘿", "hhhh"])
        self.assertEqual(style.laughs("哈尔滨那票，HHH-20 支架有货"), [])
        msg = style.laugh_repeat("哈哈，凑近了也不教", ["别的话", "哈哈，悄悄话发你私聊啦"], [])
        self.assertIn("又是「哈哈」", msg)
        self.assertIn("照笑，换个长短", msg)
        self.assertIsNone(style.laugh_repeat("哈哈哈哈，凑近了也不教", ["哈哈，悄悄话发你私聊啦"], ["哈哈", "嘿嘿"]), "换了长短就放行")
        self.assertIsNone(style.laugh_repeat("哈哈，凑近了也不教", ["攻击平台的招我就不教啦～"], ["哈哈哈", "嘿嘿"]), "笑本身不拦")
        self.assertIn("又是「哈哈」", style.laugh_repeat("哈哈，早呀", [], ["哈哈哈", "哈哈"]), "别的会话刚这么笑过也换")
        self.assertIsNone(style.laugh_repeat("哈哈，早呀", ["K12 发出啦"] * style.LAUGH_CHAT + ["哈哈对"], []), "隔得远的不算")
        self.assertEqual(style.check("哈哈哈哈哈哈哈被你发现啦～"), [], "一长串笑声别的检查不拦")

    def test_笑声检查接在发送前(self):
        class A:
            style_ok = False; to = "oc_lab"; cmd = "send-note"
        env = {"FEISHU_OWNER_CHAT_ID": "oc_me", "FEISHU_OWNER_OPEN_ID": "ou_me"}
        with mock.patch.dict(os.environ, env), \
             mock.patch("odo.owner.current", return_value="claude:x"), \
             mock.patch("odo.send.peer_names", return_value=set()), \
             mock.patch("odo.send.recent_texts_all", return_value=[]), \
             mock.patch("odo.send.last_laughs", return_value=["嘿嘿"]), \
             mock.patch("odo.send.recent_texts", side_effect=lambda to, limit=5, days=7: ["哈哈，悄悄话发你私聊啦"]):
            for bad in ("哈哈，凑近了也还是那句，不教啦", "嘿嘿，凑近了也还是那句，不教啦"):
                with self.assertRaises(SystemExit) as e:
                    cli._style_gate(A(), bad)
                self.assertEqual(e.exception.code, 5)
            cli._style_gate(A(), "哈哈哈哈凑近了也还是那句，不教啦")

    def test_ask_streak(self):
        # 一刻钟里六条都以问句收尾
        a, b = "懂啦，建计划的是这四位嘛？组里需要互相改单嘛？", "一张计划只对一个 PON 嘛？这个号在哪一步填呀？"
        self.assertIn("连着第 3 条", style.ask_streak("标签和约车，分别是谁负责呀？", [a, b]))
        self.assertIsNone(style.ask_streak("标签和约车，分别是谁负责？", [a]), "第二条还在问，不拦")
        self.assertIsNone(style.ask_streak("够啦，规则我整理给开发了", [a, b]), "收住的不拦")
        self.assertIsNone(style.ask_streak("标签和约车，分别是谁负责？", ["条码的我记上了", a, b]), "中间隔了一条不是问的")
        blocks = "先按这样做～\n\n**我查到的**\n- 一张计划对一个 PON\n- 都从一号仓发\n\n**想问你**\n1. 标签是谁在做？"
        self.assertIsNone(style.ask_streak(blocks, [a, b]), "先摆再问的放行")

    def test_ask_ya_twice(self):
        self.assertIn("呀？", style.ask_streak("那标签是谁做呀？", ["这个号在哪一步填呀？"]))
        self.assertIsNone(style.ask_streak("那标签现在谁在做？", ["这个号在哪一步填呀？"]))

    @unittest.skipUnless(os.path.exists(TONE_MD), "发版包里没有 codex/")
    def test_ask_example_passes(self):
        """tone.md 给的示范自己要过说话检查，不然照着写会被打回"""
        with open(TONE_MD, encoding="utf-8") as f:
            part = f.read().split("## 跟提需求的人对规则", 1)[1].split("```")[1]
        demo = "\n".join(x[2:] if x.startswith("  ") else x for x in part.strip("\n").split("\n")).strip()
        self.assertTrue(style.structured(demo))
        self.assertEqual(style.check(demo, intent="ask_info"), [])

    def test_sorry_repeat(self):
        """一个多小时里「刚才是我问偏了」「是我多问了」连着认了两次（主人 12-20）"""
        last = ["3 号箱对不上，是箱号填错了", "明白啦，同一个箱号对上了两种货。刚才是我问偏了，排版那句不用回了"]
        msg = style.sorry_repeat("是我多问了，贴标和发运进度不用回啦。箱号、数量我接着核对", last)
        self.assertIn("问偏", msg)
        self.assertNotIn("怪我", msg)
        self.assertIsNone(style.sorry_repeat("是我多问了，贴标不用回啦", last[:1]), "前面没认过，这道不拦")
        self.assertIsNone(style.sorry_repeat("标签号没按箱内商品配，所以对不上", last))
        for t in ("不好意思呀，刚才催错人了", "怪我，看成另一张单了", "抱歉，单号是我说错了", "我问错人啦", "刚才问多了"):
            self.assertTrue(style.sorry(t), t)
        for t in ("不好意思，能帮我看下这单吗", "不好意思哈，麻烦再发一次", "地址是不是填错了", "我多问一句，这批带电吗",
                  "仓库那边搞错了两箱", "没问错，就是这单"):
            self.assertIsNone(style.sorry(t), t)


if __name__ == "__main__":
    unittest.main()


class DeadlineRepeatTest(unittest.TestCase):
    """同一个日期不反复强调"""

    def test_认出期限(self):
        self.assertEqual(style.deadlines("这票急，收件人 1 月 11 日离开，得在那之前送到"), {"1 月 11 日"})
        self.assertEqual(style.deadlines("这票急着在 1 月 11 日前送到，辛苦啦"), {"1 月 11 日"})
        self.assertEqual(style.deadlines("阿宁 1/11 离开曼谷"), {"1 月 11 日"})
        self.assertEqual(style.deadlines("这票急着在 12 月底前送到巴厘岛 80115"), {"12 月"})
        self.assertEqual(style.deadlines("印尼急件 XSDS26120900157_1_1 要在 12 月送到"), {"12 月"})
        self.assertEqual(style.deadlines("12 月 3 日下的单，快递 12/09 有轨迹"), set())
        self.assertEqual(style.deadlines("新号 311478367013 还是打不出面单"), set())

    def test_同一期限又说就拦(self):
        before = ["曼谷这票有点急，收件人 1 月 11 日就离开了，得在那之前送到"]
        self.assertIn("1 月 11 日", style.deadline_repeat("能帮忙拿 311478367013 的面单交仓吗？这票急着在 1 月 11 日前送到", before))
        indo = ["这票急着在 12 月底前送到巴厘岛 80115，走香港U记的话，建议最晚哪天交寄呀？"]
        self.assertIn("12 月", style.deadline_repeat("K-02 的材质现在还是 31 个字\n这票急着在 12 月底前送到印尼", indo))

    def test_不重报就放行(self):
        before = ["曼谷这票有点急，收件人 1 月 11 日就离开了，得在那之前送到"]
        self.assertIsNone(style.deadline_repeat("按你说的试了，曼谷这票已经转到待发货\n能帮忙从递四方直接拿 311478367013 的面单交仓吗？", before))
        self.assertIsNone(style.deadline_repeat("这票收件人 1 月 11 日离开，得在那之前送到", []), "头一回说照发")
        self.assertIsNone(style.deadline_repeat("这票得 1 月 20 日前到", before), "另一个期限照发")


class UrgencyRepeatTest(unittest.TestCase):
    """主人 12-16 查重复后让加：同一个人半天里收到好几条「今天急着要」「急用」"""
    SAID = ["GMC 这边麻烦先把账号加为最高管理员，重审和开发都等着用，有点急，今天几点能加呀？"]

    def test_又说急就拦(self):
        self.assertIn("说过急", style.urgency_repeat("May 刚说 GMC 权限这事麻烦你加急处理一下～阿宁今天要核重审结果", self.SAID))
        wei = ["这 5 款有点急，辛苦优先帮忙调一下～ C00B6601 ×7 → 独立站HWS"]
        self.assertIn("说过急", style.urgency_repeat("佳能赛事急用的 C00B6601，7 件移到独立站HWS，这步是你这边提交吗？", wei))

    def test_不说急照发(self):
        self.assertIsNone(style.urgency_repeat("AU05 美英的受限提示看到了～左边「通知」里有重审结果吗？", self.SAID))
        self.assertIsNone(style.urgency_repeat("这票有点急，今天能加吗？", []), "头一回说照发")

    def test_报自己加急的不算(self):
        self.assertFalse(style.urgent_said("DHL 和顺丰国际加急问 老周 一个多小时了，还没回"))
        self.assertFalse(style.urgent_said("Chris 的 C60 等周工复测一天多了，我按急件跟"))
        self.assertFalse(style.urgent_said("急着看结果的话，可以先在 GMC 里查"))
        self.assertFalse(style.urgent_said("不急，有空回就好"))
        self.assertTrue(style.urgent_said("这票急用，今天能帮忙调齐吗？"))

    def test_另一票照发(self):
        bkk = ["曼谷这票有点急，收件人 1 月 11 日就离开了"]
        self.assertIsNone(style.urgency_repeat("XSDS26121500038 取号报物流渠道不存在，急着整单下推", bkk), "新单号")
        self.assertIsNone(style.urgency_repeat("这票急着在 12 月底前送到巴厘岛 80115", bkk), "新期限")
        self.assertIsNone(style.urgency_repeat("佳能赛事急用 C00B6601 ×7，麻烦提一下移货", bkk), "新 SKU")


class SameyTest(unittest.TestCase):
    """物流群里两次同一句式"""

    def test_same_pattern_with_different_names(self):
        old = "<at id=ou_x></at> 收到～长河 11 月 24 日的新报价我这就更新进系统"
        new = "<at id=ou_y></at> 收到～锐闻和中集中东的新报价我这就更新进系统"
        self.assertIn("句式差不多", style.samey(new, [old]))

    def test_different_replies_and_short_ones_pass(self):
        self.assertIsNone(style.samey("Chris 的电池单已经提交成功啦，等仓库发出去就有轨迹了～",
                                      ["小唐把货调好啦，我这就给 Chris 的电池单重新提交发货，有号马上告诉你"]))
        self.assertIsNone(style.samey("谢谢 老周～", ["谢谢小唐～"]))
        self.assertIsNone(style.samey("收到～长河的新报价我更新好啦", []))


class StiffnessTest(unittest.TestCase):
    """解释自己怎么想、目的从句、一段太长"""

    def test_stiff_reply_is_bounced(self):
        hard = ("我想到穿搭，是因为一个人拍全身时得找地方放手机，MA83 吸在镜面上，刚好能腾出双手。但只看穿搭成片，观众确实看不见支架做了什么。"
                "我把使用场景想到了，漏想了产品怎么入镜。穿搭先放一放，等看过立项时的用户需求，再选主打场景")
        got = " ".join(style.check(hard))
        self.assertIn("解释自己", got)
        self.assertIn("第 1 段", got)
        self.assertIn("目的从句", " ".join(style.check("我会把原文发你，方便你直接跟产品经理聊")))

    def test_soft_reply_passes(self):
        soft = ("哈哈被你问住了～我当时想的是拍全身没地方放手机，MA83 吸玻璃上刚好腾出手\n\n"
                "不过你说得对，成片里根本看不出支架，这个角度不明显，先放一放")
        self.assertEqual(style.check(soft), [])


class NameOpeningTest(unittest.TestCase):
    """同一个人连收四条开头叫名字的"""

    def test_names_of(self):
        self.assertEqual(style.names_of("周禾（Nina/小核桃）"), {"周禾", "Nina", "小核桃"})
        self.assertIn("周禾", style.names_of("周禾"))

    def test_detects_vocative_opening(self):
        names = style.names_of("周禾（Nina/小核桃）")
        self.assertEqual(style.name_opening("Nina，你的飞书邮箱已经接通啦～", names), "Nina")
        self.assertEqual(style.name_opening("可以呀，Nina～我来私聊她们", names), "Nina")
        self.assertIsNone(style.name_opening("你的飞书邮箱已经接通啦～", names))
        self.assertIsNone(style.name_opening("好的，我转告 Nina 啦", names))
        self.assertIsNone(style.name_opening("Nina，你好", set()))

    def test_gate_blocks_only_mid_conversation(self):
        class A:
            style_ok = False; to = "oc_dora"; cmd = "send-note"
        env = {"FEISHU_OWNER_CHAT_ID": "oc_me", "FEISHU_OWNER_OPEN_ID": "ou_me"}
        with mock.patch.dict(os.environ, env), \
             mock.patch("odo.owner.current", return_value="codex"), \
             mock.patch("odo.send.peer_names", return_value={"Nina"}), \
             mock.patch("odo.send.recent_texts", side_effect=lambda to, limit=5, days=7: ["邮箱卡片发你啦"]):
            with self.assertRaises(SystemExit) as e:
                cli._style_gate(A(), "Nina，你的飞书邮箱已经接通啦～")
            self.assertEqual(e.exception.code, 5)
            cli._style_gate(A(), "你的飞书邮箱已经接通啦～")  # 不叫名字就放行
        with mock.patch.dict(os.environ, env), \
             mock.patch("odo.owner.current", return_value="codex"), \
             mock.patch("odo.send.peer_names", return_value={"Nina"}), \
             mock.patch("odo.send.recent_texts", return_value=[]):
            cli._style_gate(A(), "Nina，你的飞书邮箱已经接通啦～")  # 隔了半天第一次找他，可以叫一次

    def test_edit_relative_opening(self):
        # 主人 12-11：对方没读过原来那条，改完开头是「小禾这票改分箱啦」
        self.assertEqual(style.edit_relative("小禾这票改分箱啦。BX-1024 从一号仓寄澳洲，通邮纯电池线路能收吗？"), "改分箱啦")
        self.assertEqual(style.edit_relative("渠道换成 UPS 啦，运单号 **1Z999**"), "换成 UPS 啦")
        self.assertTrue(style.edit_relative("更正一下，是 3 块电池"))
        self.assertTrue(style.edit_relative("刚才说的不对，是 3 块电池"))
        for ok in ("BX-1024 从一号仓寄澳洲，箱里只有 3 块电池，通邮纯电池线路能收吗？",
                   "地址改成悉尼了吗？", "改好啦，表里第 3 行", "帮你把地址改成悉尼了", "表已经改完啦", "改成 FedEx 吧", "发出去啦"):
            self.assertIsNone(style.edit_relative(ok), ok)

    def test_gate_edit_relative_only_when_unread(self):
        class A:
            style_ok = False; to = None; cmd = "edit-note"; message_id = "om_1"
        env = {"FEISHU_OWNER_CHAT_ID": "oc_me", "FEISHU_OWNER_OPEN_ID": "ou_me"}
        text = "小禾这票改分箱啦。箱里只有 3 块电池，通邮纯电池线路能收吗？"
        with mock.patch.dict(os.environ, env), mock.patch("odo.owner.current", return_value="local_claude"):
            with mock.patch("odo.send.read_by_anyone", return_value=False):
                with self.assertRaises(SystemExit) as e:
                    cli._style_gate(A(), text, "oc_vito")
                self.assertEqual(e.exception.code, 5)
                cli._style_gate(A(), "箱里只有 3 块电池，通邮纯电池线路能收吗？", "oc_vito")
            with mock.patch("odo.send.read_by_anyone", return_value=True):
                cli._style_gate(A(), text, "oc_vito")  # 他读过原来那条，说改了什么是对的


class PunctSpaceTest(unittest.TestCase):
    """11-26 下午：Codex 照语气示范句在「～」「，」后面空一格再接下一句"""

    def test_space_after_cjk_punct(self):
        self.assertTrue(any("多了空格" in p for p in style.check("截个图给我就行～ 我帮你记下")))
        self.assertTrue(any("多了空格" in p for p in style.check("发截图也可以， 我看完跟你说")))

    def test_no_space_ok(self):
        self.assertFalse(any("多了空格" in p for p in style.check("截个图给我就行～我帮你记下")))
        self.assertFalse(any("多了空格" in p for p in style.check("运单号是 UL749734403YP，明天到")))


class OpeningAndTildeTest(unittest.TestCase):
    """11-26：不叫名字后「看下……」开头像下命令；「～」每句都带像模板"""

    def test_bare_imperative_opening(self):
        self.assertTrue(any("光秃秃" in p for p in style.check("看下 16:45 那张报名表，原来空着的补上了")))
        self.assertFalse(any("光秃秃" in p for p in style.check("刚才那张报名表又补上了 15 单的申请号")))

    def test_too_many_tildes(self):
        self.assertTrue(any("「～」用了" in p for p in style.check("接通啦～查好了～点一下就好～")))
        self.assertFalse(any("「～」用了" in p for p in style.check("接通啦～要查回邮件跟我说一声就行")))


class LinkLengthTest(unittest.TestCase):
    def test_long_link_counts_as_visible_text(self):
        """给同事发近千字符的授权链接，被当成「正文太长」拦下；链接只算看得见的字"""
        from odo import style
        url = "https://accounts.feishu.cn/open-apis/authen/v1/authorize?scope=" + "x" * 900
        self.assertEqual(style.check(f"按钮点不动的话，[点这里在浏览器打开]({url})"), [])
        self.assertEqual(style.check(f"按钮点不动的话，复制这个链接到浏览器打开：{url}"), [])


class CornerQuotesTest(unittest.TestCase):
    """禁直角引号「」，鼓励自然断句"""

    def test_flags_corner_quotes(self):
        bad = "「下推发货单 CG-2031」办好了：CG-2031 已下推发货单 EX-7731 并提交审核"
        self.assertTrue(any("直角引号" in p for p in style.check(bad)))
        self.assertTrue(any("直角引号" in p for p in style.check("现在是「待提交」")))

    def test_natural_push_reply_and_chinese_quotes_pass(self):
        self.assertEqual(style.check("CG-2031 下推好啦，发货单号是 EX-7731，审核也一起提交了"), [])
        self.assertEqual(style.check("刚才说“BX-1024 那张单先停着”是我说错了，抱歉～"), [])


class DraftTest(unittest.TestCase):
    """给运营看的英文邮件草稿不算段数"""
    ASK = "Nolan 那封原邮件我打算这样回，你看行吗？看好我再出确认卡～"
    DRAFT = "Hi Nolan,\n\nA quick update: the load capacity is now 8 kg.\n\nPlease use that figure in your video. Thanks!"

    def test_附的英文草稿不算段(self):
        self.assertEqual(style.check(f"{self.ASK}\n\n{self.DRAFT}"), [])

    def test_草稿外的中文照查(self):
        self.assertTrue(any("写了" in p for p in style.check(f"{self.ASK}\n\n第二段说点别的\n\n{self.DRAFT}\n\n草稿后面又写中文")))

    def test_整条英文不算草稿(self):
        t = "Hi Rina,\n\nI found three creators.\n\nTwo more to check.\n\nWill update soon."
        self.assertEqual(style.outside_draft(t), t)

    # 给外国客户的越南语稿：不以 Hi 开头，写成一长段或一款一行，都被打回
    VN_ASK = "给 Mai 的越南语写好啦，麻烦你复制到 IG 私信里发一下～"
    VN = ("Mai ơi, bên mình đã sắp xếp gửi bạn 3 món rồi nhé! Có 1 gậy selfie kiêm tripod K62 màu đen, 1 đèn trợ sáng V8 màu đen "
          "và 1 giá đỡ điện thoại từ tính P7 màu trắng. Mã vận đơn J&T Express của bạn là 801990058823 nha!")
    VN_LIST = ("Mai ơi, bên mình đã sắp xếp gửi bạn 3 món rồi nhé!\n- 1 gậy selfie kiêm tripod K62 màu đen\n- 1 đèn trợ sáng V8 màu đen\n"
               "- 1 giá đỡ điện thoại từ tính P7 màu trắng\nMã vận đơn J&T Express là 801990058823 nha!")

    def test_越南语稿不算她要读的(self):
        for d in (self.VN, self.VN_LIST):
            self.assertEqual(style.outside_draft(f"{self.VN_ASK}\n\n{d}"), self.VN_ASK)
            self.assertEqual(style.check(f"{self.VN_ASK}\n\n{d}"), [])

    def test_没说是稿子的外语照查(self):
        self.assertTrue(style.check(f"Mai 那票寄出去啦\n\n{self.VN_LIST}"))

    def test_型号清单不算稿子(self):
        t = "这几款你复制到表里就行\n\n" + "\n".join(f"- L28{i} x2 https://shop.example.com/products/item-{i}" for i in range(9))
        self.assertEqual(style.outside_draft(t), t)
        self.assertTrue(any("列成了清单" in p for p in style.check(t)))

    def test_稿子前面的中文照查(self):
        self.assertTrue(any("您" in p for p in style.check(f"越南语写好啦，您复制过去发\n\n{self.VN}")))
        self.assertTrue(any("感叹号" in p for p in style.check(f"越南语写好啦！！复制过去发\n\n{self.VN}")))

    def test_外语同事收到的整条外语照查(self):
        self.assertTrue(style.check(self.VN_LIST))
