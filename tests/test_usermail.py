"""接通本人飞书邮箱（usermail.py）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import mailsign, store, todos, usermail, userauth  # noqa: E402
from odo.config import MAIL_SCOPES, MAIL_SEND_SCOPES  # noqa: E402
import base64
import tempfile

WHO = "ou_xiaohe"


def _enter(case, patcher):
    """打上补丁、用例结束自动撤（本机 Python 3.9 没有 enterContext）"""
    m = patcher.start()
    case.addCleanup(patcher.stop)
    return m


def fake_get(who="ou_xiaohe", email="xiaohe@example.com"):
    def _get(token, path):
        if path == "/authen/v1/user_info":
            return {"open_id": who, "name": "小禾"}
        if path == "/mail/v1/user_mailboxes/me/profile":
            return {"primary_email_address": email} if email else {}
        raise AssertionError(path)
    return _get


def batch_by_get(token, box, ids):
    """批量取摘要的假接口：照各用例自己的 _get 一封封拼，倒着回（飞书不按给的顺序回）"""
    return [usermail._get(token, f"/mail/v1/user_mailboxes/{box}/messages/{mid}", {"format": "metadata"})["message"] for mid in reversed(ids)]


class ConnectTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta")
        store.db().commit()

    def test_没授权发一次卡片_12小时内不重发_只申请只读邮件(self):
        with mock.patch.object(userauth, "relay_enabled", return_value=True), \
             mock.patch.object(userauth, "relay_token", return_value=None) as relay, \
             mock.patch.object(userauth, "send_auth_card", return_value="om_card") as card:
            r1 = usermail.connect(WHO, "她要接通邮箱", "odo.dev6", "Odo 是…", name="小禾")
            r2 = usermail.connect(WHO, "她要接通邮箱", "odo.dev6", "Odo 是…")
        self.assertEqual((r1["status"], r2["status"]), ("waiting_auth", "waiting_auth"))
        self.assertIn("已经发过", r2["message"])
        self.assertEqual(card.call_count, 1)
        self.assertEqual(card.call_args.kwargs["extra"], ["mail"])
        self.assertEqual(card.call_args.kwargs["scope"], MAIL_SCOPES)
        self.assertNotIn("send", MAIL_SCOPES)
        self.assertIn("mail:user_mailbox.message.body:read", MAIL_SCOPES)
        self.assertEqual(relay.call_args.kwargs["extra"], ["mail"])
        self.assertEqual(store.get_meta(f"mail_wait:{WHO}")["name"], "小禾")

    def test_已授权就核对本人并记下邮箱(self):
        with mock.patch.object(userauth, "relay_enabled", return_value=True), \
             mock.patch.object(userauth, "relay_token", return_value="tok"), \
             mock.patch.object(userauth, "scopes_ok", return_value=True), \
             mock.patch.object(usermail, "_get", side_effect=fake_get()):
            r = usermail.connect(WHO, "x", "odo.dev6", "Odo 是…")
        self.assertEqual(r["status"], "connected")
        self.assertEqual(store.get_meta(f"mail_connected:{WHO}")["email"], "xiaohe@example.com")

    def test_令牌不是本人的不算接通(self):
        with mock.patch.object(userauth, "relay_enabled", return_value=True), \
             mock.patch.object(userauth, "relay_token", return_value="tok"), \
             mock.patch.object(userauth, "scopes_ok", return_value=True), \
             mock.patch.object(usermail, "_get", side_effect=fake_get(who="ou_other")):
            with self.assertRaises(usermail.MailConnectError):
                usermail.connect(WHO, "x", "odo.dev6", "Odo 是…")
        self.assertIsNone(store.get_meta(f"mail_connected:{WHO}"))

    def test_授权后接着核对并转交Codex_没开通邮箱的留着等(self):
        store.set_meta(f"mail_wait:{WHO}", {"card_at": 1, "since": 10**10, "reason": "她要接通", "name": "小禾"})
        store.set_meta("mail_wait:ou_nomail", {"card_at": 1, "since": 10**10, "name": "某人"})
        get = {WHO: fake_get(), "ou_nomail": fake_get(who="ou_nomail", email=None)}
        cur = {}

        def token(oid):
            cur["oid"] = oid
            return "tok"
        with mock.patch.object(usermail, "_token", side_effect=token), \
             mock.patch.object(userauth, "scopes_ok", return_value=True), \
             mock.patch.object(usermail, "_get", side_effect=lambda t, p: get[cur["oid"]](t, p)), \
             mock.patch.object(todos, "handoff", return_value=(1, False, 0)) as handoff:
            done = usermail.resume_waiting(now=10**10)
        self.assertEqual(done, [WHO])
        self.assertEqual(handoff.call_args.args[0], "小禾")
        self.assertIn("xiaohe@example.com", handoff.call_args.args[2])
        self.assertEqual(handoff.call_args.kwargs["to"], WHO)
        self.assertIsNone(store.get_meta(f"mail_wait:{WHO}"))
        self.assertIn("last_error", store.get_meta("mail_wait:ou_nomail"))

    def test_等太久就不等了(self):
        store.set_meta(f"mail_wait:{WHO}", {"card_at": 1, "since": 1})
        with mock.patch.object(usermail, "_token") as token:
            self.assertEqual(usermail.resume_waiting(now=1 + usermail.WAIT_MAX + 1), [])
        token.assert_not_called()
        self.assertIsNone(store.get_meta(f"mail_wait:{WHO}"))


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


class ReadSendTest(unittest.TestCase):
    def setUp(self):
        store.db().execute("DELETE FROM meta")
        try:
            store.db().execute("DELETE FROM mail_access")
        except Exception:
            pass
        store.db().commit()
        self.p = [mock.patch.object(userauth, "relay_enabled", return_value=True),
                  mock.patch.object(userauth, "relay_token", return_value="tok"),
                  mock.patch.object(userauth, "scopes_ok", return_value=True),
                  mock.patch.object(usermail, "_batch", side_effect=batch_by_get)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_读要写原因(self):
        with self.assertRaises(usermail.MailConnectError):
            usermail.read(WHO, "", "m1")

    def test_没授权读就发卡片(self):
        with mock.patch.object(userauth, "scopes_ok", return_value=False), \
             mock.patch.object(userauth, "send_auth_card") as card:
            r = usermail.list_messages(WHO, "她要找报价邮件")
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(card.call_args.kwargs["extra"], ["mail"])

    def test_列表按关键词筛_读正文解码(self):
        msgs = {"m1": {"message_id": "m1", "subject": "报价单 Q4", "head_from": {"mail_address": "a@x.com", "name": "A"},
                       "body_preview": b64("请查收"), "internal_date": "1795679000000", "message_state": 1},
                "m2": {"message_id": "m2", "subject": "周报", "head_from": {"mail_address": "b@x.com"}, "body_preview": b64("本周")}}

        def get(token, path, params=None):
            if path.endswith("/messages"):
                return {"items": ["m1", "m2"], "has_more": False}
            mid = path.rsplit("/", 1)[-1]
            m = dict(msgs[mid])
            if params and params.get("format") == "full":
                m.update({"body_html": b64("<p>你好<br>报价见附件</p>"), "attachments": [{"id": "at1", "filename": "q.pdf"}]})
            return {"message": m}
        with mock.patch.object(usermail, "_get", side_effect=get):
            r = usermail.list_messages(WHO, "找报价", query="报价")
            m = usermail.read(WHO, "看报价", "m1")
        self.assertEqual([x["message_id"] for x in r["messages"]], ["m1"])
        self.assertIn("翻了最近 2 封", r["note"])
        self.assertEqual(m["body"], "你好\n报价见附件")
        self.assertEqual(m["attachments"][0]["filename"], "q.pdf")
        self.assertEqual(store.db().execute("SELECT COUNT(*) FROM mail_access WHERE open_id=?", (WHO,)).fetchone()[0], 2)

    LABELS = {"items": [{"id": "L1", "name": "招聘/简历", "messages_unread": 3}, {"id": "L2", "name": "招聘/面试"},
                        {"id": "L3", "name": "供应商/简历"}, {"id": "L4", "name": "报价"}]}

    def test_标签按全名或id认_只给末级要唯一_对不上报候选不拿关键词凑(self):
        items = [{"id": x["id"], "name": x["name"]} for x in self.LABELS["items"]]
        self.assertEqual(usermail.resolve_label(items, "招聘/简历")["id"], "L1")
        self.assertEqual(usermail.resolve_label(items, "L4")["name"], "报价")
        self.assertEqual(usermail.resolve_label(items, "面试")["name"], "招聘/面试")
        self.assertEqual(usermail.resolve_label(items, "flagged")["id"], "FLAGGED")
        with self.assertRaisesRegex(usermail.MailConnectError, "好几个.*招聘/简历.*供应商/简历"):
            usermail.resolve_label(items, "简历")
        with self.assertRaisesRegex(usermail.MailConnectError, "没有叫「简」.*带「简」的有"):
            usermail.resolve_label(items, "简")

    def test_labels列全名_记访问原因(self):
        with mock.patch.object(usermail, "_get", return_value=self.LABELS):
            r = usermail.labels(WHO, "她要看简历标签")
        self.assertEqual(r["labels"][0], {"id": "L1", "name": "招聘/简历", "unread": 3})
        row = store.db().execute("SELECT action, reason FROM mail_access WHERE open_id=?", (WHO,)).fetchone()
        self.assertEqual((row["action"], row["reason"]), ("labels", "她要看简历标签"))

    def test_按标签取全_翻页带label_id不带文件夹_不改邮件(self):
        calls = []
        pages = {None: (["m%d" % i for i in range(20)], "p2"), "p2": (["m20", "m21"], None)}

        def get(token, path, params=None):
            calls.append((path, dict(params or {})))
            if path.endswith("/labels"):
                return self.LABELS
            if path.endswith("/messages"):
                items, nxt = pages[(params or {}).get("page_token")]
                return {"items": items, "has_more": bool(nxt), "page_token": nxt}
            mid = path.rsplit("/", 1)[-1]
            return {"message": {"message_id": mid, "subject": "应聘 " + mid, "label_ids": ["L1"]}}
        with mock.patch.object(usermail, "_get", side_effect=get):
            r = usermail.list_messages(WHO, "读简历标签", label="招聘/简历", all_=True)
        self.assertEqual((r["status"], r["total"], len(r["messages"])), ("ok", 22, 22))
        self.assertEqual(r["label"], {"id": "L1", "name": "招聘/简历"})
        self.assertEqual(r["messages"][0]["labels"], ["L1"])
        lists = [p for path, p in calls if path.endswith("/messages")]
        self.assertTrue(all(p["label_id"] == "L1" and "folder_id" not in p for p in lists))
        self.assertEqual(len(lists), 2)
        self.assertTrue(all(p.get("format") in (None, "metadata") for path, p in calls if "/messages/" in path))

    def _box(self, n, calls):
        """n 封信，m0 最新，每封早 1 小时；m0 是 2026-12-14 09:00"""
        top = usermail._since_ms("2026-12-14 09:00")

        def get(token, path, params=None):
            calls.append((path, dict(params or {})))
            if path.endswith("/messages"):
                k = int((params or {}).get("page_token") or 0)
                return {"items": ["m%d" % i for i in range(k, min(n, k + 20))], "has_more": k + 20 < n, "page_token": str(k + 20)}
            i = int(path.rsplit("/m", 1)[-1])
            return {"message": {"message_id": f"m{i}", "subject": f"s{i}", "internal_date": str(top - i * 3600_000)}}
        return get

    def test_从某个时间起_取全且翻到就停_不拉整个邮箱(self):
        """问上次汇总之后的新信，用 --all 拉整个公邮 13 分钟没拉完"""
        calls = []
        with mock.patch.object(usermail, "_get", side_effect=self._box(500, calls)):
            r = usermail.list_messages(WHO, "上次之后的新信", since="2026-12-11 09:00", limit=10)
        self.assertEqual((r["status"], r["total"]), ("ok", 73))          # 72 小时，含 09:00 整那封；不受 --limit 限制
        self.assertEqual(r["messages"][-1]["at"], "2026-12-11 09:00")
        self.assertLessEqual(sum("/messages/" in p for p, _ in calls), 100)

    def test_从某个时间起_配关键词_时间写错直说(self):
        with mock.patch.object(usermail, "_get", side_effect=self._box(30, [])):
            r = usermail.list_messages(WHO, "她要找新信", since="2026-12-14", query="s3")
        self.assertEqual([m["message_id"] for m in r["messages"]], ["m3"])
        with self.assertRaisesRegex(usermail.MailConnectError, "YYYY-MM-DD"):
            usermail.list_messages(WHO, "她要找新信", since="上周五")

    def test_从某个时间起_翻到上限没到头报partial(self):
        with mock.patch.object(usermail, "_get", side_effect=self._box(500, [])), mock.patch.object(usermail, "LABEL_CAP", 40):
            r = usermail.list_messages(WHO, "她要找新信", since="2026-12-01")
        self.assertEqual((r["status"], r["total"]), ("partial", 40))
        self.assertIn("更早的没取", r["note"])

    def test_按标签超过上限要说清楚(self):
        def get(token, path, params=None):
            if path.endswith("/labels"):
                return self.LABELS
            if path.endswith("/messages"):
                n = int((params or {}).get("page_token") or 0)
                return {"items": ["m%d" % (n + i) for i in range(params["page_size"])], "has_more": True, "page_token": str(n + 20)}
            return {"message": {"message_id": path.rsplit("/", 1)[-1]}}
        with mock.patch.object(usermail, "_get", side_effect=get), mock.patch.object(usermail, "LABEL_CAP", 30):
            r = usermail.list_messages(WHO, "读报价标签", label="报价", all_=True)
        self.assertEqual((r["total"], len(r["messages"])), (30, 30))
        self.assertIn("超过 30 封", r["note"])

    def test_没给标签还是默认收件箱(self):
        seen = []

        def get(token, path, params=None):
            if path.endswith("/messages"):
                seen.append(params)
                return {"items": [], "has_more": False}
            raise AssertionError(path)
        with mock.patch.object(usermail, "_get", side_effect=get):
            usermail.list_messages(WHO, "看收件箱")
        self.assertEqual(seen[0]["folder_id"], "INBOX")
        self.assertNotIn("label_id", seen[0])

    def test_发信先发确认卡片_本人点确认才发(self):
        body = "Hi,\nplease see attached."
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as f:
            f.write(b"hello")
        with mock.patch("odo.choices.send_choice_card", return_value={"message_id": "om_card"}) as card, \
             mock.patch.object(usermail, "_call", return_value={}) as call:
            r = usermail.send(WHO, "她让回复报价", ["Otto <otto@x.com>"], "Re: 报价", body, attach=[f.name], attach_names=["报价.txt"])
            self.assertEqual({c.args[0] for c in call.call_args_list}, {"GET"})     # 只读签名设置，不发
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertEqual(card.call_args.kwargs["allowed"], [WHO])
        rec = store.get_meta("mail_send:om_card")
        self.assertEqual(rec["payload"]["to"], [{"mail_address": "otto@x.com", "name": "Otto"}])
        self.assertEqual(rec["payload"]["attachments"][0]["filename"], "报价.txt")
        # 别人点不算
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": "ou_other", "label": usermail.CONFIRM}), \
             mock.patch.object(usermail, "_call") as call:
            usermail.on_choice("om_card")
            call.assert_not_called()
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": WHO, "label": usermail.CONFIRM}), \
             mock.patch.object(usermail, "_call", return_value={"message_id": "mm1"}) as call, \
             mock.patch("odo.send.send_note") as note:
            usermail.on_choice("om_card")
            usermail.on_choice("om_card")   # 重复回调不重发
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[2], "/mail/v1/user_mailboxes/me/messages/send")
        self.assertEqual(call.call_args.kwargs["body"]["dedupe_key"], "om_card")
        self.assertIn("已经用你的邮箱发给 otto@x.com", note.call_args.args[1])
        self.assertEqual(store.get_meta("mail_send:om_card")["status"], "sent")
        self.assertIsNone(store.get_meta("mail_send:om_card")["payload"])

    def test_点先不发就不发(self):
        store.set_meta("mail_send:om_c2", {"open_id": WHO, "status": "waiting_confirm", "payload": {"subject": "x", "to": []}})
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": WHO, "label": usermail.CANCEL}), \
             mock.patch.object(usermail, "_call") as call:
            usermail.on_choice("om_c2")
        call.assert_not_called()
        self.assertEqual(store.get_meta("mail_send:om_c2")["status"], "cancelled")

    def test_发信没授权要单独申请发信权限(self):
        with mock.patch.object(userauth, "scopes_ok", side_effect=lambda oid, sc: sc != MAIL_SEND_SCOPES), \
             mock.patch.object(userauth, "send_auth_card") as card:
            r = usermail.send(WHO, "她让回复报价", ["otto@x.com"], "Re", "hi")
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(card.call_args.kwargs["extra"], ["mail_send"])

    def test_收件人不是邮箱就拒(self):
        with self.assertRaises(usermail.MailConnectError):
            usermail.send(WHO, "她让回复报价", ["老周"], "Re", "hi")

    def test_dedupe_key防重复催且取消释放_历史可查(self):
        _enter(self, mock.patch.object(usermail, "_signature", return_value=("", [], "")))
        _enter(self, mock.patch.object(usermail, "_primary", return_value="xiaohe@example.com"))
        with mock.patch("odo.choices.send_choice_card", return_value={"message_id": "om_d1"}):
            r1 = usermail.send(WHO, "催稿", ["otto@x.com"], "Re: K1", "Hi Otto", dedupe_key="chase:otto:k1")
        self.assertEqual(r1["status"], "waiting_confirm")
        r_dup = usermail.send(WHO, "催稿", ["otto@x.com"], "Re: K1", "Hi Otto", dedupe_key="chase:otto:k1")
        self.assertEqual(r_dup["status"], "duplicate")
        self.assertIn("7 天内", r_dup["message"])
        # 取消后释放防重键
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": WHO, "label": usermail.CANCEL}):
            usermail.on_choice("om_d1")
        with mock.patch("odo.choices.send_choice_card", return_value={"message_id": "om_d2"}):
            r2 = usermail.send(WHO, "催稿", ["otto@x.com"], "Re: K1", "Hi Otto", dedupe_key="chase:otto:k1")
        self.assertEqual(r2["status"], "waiting_confirm")
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": WHO, "label": usermail.CONFIRM}), \
             mock.patch.object(usermail, "_call", return_value={"message_id": "mm2"}), \
             mock.patch("odo.send.send_note"):
            usermail.on_choice("om_d2")
        hist = usermail.sent_history(WHO, days=7)
        self.assertGreaterEqual(hist["count"], 1)
        self.assertTrue(any(x["action"] == "sent" and "Re: K1" in x["detail"] for x in hist["items"]))



class NewMailSignatureTest(unittest.TestCase):
    """新写一封也带本人的签名，能按名字指定"""
    HER = "xiaohe@example.com"
    PNG = b"\x89PNG0000"

    def setUp(self):
        for t in ("meta", "choice_cards"):
            try:
                store.db().execute(f"DELETE FROM {t}")
            except Exception:
                pass
        usermail._once_db().execute("DELETE FROM mail_once")
        store.db().commit()
        img = lambda c, n="i.png": {"cid": c, "download_url": "http://f/" + c, "image_name": n}
        self.sigs = {"usages": [{"email_address": self.HER, "send_mail_signature_id": "1", "reply_signature_id": "2"}],
                     "signatures": [{"id": "1", "name": "New", "signature_type": "USER", "content": 'New Card <a href="https://x.com/a">IG</a><img src="cid:n1">', "images": [img("n1")]},
                                    {"id": "2", "name": "Shop", "signature_type": "USER", "content": '<p>Best regards,</p>Shop Card<img src="cid:s1">', "images": [img("s1")]},
                                    {"id": "3", "name": "Corp", "signature_type": "TENANT", "content": "Corp Card"}]}
        for n in ("New", "Shop"):
            mailsign.accept(WHO, n)                             # 这两份她都看过测试信了
        self.posted = []

        def call(method, token, path, params=None, body=None):
            if path.endswith("/profile"):
                return {"primary_email_address": "Xiaohe@example.com"}
            if path.endswith("/signatures"):
                return self.sigs
            self.posted.append((method, path, body))
            return {"message_id": "mm"}
        _enter(self, mock.patch.object(usermail, "_call", side_effect=call))
        _enter(self, mock.patch.object(usermail, "_token", return_value="tok"))
        self.scopes = _enter(self, mock.patch.object(userauth, "scopes_ok", return_value=True))
        self.auth = _enter(self, mock.patch.object(userauth, "send_auth_card"))
        self.download = _enter(self, mock.patch.object(usermail, "_download", return_value=self.PNG))
        self.card = _enter(self, mock.patch("odo.choices.send_choice_card", return_value={"message_id": "om_s"}))
        _enter(self, mock.patch("odo.choices.card_result", return_value=True))

    def ask(self, body="Hi Otto\n\nBest regards,\nXiaohe", **k):
        return usermail.send(WHO, "她让发", ["otto@x.com"], "Hi", body, **k)

    def payload(self):
        return store.get_meta("mail_send:om_s")["payload"]

    def test_没点名带新信的默认签名_图片链接都在_落款留着_发的就是卡上那份(self):
        self.ask()
        p = self.payload()
        self.assertNotIn("body_plain_text", p)
        h = p["body_html"]
        self.assertEqual((h.count("New Card"), h.count("Best regards"), h.count("Shop Card")), (1, 1, 0))
        self.assertLess(h.index("Best regards"), h.index("New Card"))
        self.assertIn('href="https://x.com/a"', h)
        a, = p["attachments"]
        self.assertEqual((a["is_inline"], a["cid"], base64.urlsafe_b64decode(a["body"] + "==")), (True, "n1", self.PNG))
        shown = str(self.card.call_args.args[2])
        self.assertIn(usermail.signed_line("New"), shown)
        self.assertNotIn("i.png", shown)                         # 签名图不列成附件
        self.sigs["signatures"][0]["content"] = "Changed"       # 出卡以后她改了签名，发的还是她看过的那份
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": WHO, "label": usermail.CONFIRM}):
            usermail.on_choice("om_s")
        (method, path, body), = self.posted
        self.assertEqual((method, path, body), ("POST", "/mail/v1/user_mailboxes/me/messages/send", p))

    def test_点名带那一份_签名自带结束语的草稿落款去掉_卡上正文一致(self):
        self.ask(signature=" Shop ")
        h = self.payload()["body_html"]
        self.assertEqual((h.count("Shop Card"), h.count("Best regards"), h.count("New Card")), (1, 1, 0))
        self.assertNotIn("Xiaohe", h)
        self.assertNotIn("Best regards", str(self.card.call_args.args[2]))

    def test_点名对不上_重名_图取不到_都不出卡也不占防重(self):
        def refuse(pat, name="Shop"):
            with self.assertRaisesRegex(usermail.MailConnectError, pat):
                self.ask(signature=name, once=["k"], dedupe_key="d")
            self.card.assert_not_called()
            self.assertEqual(usermail.once_rows(WHO, ["k"]), {})
        refuse("「New」、「Shop」", "Sho")
        refuse("没有叫", "Corp")                                   # 企业模板不是她自己的签名
        self.download.side_effect = OSError("x")
        refuse("图片")
        self.download.side_effect = None
        self.sigs["signatures"][0]["name"] = "Shop"
        refuse("有几份")

    def test_默认签名的图飞书不收_去掉那张图照常发_点名的停下(self):
        self.sigs["signatures"][0]["images"][0]["image_name"] = "i.svg"
        self.download.return_value = b"<svg/>"
        self.ask()
        self.assertEqual(self.payload()["attachments"], [])
        self.assertNotIn("cid:", self.payload()["body_html"])
        with self.assertRaisesRegex(usermail.MailConnectError, "格式"):
            self.ask(signature="New")

    def test_第一次先问要不要签名_测试信只发给自己_点了可以才出确认卡(self):
        store.set_meta(f"mail_sign:{WHO}", {})
        with self.assertRaisesRegex(usermail.NeedSignature, "signature-test"):
            self.ask(once=["k"])
        self.card.assert_not_called()
        self.assertEqual(usermail.once_rows(WHO, ["k"]), {})
        self.assertEqual(usermail.signature_test(WHO, "她说要带")["status"], "waiting_confirm")
        (_, path, body), = self.posted
        self.assertTrue(path.endswith("/messages/send"))
        self.assertEqual(body["to"], [{"mail_address": self.HER}])
        self.assertIn("New Card", body["body_html"])
        with self.assertRaisesRegex(usermail.NeedSignature, "等他在卡上点"):
            self.ask()
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": WHO, "label": mailsign.YES}), mock.patch("odo.todos.handoff"):
            mailsign.on_choice("om_s")
        self.assertEqual(self.ask()["status"], "waiting_confirm")

    def test_他说不带签名_以后都不带_这次点了名的照点的带(self):
        usermail.signature_state(WHO, off=True)
        self.ask()
        self.assertIn("body_plain_text", self.payload())
        self.ask(signature="Shop")
        self.assertIn("Shop Card", self.payload()["body_html"])

    def test_没设默认签名_照旧发纯文本(self):
        self.sigs["usages"] = []
        self.ask()
        self.assertEqual(self.payload()["body_plain_text"], "Hi Otto\n\nBest regards,\nXiaohe")
        self.assertNotIn("签名", str(self.card.call_args.args[2]))

    def test_只授权了发信_不点名照常发并写明没带_点名先要授权(self):
        self.scopes.side_effect = lambda o, s: s != MAIL_SCOPES
        self.assertEqual(self.ask()["status"], "waiting_confirm")
        self.auth.assert_not_called()
        self.assertIn("没带", str(self.card.call_args.args[2]))
        self.assertIn("body_plain_text", self.payload())
        self.card.reset_mock()
        self.assertEqual(self.ask(signature="New")["status"], "waiting_auth")
        self.card.assert_not_called()


class OneAtATimeTest(unittest.TestCase):
    """同一个人的邮箱请求一次只发一个，别人的不受影响"""

    def _session(self, live, peak, hold=0.03):
        import threading, time
        lock = threading.Lock()
        def request(method, url, **kw):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(hold)
            with lock:
                live[0] -= 1
            return mock.Mock(status_code=200, json=lambda: {"code": 0, "data": {"ok": 1}})
        return mock.Mock(session=mock.Mock(request=request))

    def _run(self, tokens):
        import threading
        live, peak = [0], [0]
        with mock.patch.object(usermail, "client", return_value=self._session(live, peak)):
            ts = [threading.Thread(target=usermail._get, args=(t, "/mail/v1/user_mailboxes/me/messages")) for t in tokens]
            [t.start() for t in ts]
            [t.join() for t in ts]
        return peak[0]

    def test_same_person_is_serialized(self):
        self.assertEqual(self._run(["u-tok-a"] * 6), 1)

    def test_different_people_run_together(self):
        self.assertGreater(self._run(["u-tok-a", "u-tok-b", "u-tok-c", "u-tok-d"]), 1)

    def test_lock_failure_still_sends(self):
        with mock.patch.object(usermail.os, "makedirs", side_effect=OSError("只读盘")), \
             mock.patch.object(usermail, "client", return_value=self._session([0], [0], hold=0)):
            self.assertEqual(usermail._get("u-tok-a", "/x"), {"ok": 1})


if __name__ == "__main__":
    unittest.main()


class PublicMailboxTest(unittest.TestCase):
    """她是成员的公共邮箱才读，未读里按线程挑出她发过信或点名她的"""
    ME = "ou_melody"

    def setUp(self):
        store.db().execute("DELETE FROM meta")
        try:
            store.db().execute("DELETE FROM mail_access")
        except Exception:
            pass
        store.db().commit()
        store.upsert_user(self.ME, name="吴小婷", en_name="Mel", source="contact")
        self.p = [mock.patch.object(userauth, "relay_enabled", return_value=True),
                  mock.patch.object(userauth, "relay_token", return_value="tok"),
                  mock.patch.object(userauth, "scopes_ok", return_value=True),
                  mock.patch.object(usermail, "_app_get", side_effect=self.app_get),
                  mock.patch.object(usermail, "_batch", side_effect=batch_by_get)]
        for x in self.p:
            x.start()
        self.app_calls = []

    def tearDown(self):
        for x in self.p:
            x.stop()

    def app_get(self, path, **params):
        self.app_calls.append(path)
        if path.endswith("/aliases"):
            return {"items": [{"email_alias": "wxt@alias.cn"}]}
        if path == "/mail/v1/public_mailboxes":
            return {"items": [{"email": "mkt@co.com", "public_mailbox_id": "PB1"},
                              {"email": "mel@co.com", "public_mailbox_id": "PB2"},
                              {"email": "other@co.com", "public_mailbox_id": "PB3"}], "has_more": False}
        if path.endswith("/members"):
            box = path.split("/")[-2]
            who = {"PB1": [self.ME, "ou_x"], "PB2": [self.ME], "PB3": ["ou_x"]}[box]
            return {"items": [{"type": "USER", "user_id": u} for u in who], "has_more": False}
        raise AssertionError(path)

    def profile_get(self, token, path, params=None):
        if path == "/mail/v1/user_mailboxes/me/profile":
            return {"primary_email_address": "wxt@co.com"}
        raise AssertionError(path)

    def test_自己的别名算me_成员的公共邮箱放行_不是成员的拒(self):
        with mock.patch.object(usermail, "_get", side_effect=self.profile_get):
            self.assertEqual(usermail.mailbox_for(self.ME, "tok", None), "me")
            self.assertEqual(usermail.mailbox_for(self.ME, "tok", "WXT@alias.cn"), "me")
            self.assertEqual(usermail.mailbox_for(self.ME, "tok", "mkt@co.com"), "mkt@co.com")
            with self.assertRaises(usermail.MailConnectError) as e:
                usermail.mailbox_for(self.ME, "tok", "other@co.com")
            self.assertIn("不是公共邮箱", str(e.exception))
            with self.assertRaises(usermail.MailConnectError):
                usermail.mailbox_for(self.ME, "tok", "nobody@co.com")
            n = len(self.app_calls)
            usermail.mailbox_for(self.ME, "tok", "mkt@co.com")   # 一小时内不再查成员
            self.assertFalse([c for c in self.app_calls[n:] if c.endswith("/members")])

    def test_读公共邮箱用她的令牌走那个地址(self):
        seen = []

        def get(token, path, params=None):
            if path.endswith("/profile"):
                return self.profile_get(token, path)
            seen.append(path)
            return {"message": {"message_id": "m1", "subject": "hi", "body_plain_text": b64("正文")}}
        with mock.patch.object(usermail, "_get", side_effect=get):
            r = usermail.read(self.ME, "看公共邮箱", "m1", mailbox="mkt@co.com")
        self.assertEqual(seen, ["/mail/v1/user_mailboxes/mkt@co.com/messages/m1"])
        self.assertEqual(r["body"], "正文")

    def test_triage_只挑她发过信或点名她的_不改未读(self):
        now = int(usermail.time.time() * 1000)
        A = lambda x, n=None: {"mail_address": x, **({"name": n} if n else {})}
        box = {
            "u1": {"message_id": "u1", "thread_id": "t1", "subject": "Re: Q1 sample plan", "head_from": A("kol@a.com", "Kol"),
                   "to": [A("mkt@co.com")], "internal_date": str(now - 1000), "body_preview": b64("any update?")},
            "u2": {"message_id": "u2", "thread_id": "t2", "subject": "Invoice", "head_from": A("acc@b.com"),
                   "to": [A("mkt@co.com")], "cc": [A("mel@co.com")], "internal_date": str(now - 2000)},
            "u3": {"message_id": "u3", "thread_id": "t3", "subject": "Collab", "head_from": A("x@c.com"),
                   "to": [A("mkt@co.com")], "internal_date": str(now - 3000), "body_preview": b64("Hi Mel, following up")},
            "u4": {"message_id": "u4", "thread_id": "t4", "subject": "Newsletter", "head_from": A("news@d.com"),
                   "to": [A("mkt@co.com")], "internal_date": str(now - 4000), "body_preview": b64("weekly from Melbourne")},
            "u5": {"message_id": "u5", "thread_id": "t5", "subject": "Other topic", "head_from": A("kol@a.com"),
                   "to": [A("mkt@co.com")], "internal_date": str(now - 5000)},
        }
        sent = {"s1": {"message_id": "s1", "thread_id": "zz", "subject": "Q1 Sample Plan", "to": [A("kol@a.com")],
                       "internal_date": str(now - 86400000)}}
        calls = []

        def get(token, path, params=None):
            calls.append((path, dict(params or {})))
            if path.endswith("/profile"):
                return self.profile_get(token, path)
            if path.endswith("/messages"):
                if params.get("folder_id") == "SENT":
                    return {"items": ["s1"] if "/me/" in path else [], "has_more": False}
                self.assertEqual(params.get("only_unread"), "true")
                return {"items": list(box), "has_more": False}
            mid = path.rsplit("/", 1)[-1]
            self.assertEqual(params.get("format"), "metadata")
            return {"message": (box.get(mid) or sent[mid])}
        with mock.patch.object(usermail, "_get", side_effect=get):
            r = usermail.triage(self.ME, "阿澄要看公共邮箱里跟她有关的未读", "mkt@co.com", also=["mel@co.com"])
        got = {x["message_id"]: x["basis"] for x in r["threads"]}
        self.assertEqual(set(got), {"u1", "u2", "u3"})
        self.assertIn("同一个对方、同一个主题她发过信", got["u1"])
        self.assertTrue(any("mel@co.com" in b for b in got["u2"]))
        self.assertTrue(any("mel" in b for b in got["u3"]))
        self.assertEqual([x["message_id"] for x in r["weak"]], ["u5"])
        self.assertEqual((r["unread_messages"], r["unread_threads"]), (5, 5))
        self.assertTrue(all(p.startswith("/mail/v1/user_mailboxes/") and not p.endswith(("/read", "/modify")) for p, _ in calls))

    def test_triage_不是成员就拒(self):
        with mock.patch.object(usermail, "_get", side_effect=self.profile_get):
            with self.assertRaises(usermail.MailConnectError):
                usermail.triage(self.ME, "看看", "other@co.com")

    def test_限流就重试_一直失败的要报出来(self):
        """第一批限流两次后取到，第二批一直限流：取到的照用，没取到的数要报出来"""
        A = lambda x: {"mail_address": x}
        ids, n = [f"u{i}" for i in range(25)], {"ok": 0}

        def get(token, path, params=None):
            if path.endswith("/profile"):
                return self.profile_get(token, path)
            return {"items": [] if params.get("folder_id") == "SENT" else ids, "has_more": False}

        def batch(token, box, part):
            if "u0" in part:
                n["ok"] += 1
                if n["ok"] == 3:
                    return [{"message_id": m, "thread_id": m, "subject": m, "head_from": A("x@a.com"), "to": [A("wxt@co.com")]} for m in part]
            raise usermail.FeishuError("batch", 99991400, "request trigger frequency limit")
        with mock.patch.object(usermail, "_get", side_effect=get), mock.patch.object(usermail, "_batch", side_effect=batch), \
             mock.patch.object(usermail.time, "sleep"):
            r = usermail.triage(self.ME, "看看", "mkt@co.com")
        self.assertEqual((n["ok"], r["status"], r["unread_messages"], r["failed"]), (3, "partial", 20, 5))
        self.assertIn("别当成翻完了", r["warning"])


class BatchTest(unittest.TestCase):
    """一口气查二三十个人的来信，逐封取信会撞上飞书限流（每分钟 100 次、所有人共用），全部失败"""
    LIMITED = usermail.FeishuError("x", 99991400, "request trigger frequency limit")

    def setUp(self):
        p = [mock.patch.object(userauth, "relay_enabled", return_value=True), mock.patch.object(userauth, "relay_token", return_value="tok"),
             mock.patch.object(userauth, "scopes_ok", return_value=True), mock.patch.object(usermail.time, "sleep")]
        self.sleep = [x.start() for x in p][-1]
        for x in p:
            self.addCleanup(x.stop)

    def box(self, n, hit=()):
        ids = [f"m{i}" for i in range(n)]
        self.posts = []

        def call(method, token, path, params=None, body=None):
            if path.endswith("/batch_get"):
                self.posts.append(body)
                return {"messages": [{"message_id": m, "subject": "Otto" if m in hit else "x"} for m in reversed(body["message_ids"])]}
            if path.endswith("/messages"):
                k = int((params or {}).get("page_token") or 0)
                size = (params or {}).get("page_size") or 20
                return {"items": ids[k:k + size], "has_more": k + size < n, "page_token": str(k + size)}
            raise AssertionError("逐封取了：" + path)
        return mock.patch.object(usermail, "_call", side_effect=call)

    def test_按关键词翻100封只发5次取信_顺序照旧(self):
        with self.box(300, hit=("m3", "m90")):
            r = usermail.list_messages(WHO, "找 Otto 的来信", query="otto", scan=180, limit=7)
        self.assertEqual([m["message_id"] for m in r["messages"]], ["m3", "m90"])
        self.assertEqual([len(b["message_ids"]) for b in self.posts], [20] * 5)
        self.assertEqual({b["format"] for b in self.posts}, {"metadata"})

    def test_够数就停(self):
        with self.box(300, hit=("m3",)):
            usermail.list_messages(WHO, "找 Otto 的来信", query="otto", scan=100, limit=1)
        self.assertEqual(len(self.posts), 1)

    def test_一封都没取到就报错_不说成没有来信(self):
        with self.box(30), mock.patch.object(usermail, "_batch", side_effect=self.LIMITED):
            with self.assertRaisesRegex(usermail.MailConnectError, "别当成没有来信"):
                usermail.list_messages(WHO, "找 Otto 的来信", query="otto", scan=40)

    def test_取到一部分报partial(self):
        def batch(token, box, part):
            if "m0" in part:
                return [{"message_id": m, "subject": "Otto"} for m in part]
            raise self.LIMITED
        with self.box(40), mock.patch.object(usermail, "_batch", side_effect=batch):
            r = usermail.list_messages(WHO, "找 Otto 的来信", query="otto", scan=40, limit=50)
        self.assertEqual((r["status"], len(r["messages"]), r["failed"]), ("partial", 20, 20))
        self.assertIn("20 封没取到", r["note"])

    def test_邮箱是空的不算失败(self):
        with self.box(0):
            self.assertEqual(usermail.list_messages(WHO, "看新信")["status"], "ok")

    def test_飞书少回一封要记下来(self):
        failed = []
        with mock.patch.object(usermail, "_batch", return_value=[{"message_id": "b"}]):
            self.assertEqual([m["message_id"] for m in usermail._metas("tok", "me", ["a", "b"], failed)], ["b"])
        self.assertEqual(failed, ["a 没取到"])

    def test_不是限流的错退回逐封取(self):
        failed = []

        def one(token, mid, fmt, box="me"):
            if mid == "bad":
                raise usermail.FeishuError("x", 1230002, "invalid id")
            return {"message_id": mid}
        with mock.patch.object(usermail, "_batch", side_effect=usermail.FeishuError("x", 1230002, "invalid id")), \
             mock.patch.object(usermail, "_message", side_effect=one):
            ms = usermail._metas("tok", "me", ["a", "bad", "c"], failed)
        self.assertEqual(([m["message_id"] for m in ms], failed), (["a", "c"], ["bad 没取到"]))

    def test_限流照飞书说的秒数等_一共不超过上限(self):
        resp = lambda code, secs=None: mock.Mock(status_code=200, headers={"x-ogw-ratelimit-reset": secs} if secs else {},
                                                 json=lambda: {"code": code, "msg": "request trigger frequency limit", "data": {"ok": 1}})
        cl = lambda *rs: mock.patch.object(usermail, "client", return_value=mock.Mock(session=mock.Mock(request=mock.Mock(side_effect=list(rs)))))
        with cl(resp(99991400, "37"), resp(0)):
            self.assertEqual(usermail._get_retry("tok", "/x"), {"ok": 1})
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [37])
        self.sleep.reset_mock()
        with cl(*[resp(99991400, "50")] * 6), self.assertRaises(usermail.FeishuError):
            usermail._get_retry("tok", "/x")
        self.assertLessEqual(sum(c.args[0] for c in self.sleep.call_args_list), usermail.RETRY_WAIT)
