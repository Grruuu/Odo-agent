"""日常消息（send_note）的卡片结构：不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import json
import unittest
from unittest import mock

from odo import identity, send


class NoteTest(unittest.TestCase):
    def test_build_note_keeps_colors_and_has_no_header(self):
        md = "老周，选 **<font color='blue'>二号仓</font>** 就行。\n\n渠道<font color='red'>还没设置仓库</font>。\n<u>绑好说一声</u>～"
        c = send.build_note(md, "替 小禾 问")
        self.assertNotIn("header", c)
        self.assertEqual(c["body"]["elements"][0]["content"],
                         "老周，选 **<font color='blue'>二号仓</font>** 就行。\n\n渠道<font color='red'>还没设置仓库</font>。\n**绑好说一声**～")
        self.assertEqual(c["body"]["elements"][1]["content"], "<font color='grey'>替 小禾 问</font>")
        self.assertEqual(c["config"]["summary"]["content"], "老周，选 二号仓 就行。")

    def test_summary_truncated(self):
        self.assertEqual(len(send.note_summary("字" * 80)), 60)

    def test_question_detected_through_tags(self):
        c = json.dumps(send.build_note("选 **<font color='blue'>美西仓</font>** 对吗？</font>"))
        self.assertTrue(send.is_question("interactive", c))
        self.assertFalse(send.is_question("interactive", json.dumps(send.build_note("发好了～", "替 小禾 问"))))
        oms = "这次是有意改按 1000KG+ 算，还是改错了？回我「1000KG+」或「改回」就行～"
        self.assertTrue(send.is_question("interactive", json.dumps(send.build_note(oms))))
        self.assertFalse(send.is_question("interactive", json.dumps(send.build_note("为什么慢？因为海关在查验，周五前能放行～"))))

    @mock.patch.object(send, "MOODS", {"problem": ("🌧️", "遇到问题"), "done": ("🌤️", "办完")})
    def test_send_note_no_auto_mood(self):
        """不按词自动加尾标；配了尾标、显式给了才加"""
        with mock.patch.object(send, "send_message", return_value={}) as m:
            send.send_note("oc_nomood", "取号失败了，原因是 *地址不全*。", "t")
        self.assertTrue(m.call_args.args[2]["zh_cn"]["content"][0][0]["text"].endswith("地址不全*"))
        with mock.patch.object(send, "send_message", return_value={}) as m:
            send.send_note("oc_nomood", "取号失败了", "t", mood="problem")
        self.assertTrue(m.call_args.args[2]["zh_cn"]["content"][0][0]["text"].endswith("🌧️"))
        self.assertEqual(m.call_args.args[1], "post")


class LessAiFeelTest(unittest.TestCase):
    """云朵限量、灰字只第一次带、连发留打字时间"""

    def _log(self, to, text, ago=0, footnote=None):
        content = json.dumps(send.build_note(text, footnote), ensure_ascii=False)
        send.store.log_send(message_id=f"om_{to}_{ago}_{len(text)}", chat_id=to, receive_id=to, receive_id_type="chat_id",
                            msg_type="interactive", content=content, flow="t", asks=0, sent_at=send.store.now() - ago)

    def test_no_moods_configured_means_no_mark(self):
        with mock.patch.object(send, "MOODS", {}):
            self.assertIsNone(send.ration_mood("oc_m0", "done"))
            self.assertEqual(send.with_mood("好了", "done"), "好了")

    @mock.patch.object(send, "MOODS", {"done": ("🌤️", "办完")})
    @mock.patch.object(send, "MOOD_GAP", 3 * 3600)
    def test_mood_rationed(self):
        self.assertEqual(send.ration_mood("oc_m1", "done"), "done")
        self._log("oc_m1", "发好啦🌤️", ago=600)
        self.assertIsNone(send.ration_mood("oc_m1", "done"))
        self._log("oc_m2", "发好啦🌤️", ago=send.MOOD_GAP + 60)
        self.assertEqual(send.ration_mood("oc_m2", "done"), "done")

    def test_identity_only_first_contact(self):
        self.assertTrue(send.first_contact("oc_f1"))
        with mock.patch.object(send, "send_message", return_value={}) as m:
            send.send_card("oc_f1", "标题", "正文", "Odo 是服务社媒运营的 AI 助手", "t")
        self.assertIn(identity.FOOT, json.dumps(m.call_args.args[2], ensure_ascii=False))
        self._log("oc_f1", "你好")
        self.assertFalse(send.first_contact("oc_f1"))
        with mock.patch.object(send, "send_message", return_value={}) as m:
            send.send_card("oc_f1", "标题", "正文", "Odo 是服务社媒运营的 AI 助手", "t")
        self.assertNotIn(identity.FOOT, json.dumps(m.call_args.args[2], ensure_ascii=False))
        self.assertEqual(m.call_args.kwargs["identity"], identity.FOOT)  # 发送记录照记

    def test_footnote_once_a_week(self):
        with mock.patch.object(send, "send_message", return_value={}) as m:
            send.send_note("oc_n1", "老周，这单麻烦看下", "t", footnote="替 小禾 问")
        self.assertEqual(len(m.call_args.args[2]["body"]["elements"]), 2)
        self._log("oc_n1", "老周，这单麻烦看下", footnote="替 小禾 问")
        with mock.patch.object(send, "send_message", return_value={}) as m:
            send.send_note("oc_n1", "还有一单", "t", footnote="替 小禾 问")
        self.assertEqual(m.call_args.args[1], "post")  # 不带 footnote 就是普通消息（11-25）

    def _fresh(self):
        for t in ("sends", "messages"):
            send.store.db().execute(f"DELETE FROM {t}")
        send.store.db().execute("DELETE FROM meta WHERE key=?", (send.TYPIST_KEY,))
        send.store.db().commit()
        p = mock.patch.object(send.store, "now", return_value=send.store.now())   # 定住时钟：机器卡一下就会差 1 秒
        p.start()
        self.addCleanup(p.stop)

    def _their(self, chat, ago):
        send.store.db().execute("INSERT INTO messages(message_id, chat_id, msg_type, create_time, sender_type, sender_id, content) "
                                "VALUES(?,?,?,?,?,?,?)", (f"om_in_{chat}_{ago}", chat, "text", (send.store.now() - ago) * 1000,
                                                          "user", "ou_x", '{"text":"在吗"}'))
        send.store.db().commit()

    @mock.patch.dict(_os.environ, {"ODO_TYPING_CPS": "8"})
    def test_typing_wait(self):
        body = send.build_note("字" * 160)  # 160 字 ÷ 8 = 20 秒
        self._fresh()
        self.assertEqual(send.typing_wait("oc_t1", "interactive", body), 0)  # 对方没说话、Odo 也没在打别的
        self._log("oc_t1", "第一条", ago=5)
        self.assertEqual(send.typing_wait("oc_t1", "interactive", body), 15)   # 同一个会话连发
        self._fresh()
        self._log("oc_t2", "第一条", ago=30)
        self.assertEqual(send.typing_wait("oc_t2", "interactive", body), 0)
        self._fresh()
        self._log("oc_t3", "第一条", ago=0)
        self.assertEqual(send.typing_wait("oc_t3", "interactive", send.build_note("字" * 2000)), send.TYPING_MAX)

    @mock.patch.dict(_os.environ, {"ODO_TYPING_CPS": "8"})
    def test_typing_starts_from_their_message(self):
        # 主人 11-25：对方问完 10 秒就来 1000 字
        self._fresh()
        self._their("oc_q", ago=4)
        self.assertEqual(send.typing_wait("oc_q", "interactive", send.build_note("字" * 160)), 16)

    @mock.patch.dict(_os.environ, {"ODO_TYPING_CPS": "8"})
    def test_one_pair_of_hands_across_chats(self):
        # 主人 11-25：30 秒内给两个人各来一大段
        self._fresh()
        body = send.build_note("字" * 160)
        self._log("oc_a", "刚回完 A", ago=2)
        self.assertEqual(send.typing_wait("oc_b", "interactive", body), 18)     # 给 B 的要等给 A 的打完再打
        w1 = send.typing_wait("oc_c", "interactive", body, reserve=True)
        w2 = send.typing_wait("oc_d", "interactive", body, reserve=True)        # 排在给 C 的后面
        self.assertEqual((w1, w2), (18, 38))

    @mock.patch.dict(_os.environ, {"ODO_TYPING_CPS": "8", "FEISHU_OWNER_CHAT_ID": "oc_boss"})
    def test_owner_not_paced_and_not_blocking(self):
        self._fresh()
        self._log("oc_boss", "给主人的", ago=0)
        self.assertEqual(send.typing_wait("oc_boss", "interactive", send.build_note("字" * 160)), 0)
        self.assertEqual(send.typing_wait("oc_e", "interactive", send.build_note("字" * 160)), 0)  # 给主人发的不占手

    def test_edit_note_patches_card_and_logs(self):
        fake = mock.Mock()
        fake.get_message.return_value = {}
        with mock.patch.object(send, "client", return_value=fake), \
             mock.patch.object(send.store, "db") as db, mock.patch.object(send.store, "log_send") as log, \
             mock.patch.object(send.store, "record_own_edit") as rec:
            db.return_value.execute.return_value.fetchone.return_value = {"chat_id": "oc_1", "receive_id": "oc_1", "receive_id_type": "chat_id"}
            r = send.edit_note("om_1", "系统已更新", "oms.freight", mood="")
        mid, content = fake.update_card.call_args.args
        self.assertEqual(mid, "om_1")
        self.assertEqual(json.loads(content)["body"]["elements"][0]["content"], "系统已更新")
        self.assertEqual(log.call_args.kwargs["flow"], "oms.freight.edit")
        self.assertEqual(rec.call_args.args[0]["chat_id"], "oc_1")
        self.assertEqual(r, {"message_id": "om_1", "chat_id": "oc_1"})

    def test_edit_note_card_fallback_keeps_new_text(self):
        """飞书拉回的是「请升级至最新版本客户端」降级版时，库里存刚发上去的新卡，不留旧文字（主人 12-16）"""
        fake = mock.Mock()
        fallback = json.dumps({"title": None, "elements": [[{"tag": "text", "text": "请升级至最新版本客户端，以查看内容"}]]},
                              ensure_ascii=False)
        fake.get_message.return_value = {"message_id": "om_1", "chat_id": "oc_1", "msg_type": "interactive",
                                         "updated": True, "body": {"content": fallback}}
        with mock.patch.object(send, "client", return_value=fake), \
             mock.patch.object(send.store, "db") as db, mock.patch.object(send.store, "log_send"), \
             mock.patch.object(send.store, "record_own_edit") as rec:
            db.return_value.execute.return_value.fetchone.return_value = {"chat_id": "oc_1", "receive_id": "oc_1", "receive_id_type": "chat_id"}
            send.edit_note("om_1", "阿宁那票还没动静", "crm.reply", mood="")
        saved = rec.call_args.args[0]
        self.assertEqual(saved["body"]["content"], fake.update_card.call_args.args[1])
        self.assertIn("阿宁那票还没动静", saved["body"]["content"])
        self.assertTrue(saved["updated"])


    def test_recall_logs_and_marks(self):
        fake = mock.Mock()
        with mock.patch.object(send, "client", return_value=fake), \
             mock.patch.object(send.store, "db") as db, mock.patch.object(send.store, "log_send") as log, \
             mock.patch.object(send.store, "mark_recalled") as mark:
            db.return_value.execute.return_value.fetchone.return_value = {"chat_id": "oc_1", "receive_id": "oc_1", "receive_id_type": "chat_id"}
            send.recall("om_2", "oms.freight", "DONE 表情已经说明办完")
        fake.recall_message.assert_called_once_with("om_2")
        self.assertEqual(log.call_args.kwargs["flow"], "oms.freight.recall")
        mark.assert_called_once_with("om_2")



class CardHeaderTest(unittest.TestCase):
    """主人 11-25：人发消息不带标题栏；只有要对方点按钮的卡片留标题"""
    def test_no_buttons_title_becomes_first_line(self):
        c = send.build_card("星环资料：内部找到三份", ["第一份是立项书"], None)
        self.assertNotIn("header", c)
        self.assertEqual(c["body"]["elements"][0]["content"], "星环资料：内部找到三份")
        self.assertEqual(c["config"]["summary"]["content"], "星环资料：内部找到三份")

    def test_buttons_keep_header(self):
        btn = {"tag": "button", "text": {"tag": "plain_text", "content": "授权"},
               "behaviors": [{"type": "open_url", "default_url": "https://x"}]}
        c = send.build_card("需要你授权我改一下多维表格", ["改哪里", btn], None)
        self.assertEqual(c["header"]["title"]["content"], "需要你授权我改一下多维表格")
        self.assertNotIn("需要你授权我改一下多维表格", json.dumps(c["body"], ensure_ascii=False))



class TildeTest(unittest.TestCase):
    """「～」条条带成了口头禅"""
    def setUp(self):
        send.store.db().execute("DELETE FROM sends")
        send.store.db().commit()

    def _log(self, to, text, ago):
        content = json.dumps(send.build_note(text), ensure_ascii=False)
        send.store.log_send(message_id=f"om_{to}_{ago}", chat_id=to, receive_id=to, receive_id_type="chat_id",
                            msg_type="interactive", content=content, flow="t", asks=0, sent_at=send.store.now() - ago)

    def test_third_in_a_row_drops_tilde(self):
        self.assertEqual(send.ration_tilde("oc_x", "收到～我去问"), "收到～我去问")
        self._log("oc_x", "好～", 600)
        self.assertEqual(send.ration_tilde("oc_x", "收到～我去问"), "收到～我去问")   # 才一条
        self._log("oc_x", "发好啦～", 60)
        self.assertEqual(send.ration_tilde("oc_x", "收到～我去问"), "收到，我去问")
        self._log("oc_x", "运单号出来了", 30)
        self.assertEqual(send.ration_tilde("oc_x", "收到～我去问"), "收到～我去问")   # 上一条没带

    def test_第三条还带啦就换成了(self):
        # 句尾换着用
        self._log("oc_l", "三张单都提审啦～", 600)
        self.assertEqual(send.ration_la("oc_l", "地址也改好啦，今晚就走哈"), "地址也改好啦，今晚就走哈")   # 才一条
        self._log("oc_l", "找到啦", 60)
        self.assertEqual(send.ration_la("oc_l", "地址也改好啦，今晚就走哈"), "地址也改好了，今晚就走哈")
        self.assertEqual(send.ration_la("oc_l", "地址也改好啦"), "地址也改好啦", "整条只靠它撑语气的不动")
        self.assertEqual(send.ration_la("oc_l", "谢啦～是小棠啦"), "谢啦～是小棠啦", "换了意思会变的不动")
        self._log("oc_l", "还在路上呢", 30)
        self.assertEqual(send.ration_la("oc_l", "地址也改好啦，今晚就走哈"), "地址也改好啦，今晚就走哈")   # 上一条没带

    def test_drop_tilde(self):
        self.assertEqual(send.drop_tilde("发出去啦～\n谢谢 老周～，已改配"), "发出去啦\n谢谢 老周，已改配")



class PlainNoteTest(unittest.TestCase):
    """日常消息默认富文本，上色 / footnote / @ 才用卡片"""

    def test_which(self):
        self.assertFalse(send.note_as_card("改好了，核对：读回一致 **1** 行"))
        self.assertTrue(send.note_as_card("卡在 <font color='red'>缺地址</font>"))
        self.assertTrue(send.note_as_card("发好了", "替 小禾 问"))

    def test_blocks_go_card_heads_colored_done_folded(self):
        # 主人 12-02：一两行照旧普通消息；分块的发卡片，小标题上色，「已理好」两条以上收进下拉框、条间不空行
        blocks = ("**要你处理**\n1. **#8125** 充电支架：客户说寄错颜色，回他\n2. 维修单 #8031、#8040：售后回过的点 **已完成**\n\n"
                  "**已理好**\n- Kim 那单已全额退款\n- #7990 并进 #8002\n- 周末来信阿里都回过")
        self.assertTrue(send.note_as_card(blocks))
        els = send.build_note(blocks)["body"]["elements"]
        self.assertIn("<font color='blue'>要你处理</font>", els[0]["content"])
        panel = els[1]
        self.assertEqual(panel["tag"], "collapsible_panel")
        self.assertFalse(panel["expanded"])
        self.assertIn("已理好 3 件", panel["header"]["title"]["content"])
        self.assertEqual(panel["elements"][0]["content"].count("\n- "), 2, "三条挨着，不空行")
        loose = blocks.replace("**要你处理**\n", "**要你处理**\n\n").replace("**已理好**\n", "**已理好**\n\n")
        self.assertEqual(send.build_note(loose)["body"]["elements"][1]["tag"], "collapsible_panel", "小标题后空一行也折叠")
        got = __import__("odo.userauth", fromlist=["_text"])._text("interactive", json.dumps(send.build_note(blocks)))
        self.assertIn("周末来信阿里都回过", got, "折叠里的也记进消息记录")
        one_done = "**要你处理**\n1. 回 #8125\n2. 点 #8031 已完成\n\n**已理好**\n- Kim 那单已退款"
        els = send.build_note(one_done)["body"]["elements"]
        self.assertEqual([e["tag"] for e in els], ["markdown"], "只办完一件不折叠")
        self.assertFalse(send.note_as_card("**美2** 先清\n- 第一\n- 第二"), "没有小标题行不算分块")

    def test_fold_head_with_own_number_not_counted_again(self):
        """小标题写「其余六项」、分两行列，折叠栏显示成「其余六项 2 件」。自己写了数的照原样，没写的照旧数"""
        def head(h):
            els = send.build_note(f"**主要失分**\n- 第 4 题 0 分\n- 第 9 题 74.3 分\n\n**{h}**\n- 三项各 100 分\n- 另三项各 100 分")["body"]["elements"]
            return next(e for e in els if e["tag"] == "collapsible_panel")["header"]["title"]["content"]
        self.assertEqual(head("其余六项"), "<font color='grey'>其余六项</font>")
        self.assertEqual(head("其余 6 项"), "<font color='grey'>其余 6 项</font>")
        self.assertEqual(head("其余"), "<font color='grey'>其余 2 件</font>")
        self.assertEqual(head("已理好"), "<font color='grey'>已理好 2 件</font>")

    def test_long_link_blocks_are_folded(self):
        """18 个云盘链接分两块，超过 FOLD_LINKS 条的块收起来，开头和末句照常露着"""
        links = lambda n: "\n".join(f"- [K{i} 教程](http://files.example.com/x?p=a%2Fb{i})　{i} 分 05 秒" for i in range(n))  # noqa: E731
        n = send.FOLD_LINKS + 1
        text = f"换成点一下就能打开的\n\n**超过 1 分钟**\n{links(n)}\n\n**不到 1 分钟**\n\n{links(n + 6)}\n\n以后都按这个来"
        self.assertTrue(send.note_as_card(text))
        card = send.build_note(text)
        els = card["body"]["elements"]
        self.assertEqual([e["tag"] for e in els], ["markdown", "collapsible_panel", "collapsible_panel", "markdown"])
        self.assertEqual((els[0]["content"], els[3]["content"]), ("换成点一下就能打开的", "以后都按这个来"))
        self.assertEqual(card["config"]["summary"]["content"], "换成点一下就能打开的")
        for e, title, count in ((els[1], "超过 1 分钟", n), (els[2], "不到 1 分钟", n + 6)):
            self.assertFalse(e["expanded"])
            self.assertIn(f"**{title}**", e["header"]["title"]["content"])
            self.assertIn(f"{count} 条", e["header"]["title"]["content"])
            self.assertEqual(e["elements"][0]["content"].count("](http://files.example.com/"), count)
        got = __import__("odo.userauth", fromlist=["_text"])._text("interactive", json.dumps(card))
        self.assertIn("K11 教程", got, "折叠里的也记进消息记录")

    def test_link_blocks_not_folded(self):
        links = "\n".join(f"- [K{i}](https://x.com/{i})" for i in range(send.FOLD_LINKS + 1))
        tags = lambda t: [e["tag"] for e in send.build_note(t)["body"]["elements"]]  # noqa: E731
        self.assertEqual(tags("**教程**\n" + links.rsplit("\n", 1)[0]), ["markdown"], "5 条以内照旧直接看到")
        self.assertEqual(tags("**要你处理**\n" + links), ["markdown"], "要他处理的不藏")
        self.assertEqual(tags("**卡住的**\n" + links), ["markdown"], "卡住的不藏")
        self.assertEqual(tags("**教程**\n" + links + "\n这几条先看第一条"), ["markdown"], "条目后面紧跟着话，不拆散")
        self.assertEqual(tags("**进度**\n" + "\n".join(f"- 第 {i} 件办好了" for i in range(8))), ["markdown"], "不是链接的不折")

    def test_post_shape_and_text(self):
        post = send.build_post("**美2** 先清\n- 第一\n- 第二")
        self.assertEqual(post["zh_cn"]["content"][0][0]["tag"], "md")
        self.assertIn("**美2**", __import__("odo.userauth", fromlist=["_text"])._text("post", json.dumps(post)))
        self.assertTrue(send.is_question("post", json.dumps(send.build_post("要改回吗？"))))

    def test_post_paragraphs_are_separate_rows(self):
        post = send.build_post("第一段结论\n\n第二段例子\n- 甲\n- 乙\n\n\n第三段")
        rows = post["zh_cn"]["content"]
        self.assertEqual([r[0]["tag"] for r in rows], ["md", "text", "md", "text", "md"])
        self.assertEqual(rows[2][0]["text"], "第二段例子\n- 甲\n- 乙")
        text = __import__("odo.userauth", fromlist=["_text"])._text("post", json.dumps(post))
        self.assertIn("第一段结论", text)
        self.assertIn("第三段", text)

    def test_post_text_keeps_blank_lines(self):
        """同事贴来的邮件稿，段间空行转成文字后还在（不然整封信被连成一块）"""
        from odo.userauth import _text
        t = lambda s: [{"tag": "text", "text": s, "style": []}]
        post = {"title": "", "content": [[], t("Sorry for the wait."), [], t("Track it here: "), t("- Courier: DHL"), t("- Number: TEST001"),
                                         [], t(" "), [], t("Many thanks!"), []]}
        want = "Sorry for the wait.\n\nTrack it here: \n- Courier: DHL\n- Number: TEST001\n\nMany thanks!"
        self.assertEqual(_text("post", json.dumps(post)), want)
        self.assertEqual(_text("post", json.dumps({"zh_cn": {**post, "title": "定稿"}})), "定稿\n" + want)
        self.assertEqual(_text("post", json.dumps({"title": "只有标题", "content": [[]]})), "只有标题")
        self.assertEqual(_text("post", json.dumps(send.build_post("第一段\n\n第二段"))), "第一段\n\n第二段")

    def test_send_note_picks_type(self):
        with mock.patch.object(send, "send_message", return_value={}) as sm:
            send.send_note("oc_plain", "改好了", "t", mood="")
            send.send_note("oc_plain", "卡在 <font color='red'>缺地址</font>", "t", mood="")
        self.assertEqual([c.args[1] for c in sm.call_args_list], ["post", "interactive"])

    def test_edit_post_uses_edit_message(self):
        fake = mock.Mock()
        fake.get_message.return_value = {}
        with mock.patch.object(send, "client", return_value=fake), \
             mock.patch.object(send.store, "db") as db, mock.patch.object(send.store, "log_send") as log, \
             mock.patch.object(send.store, "record_own_edit"):
            db.return_value.execute.return_value.fetchone.return_value = {"chat_id": "oc_1", "receive_id": "oc_1",
                                                                         "receive_id_type": "chat_id", "msg_type": "post"}
            send.edit_note("om_p", "办好了 <font color='green'>已发货</font>", "t", mood="")
        mid, kind, content = fake.edit_message.call_args.args
        self.assertEqual((mid, kind), ("om_p", "post"))
        self.assertEqual(json.loads(content)["zh_cn"]["content"][0][0]["text"], "办好了 已发货")
        fake.update_card.assert_not_called()
        self.assertEqual(log.call_args.kwargs["msg_type"], "post")

    def test_strip_colors_for_post_edit(self):
        self.assertEqual(send.strip_card_marks("卡在 <font color='red'>缺地址</font>"), "卡在 缺地址")

if __name__ == "__main__":
    unittest.main()


class FinalPeriodTest(unittest.TestCase):
    """主人 11-24：消息最后一句不带句号，真人说话也不会"""
    def test_drop_final_period(self):
        from odo.send import drop_final_period
        self.assertEqual(drop_final_period("已经提交成功啦，等仓库发出。\n"), "已经提交成功啦，等仓库发出")
        self.assertEqual(drop_final_period("第一句。第二句"), "第一句。第二句")
        self.assertEqual(drop_final_period("好～"), "好～")
        self.assertEqual(drop_final_period("嗯。。"), "嗯。。")
        self.assertEqual(drop_final_period("还没发出去。还在等仓库发出。\n\n运单号是 ZS1，北美表也填好啦。"),
                         "还没发出去。还在等仓库发出\n\n运单号是 ZS1，北美表也填好啦", "换行前那句也不带句号")
