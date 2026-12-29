"""飞书邮箱签名：SVG 转 PNG、第一次先发测试信给本人看（mailsign）。不发网络请求。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import types
import unittest
from unittest import mock

from odo import mailsign, store  # noqa: E402

ME, HER = "ou_ann", "ann@brand.com"
PNG = b"\x89PNG0000"
SVG = b'<svg class="icon" viewBox="0 0 24 12" fill="currentColor" xmlns="http://www.w3.org/2000/svg"><path d="M0 0h9z"/></svg>'
img = lambda cid, data, name="a.png": {"cid": cid, "data": data, "filename": name, "mime": "x"}


def renderer(calls=None):
    def f(**k):
        (calls if calls is not None else []).append(k)
        return PNG
    return mock.patch.dict(_sys.modules, {"resvg_py": types.SimpleNamespace(svg_to_bytes=f)})


class ImageTest(unittest.TestCase):
    def test_看内容认格式_不信文件名(self):
        self.assertEqual([mailsign.kind(x) for x in (PNG, b"\xff\xd8\xff1", b"GIF89a", b"RIFF1234WEBP", SVG, b"<?xml version='1.0'?>\n" + SVG, b"BM12", b"", None)],
                         ["image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml", "image/svg+xml", "", "", ""])
        self.assertEqual(mailsign.fit([img("a", b"\xff\xd8\xff1", "x.png")])[0]["mime"], "image/jpeg")

    def test_签名里的SVG转PNG_按原比例放大_记下原来的宽(self):
        calls = []
        with renderer(calls):
            kept = mailsign.fit([img("s", SVG, "ig.svg"), img("p", PNG)], render=True)
        self.assertEqual([(k["cid"], k["mime"], k["filename"]) for k in kept], [("s", "image/png", "ig.png"), ("p", "image/png", "a.png")])
        self.assertEqual((calls[0]["width"], calls[0]["height"], kept[0]["wide"]), (128, 64, 24))

    def test_别人来信里的SVG不转_转不了的去掉_不报错(self):
        with renderer():
            self.assertEqual(mailsign.fit([img("s", SVG), img("b", b"BM12")]), [])
        with mock.patch.dict(_sys.modules, {"resvg_py": None}):
            self.assertEqual(mailsign.fit([img("s", SVG)], render=True), [])

    def test_会去读别处文件的SVG不转(self):
        bad = [b'<image href="file:///etc/passwd"/>', b'<use href="http://x/a.svg#b"/>', b"<use xlink:href='/data/odo.db'/>", b'<!ENTITY x SYSTEM "file:///a">',
               b'<rect fill="url(http://x)"/>', b"<style>@import 'http://x'</style>"]
        with renderer():
            for b in bad:
                self.assertIsNone(mailsign.to_png(SVG.replace(b"</svg>", b + b"</svg>")), b)
            self.assertIsNotNone(mailsign.to_png(SVG.replace(b"</svg>", b'<use href="#a"/><rect fill="url(#g)"/></svg>')))

    def test_没写宽度的图补上原来的宽_写了的不动(self):
        h = '<img src="cid:s"><img width="16" src="cid:s"><img style="width:20px" src="cid:s"><img src="cid:p">'
        self.assertEqual(mailsign.pin(h, [{"cid": "s", "wide": 24}, {"cid": "p"}]),
                         '<img width="24" src="cid:s"><img width="16" src="cid:s"><img style="width:20px" src="cid:s"><img src="cid:p">')


class GateTest(unittest.TestCase):
    def setUp(self):
        c = store.db()
        c.execute("DELETE FROM meta")
        c.commit()
        self.cards, self.posts, self.handed = [], [], []

        def card(*a, **k):
            self.cards.append((a, k))
            return {"message_id": f"om_{len(self.cards)}"}
        for p in (mock.patch("odo.choices.send_choice_card", side_effect=card), mock.patch("odo.choices.card_result", return_value=True),
                  mock.patch("odo.todos.handoff", side_effect=lambda *a, **k: self.handed.append((a, k)))):
            p.start()
            self.addCleanup(p.stop)

    def test(self, **k):
        return mailsign.send_test(ME, HER, "Ann Lee", "<p>hi</p>", [img("s", PNG)], self.posts.append, **k)

    def click(self, om, label, who=ME):
        with mock.patch("odo.choices.get_choice", return_value={"status": "chosen", "operator": who, "label": label}):
            mailsign.on_choice(om)

    def test_没看过的要先问_测试信只发给本人(self):
        self.assertIn("signature-test", mailsign.ask(ME, "Ann Lee"))
        self.assertEqual(self.test()["status"], "waiting_confirm")
        self.assertEqual([p["to"] for p in self.posts], [[{"mail_address": HER}]])
        self.assertEqual(self.posts[0]["attachments"][0]["cid"], "s")
        self.assertIn("等他在卡上点", mailsign.ask(ME, "Ann Lee"))
        self.assertEqual(self.test()["status"], "duplicate")
        self.assertEqual((len(self.posts), len(self.cards)), (1, 1))

    def test_本人点了可以才能带_换一份签名要重新看(self):
        self.test()
        self.click("om_1", mailsign.YES, who="ou_x")
        self.assertFalse(mailsign.ready(ME, "Ann Lee"))
        self.click("om_1", mailsign.YES)
        self.click("om_1", mailsign.YES)
        self.assertIsNone(mailsign.ask(ME, "Ann Lee"))
        self.assertIsNotNone(mailsign.ask(ME, "Ann"))
        self.assertEqual(len(self.handed), 1)

    def test_不对就停着_不带就记下_以后改主意还能带(self):
        self.test()
        self.click("om_1", mailsign.WRONG)
        self.assertIn("不对", mailsign.ask(ME, "Ann Lee"))
        self.assertEqual(self.test(again=True)["status"], "waiting_confirm")
        self.click("om_2", mailsign.NONE)
        self.assertTrue(mailsign.declined(ME))
        mailsign.accept(ME, "Ann Lee")
        self.assertFalse(mailsign.declined(ME))

    def test_测试信没发出去就不发卡(self):
        with self.assertRaises(OSError):
            mailsign.send_test(ME, HER, "A", "<p></p>", [], mock.Mock(side_effect=OSError("x")))
        self.assertEqual((self.cards, mailsign.state(ME)), ([], {}))


if __name__ == "__main__":
    unittest.main()
