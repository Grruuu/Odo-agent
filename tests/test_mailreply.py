"""飞书邮箱在原邮件上回复、转发（mailthread / usermail）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import base64
import datetime
import email
import email.policy
import time
import unittest
from unittest import mock

import requests

from odo import config, mailsign, mailthread, store, usermail, userauth  # noqa: E402

ME, HER = "ou_ann", "ann@brand.com"
PNG = b"\x89PNG0000"
b64 = lambda s: base64.urlsafe_b64encode(s.encode()).decode()
CN = datetime.timezone(datetime.timedelta(hours=8))


def msg(mid, day, frm, to, text, state=1, html=None, atts=(), subject="Re: Collab"):
    ts = datetime.datetime(2026, 12, day, 10, tzinfo=CN).timestamp()
    return {"message_id": mid, "thread_id": "T1", "internal_date": str(int(ts * 1000)), "message_state": state, "subject": subject,
            "head_from": {"mail_address": frm, "name": frm.split("@")[0]}, "to": [{"mail_address": to}], "cc": [], "attachments": list(atts),
            "smtp_message_id": f"{mid}@mx", "references": "<r0@mx><r1@mx>", "body_plain_text": b64(text), "body_html": b64(html or f"<div>{text}</div>")}


class Base(unittest.TestCase):
    def setUp(self):
        c = usermail._once_db()
        for t in ("meta", "mail_once"):
            c.execute(f"DELETE FROM {t}")
        c.commit()
        self.msgs = [msg("m1", 10, HER, "otto@x.com", "Hi Otto, want a tripod?", 2),
                     msg("m2", 11, "otto@x.com", HER, "Yes please", html='<div>Yes <img src="cid:logo@z"><img src="cid:gone@z"></div>',
                         atts=[{"id": "a1", "filename": "logo.png", "is_inline": True, "cid": "logo@z"}, {"id": "a2", "filename": "rates.pdf", "is_inline": False}])]
        self.sigs = {"signatures": [], "usages": []}
        for n in ("Main", "Shop"):
            mailsign.accept(ME, n)               # 看过测试信了
        self.found = []
        self.sent, self.drafts = [], {}

        def call(method, token, path, params=None, body=None):
            if path.endswith("/profile"):
                return {"primary_email_address": HER}
            if path.endswith("/signatures"):
                return self.sigs
            if path.endswith("/download_url"):
                return {"download_urls": [{"attachment_id": params["attachment_ids"], "download_url": "http://f/" + params["attachment_ids"]}]}
            if "/threads/" in path:
                return {"thread": {"messages": list(reversed(self.msgs))}}
            if path.endswith("/search"):
                return {"items": [{"id": x, "meta_data": {"message_biz_id": x}} for x in self.found]}
            if path.endswith("/drafts"):
                self.drafts["d1"] = body
                return {"draft": {"id": "d1"}}
            if method == "DELETE" and "/drafts/" in path:
                self.drafts.pop(path.rsplit("/", 1)[-1])
                return {}
            if path.endswith("/drafts/d1/send"):
                self.sent.append(self.drafts.pop("d1"))
                return {"message_id": "new1", "thread_id": "T1"}
            if path.endswith("/messages/batch_get"):
                return {"messages": [m for m in self.msgs if m["message_id"] in body["message_ids"]]}
            if path.endswith("/messages/send"):
                raise AssertionError("在原信上回不走直接发送")
            if path.endswith("/messages"):
                return {"items": [m["message_id"] for m in self.msgs if m["message_state"] == 2]}
            return {"message": next((m for m in self.msgs if m["message_id"] == path.rsplit("/", 1)[-1]), {})}
        self.cards = []

        def card(*a, **k):
            self.cards.append((a, k))
            return {"message_id": f"om_{len(self.cards)}"}
        for p in (mock.patch.object(usermail, "_call", side_effect=call), mock.patch.object(usermail, "_token", return_value="tok"),
                  mock.patch.object(userauth, "scopes_ok", return_value=True), mock.patch.object(usermail, "_app_get", return_value={}),
                  mock.patch.object(usermail, "_download", return_value=PNG), mock.patch("odo.choices.send_choice_card", side_effect=card),
                  mock.patch("odo.choices.card_result", return_value=True)):
            m = p.start()
            self.addCleanup(p.stop)
            if p.attribute == "card_result":
                self.result = m
            if p.attribute == "_call":
                self.call = m

    def ask(self, to=None, body="Hello Otto", **k):
        return usermail.send(ME, "跟进", to, None, body, **{"mail": "m2", **k})

    def click(self, om, label=usermail.CONFIRM, who=ME):
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": who, "label": label}):
            usermail.on_choice(om)

    def parsed(self, om="om_1"):
        raw = store.get_meta(f"mail_send:{om}")["payload"]["raw"]
        return email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default)


class ReplyTest(Base):
    def test_回复接在原往来下面_附原文_只带引用里用到的图(self):
        r = self.ask()
        self.assertEqual(r["status"], "waiting_confirm")
        m = self.parsed()
        self.assertEqual((m["In-Reply-To"], m["References"]), ("<m2@mx>", "<r0@mx> <r1@mx> <m2@mx>"))
        self.assertEqual(m["X-LMS-Reply-To-Message-Id"], "m2")      # 跟 lark-cli 一样带上
        self.assertEqual((m["Subject"], m["To"], m["From"]), ("Re: Collab", "otto <otto@x.com>", f"ann <{HER}>"))   # 名字照她自己发过的信
        html = m.get_body(("html",)).get_content()
        self.assertIn("Hello Otto", html)
        self.assertIn("Yes ", html)
        self.assertIn("cid:logo@z", html)
        self.assertNotIn("gone@z", html)
        self.assertIn("gmail_quote", html)
        self.assertIn("> Yes please", m.get_body(("plain",)).get_content())
        self.assertEqual([p.get_filename() for p in m.walk() if p.get_filename()], ["logo.png"])
        self.assertIn("接在哪封下面", str(self.cards[0][0][2]))

    def test_长编号原样写进信头_换日期后还在(self):
        from odo import mailthread
        smtp = "DM6PR12MB4123" + "ABCDEF0123456789" * 5 + "@DM6PR12MB4123.namprd12.prod.outlook.com"
        mid = "WXpqUUlRK2lxSVNQMWdaTWJSdW4ycStOZUNNPQ" * 3 + "=="
        orig = {**self.msgs[1], "message_id": mid, "smtp_message_id": smtp, "references": f"<a{smtp}><b{smtp}>"}
        raw, _ = mailthread.eml({"mail_address": HER}, [{"mail_address": "otto@x.com"}], [], [], "Re: a", "<p>a</p>", "a", orig=orig)
        head = base64.urlsafe_b64decode(mailthread.redate(mailthread.encode(raw))).partition(b"\r\n\r\n")[0].decode()
        self.assertNotIn("=?", head)
        self.assertIn(f"X-LMS-Reply-To-Message-Id: {mid}\r\n", head)
        m = email.message_from_string(head, policy=email.policy.default)
        self.assertEqual((m["In-Reply-To"], m["References"].split()), (f"<{smtp}>", [f"<a{smtp}>", f"<b{smtp}>", f"<{smtp}>"]))
        with self.assertRaises(mailthread.ThreadError):
            mailthread.eml({"mail_address": HER}, [{"mail_address": "otto@x.com"}], [], [], "Re: a", "a", "a", orig={**orig, "smtp_message_id": "a b"})

    def test_最新一封是她自己发的_回给原来的收件人(self):
        self.ask(mail="m1")
        self.assertEqual(self.parsed()["To"], "otto@x.com")

    def test_转发带原信附件和前缀_要写收件人(self):
        with self.assertRaisesRegex(usermail.MailConnectError, "收件人"):
            self.ask(mode="forward")
        self.ask(["cat@y.com"], mode="forward", others_ok=["otto@x.com"])
        m = self.parsed()
        self.assertEqual((m["Subject"], m["To"]), ("Fwd: Re: Collab", "cat@y.com"))
        self.assertEqual(m["X-LMS-Reply-To-Message-Id"], "m2")
        self.assertIn("rates.pdf", [p.get_filename() for p in m.walk()])
        self.assertIn("rates.pdf", str(self.cards[0][0][2]))

    def test_原文里有别人就不出卡_不附原文可以发(self):
        self.msgs[1]["body_plain_text"] = b64("Yes\nFrom: boss@brand.com")
        with self.assertRaisesRegex(usermail.MailConnectError, "boss@brand.com"):
            self.ask()
        self.assertEqual(self.cards, [])
        self.ask(with_quote=False)
        self.assertNotIn("boss@brand.com", self.parsed().as_string())
        self.assertEqual(self.parsed()["In-Reply-To"], "<m2@mx>")

    def test_不能在这段往来里回给不相干的人(self):
        with self.assertRaisesRegex(usermail.MailConnectError, "eve@z.com"):
            self.ask(["eve@z.com"])

    def test_带她的签名_签名里有结束语的_草稿自带的落款去掉(self):
        self.sigs = {"usages": [{"email_address": HER, "reply_signature_id": "9"}],
                     "signatures": [{"id": "9", "name": "Main", "signature_type": "USER", "content": '<div>Kind regards,</div>Ann | Brand <img src="cid:s1">',
                                     "images": [{"cid": "s1", "download_url": "http://s", "image_name": "s.png"}]}]}
        self.ask(body="Hello Otto\n\nBest regards,\nAnn")
        m = self.parsed()
        html = m.get_body(("html",)).get_content()
        self.assertNotIn("Best regards", html)
        self.assertIn("cid:s1", html)
        self.assertLess(html.index("Ann | Brand"), html.index("gmail_quote"))
        self.assertIn(usermail.signed_line("Main"), str(self.cards[0][0][2]))

    def test_SVG图标转成PNG_引用里同一个也换_别人的SVG去掉(self):
        svg = b'<svg viewBox="0 0 24 24"><path d="M0 0h9z"/></svg>'
        self.msgs[1] = msg("m2", 11, "otto@x.com", HER, "Yes", html='Yes <img src="cid:s1"><img src="cid:otto">',
                           atts=[{"id": "a1", "filename": "s.svg", "is_inline": True, "cid": "s1"}, {"id": "a2", "filename": "b.svg", "is_inline": True, "cid": "otto"}])
        self.sigs = {"usages": [{"email_address": HER, "reply_signature_id": "9"}],
                     "signatures": [{"id": "9", "name": "Main", "signature_type": "USER", "content": 'Ann <img src="cid:s1">',
                                     "images": [{"cid": "s1", "download_url": "http://s", "image_name": "s.svg"}]}]}
        with mock.patch.object(usermail, "_download", return_value=svg), mock.patch.object(mailsign, "to_png", return_value=(PNG, 24)):
            self.ask()
        m = self.parsed()
        html = m.get_body(("html",)).get_content()
        self.assertEqual((html.count('<img width="24" src="cid:s1">'), html.count("cid:otto")), (2, 0))
        self.assertEqual([(p.get_content_type(), p.get_filename()) for p in m.walk() if p.get_filename()], [("image/png", "s.png")])

    def test_卡上的失败原因写人话_原文留在记录里(self):
        old = self.call.side_effect
        self.call.side_effect = lambda m, t, p, params=None, body=None: (_ for _ in ()).throw(usermail.FeishuError("/drafts", 1236021, "inline image content type")) \
            if p.endswith("/drafts") else old(m, t, p, params, body)
        self.ask()
        self.click("om_1")
        shown = str(self.result.call_args)
        self.assertIn("飞书不收的图片格式", shown)
        self.assertNotIn("inline image", shown)
        self.assertIn("inline image", store.get_meta("mail_send:om_1")["error"])

    def test_签名没看过_停下等签名(self):
        store.set_meta(f"mail_sign:{ME}", {})
        self.sigs = {"usages": [{"email_address": HER, "reply_signature_id": "9"}],
                     "signatures": [{"id": "9", "name": "Main", "signature_type": "USER", "content": "Main Card"}]}
        with self.assertRaises(usermail.NeedSignature):
            self.ask(once=["k1"])
        self.assertEqual((self.cards, usermail.once_rows(ME, ["k1"])), ([], {}))

    def test_回复按名字带签名_签名里没结束语的留着草稿的落款(self):
        self.sigs = {"usages": [{"email_address": HER, "reply_signature_id": "9"}],
                     "signatures": [{"id": "9", "name": "Main", "signature_type": "USER", "content": "Main Card"},
                                    {"id": "8", "name": "Shop", "signature_type": "USER", "content": "Shop Card"}]}
        self.ask(body="Hello Otto\n\nBest regards,\nAnn", signature="Shop")
        html = self.parsed().get_body(("html",)).get_content()
        self.assertNotIn("Main Card", html)
        self.assertEqual((html.count("Shop Card"), html.count("Best regards")), (1, 1))
        self.assertLess(html.index("Best regards"), html.index("Shop Card"))
        self.assertLess(html.index("Shop Card"), html.index("gmail_quote"))
        self.assertIn(usermail.signed_line("Shop"), str(self.cards[0][0][2]))

    def test_点确认只发一次_别人点不算_发的是整封原始邮件(self):
        self.ask()
        self.click("om_1", who="ou_x")
        self.assertEqual(self.sent, [])
        self.click("om_1")
        self.click("om_1")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(set(self.sent[0]), {"raw"})
        self.assertEqual(store.get_meta("mail_send:om_1")["sent_thread_id"], "T1")

    def test_一件事只出一次卡_点了先不发也不再出_明确要发才行(self):
        self.assertEqual(self.ask(once=["k1", "k2"])["status"], "waiting_confirm")
        self.assertEqual(self.ask(once=["k2"])["status"], "duplicate")
        self.click("om_1", usermail.CANCEL)
        self.assertIn("先不发", self.ask(once=["k1"])["message"])
        self.assertEqual(self.ask(once=["k1"], again=True)["status"], "waiting_confirm")
        self.click("om_2")
        self.assertEqual(self.ask(once=["k1"], again=True)["status"], "duplicate")

    def test_卡没出成就放开(self):
        with mock.patch("odo.choices.send_choice_card", side_effect=RuntimeError("x")), self.assertRaises(RuntimeError):
            self.ask(once=["k1"])
        self.assertEqual(self.ask(once=["k1"])["status"], "waiting_confirm")

    def _broken(self, exc):
        old = self.call.side_effect

        def f(method, token, path, params=None, body=None):
            if path.endswith("/drafts/d1/send"):
                raise exc
            return old(method, token, path, params, body)
        self.call.side_effect = f

    def test_没收到回执不当成没发_已发送里有就算发了(self):
        self._broken(requests.Timeout())
        self.ask(once=["k1"])
        self.click("om_1")
        self.assertEqual(store.get_meta("mail_send:om_1")["status"], "uncertain")
        self.assertEqual(self.ask(once=["k1"])["status"], "duplicate")
        self.ask(once=["k2"])
        m = msg("s9", 20, HER, "otto@x.com", "Hello Otto", 2)
        m["internal_date"] = str(int(time.time() * 1000))
        self.msgs.append(m)
        self.click("om_2")
        rec = store.get_meta("mail_send:om_2")
        self.assertEqual((rec["status"], rec["sent_message_id"]), ("sent", "s9"))

    def test_飞书明确拒收_放开防重(self):
        self._broken(usermail.FeishuError("/send", 1236007, "daily limit"))
        self.ask(once=["k1"])
        self.click("om_1")
        self.assertEqual(store.get_meta("mail_send:om_1")["status"], "failed")
        self.assertEqual(self.drafts, {})
        self.assertEqual(self.ask(once=["k1"])["status"], "waiting_confirm")

    def test_网关超时当成没收到回执_草稿留着不重发(self):
        self._broken(usermail.FeishuError("/send", 504, "<html>"))
        self.ask(once=["k1"])
        self.click("om_1")
        rec = store.get_meta("mail_send:om_1")
        self.assertEqual((rec["status"], rec["draft_id"], list(self.drafts)), ("uncertain", "d1", ["d1"]))
        self.assertEqual(self.ask(once=["k1"])["status"], "duplicate")

    def test_草稿没建成就是没发(self):
        for exc in (requests.Timeout(), usermail.FeishuError("/drafts", 504, "<html>"), usermail.FeishuError("/drafts", 1234017, "denied")):
            old = self.call.side_effect
            self.call.side_effect = lambda m, t, p, params=None, body=None: (_ for _ in ()).throw(exc) if p.endswith("/drafts") else old(m, t, p, params, body)
            self.ask(once=["k1"])
            self.click(f"om_{len(self.cards)}")
            self.assertEqual(store.get_meta(f"mail_send:om_{len(self.cards)}")["status"], "failed")
            self.call.side_effect = old
        self.assertEqual(self.sent, [])
        self.assertEqual(self.ask(once=["k1"])["status"], "waiting_confirm")

    def test_没点确认不建草稿_没草稿权限先要授权_新信不要(self):
        self.ask()
        self.click("om_1", usermail.CANCEL)
        self.assertEqual((self.drafts, self.sent), ({}, []))
        with mock.patch.object(userauth, "scopes_ok", side_effect=lambda o, s: "message:modify" not in s), \
                mock.patch.object(userauth, "send_auth_card") as auth:
            self.assertEqual(self.ask(once=["k1"])["status"], "waiting_auth")
            self.assertEqual((auth.call_count, len(self.cards)), (1, 1))
            self.assertEqual(usermail.send(ME, "新信", ["a@b.com"], "Hi", "Hello")["status"], "waiting_confirm")
        self.assertEqual(self.ask(once=["k1"])["status"], "waiting_confirm")

    def test_草稿权限一次要全_不因为缺它再找人授权(self):
        self.assertIn("mail:user_mailbox.message:modify", config.FULL_SCOPES.split())
        self.assertNotIn("mail:user_mailbox.message:modify", config.MAIL_SEND_SCOPES + config.MAIL_SCOPES)

    def test_邮箱关了自动发信_不当成发出去了(self):
        old = self.call.side_effect
        self.call.side_effect = lambda m, t, p, params=None, body=None: {"automation_send_disable": {"reason": "off"}} \
            if p.endswith("/drafts/d1/send") else old(m, t, p, params, body)
        self.ask()
        self.click("om_1")
        self.assertEqual(store.get_meta("mail_send:om_1")["status"], "failed")
        self.assertEqual(self.drafts, {})

    def test_重启打断的查清再改卡_不重发(self):
        self.ask(once=["k1"])
        rec = store.get_meta("mail_send:om_1")
        store.set_meta("mail_send:om_1", {**rec, "status": "sending", "sending_at": 100})
        usermail.recover(200)
        self.assertEqual(self.sent, [])
        self.assertIn(store.get_meta("mail_send:om_1")["status"], ("sent", "uncertain"))

    def test_发出时日期换成点确认那会儿(self):
        raw = mailthread.encode(b"From: a\r\nDate: old\r\n\r\nDate: body")
        out = base64.urlsafe_b64decode(mailthread.redate(raw))
        self.assertNotIn(b"Date: old", out)
        self.assertIn(b"Date: body", out)


if __name__ == "__main__":
    unittest.main()
