"""webread.py：无头浏览器读网页（主人 12-02：查物流别在他电脑上弹窗）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import hubclient, policy, webread  # noqa: E402


class FakePage:
    """按顺序吐出页面文字"""
    def __init__(self, texts):
        self.texts = list(texts)

    def eval(self, expr):
        return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]


class WaitText(unittest.TestCase):
    def setUp(self):
        self.clock = [0.0]
        p1 = mock.patch.object(webread.time, "time", lambda: self.clock[0])
        p2 = mock.patch.object(webread.time, "sleep", lambda s: self.clock.__setitem__(0, self.clock[0] + s))
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)

    def test_waits_for_text(self):
        page = FakePage(["加载", "加载", "加载", "加载", "加载", "加载", "加载", "UL1YP 成功签收"])
        txt, ok = webread.wait_text(page, ["UL1YP"], timeout=30)
        self.assertTrue(ok)
        self.assertIn("成功签收", txt)

    def test_waits_until_placeholder_gone(self):
        # 17track：单号先出来、后面跟「查询中」，查完才是结果
        page = FakePage(["UL1YP 查询中"] * 10 + ["UL1YP 成功签收"])
        txt, ok = webread.wait_text(page, ["UL1YP"], timeout=30, gone=("查询中",))
        self.assertTrue(ok)
        self.assertNotIn("查询中", txt)

    def test_timeout(self):
        txt, ok = webread.wait_text(FakePage(["没有"]), ["UL1YP"], timeout=5)
        self.assertFalse(ok)

    def test_no_wait_text_waits_until_stable(self):
        page = FakePage(["a", "ab", "abc", "abcd"])
        txt, ok = webread.wait_text(page, None, timeout=30)
        self.assertTrue(ok)
        self.assertEqual(txt, "abcd")


LIMIT = "很抱歉，系统检测到您的IP或者网段访问太频繁，我们需要您输入一次验证码来保障17TRACK服务的稳定，给您带来的不便 ，敬请谅解。"


class BoxPage:
    """BLOCKER_JS 按顺序吐 boxes，正文按顺序吐 texts，最后一个一直重复"""
    def __init__(self, boxes, texts=("",)):
        self.boxes, self.texts = list(boxes), list(texts)

    def eval(self, expr):
        q = self.boxes if expr == webread.BLOCKER_JS else self.texts
        return q.pop(0) if len(q) > 1 else q[0]

    def cmd(self, method, **kw):
        self.painted = method == "Page.captureScreenshot"


class Blocker(WaitText):
    def test_paints_before_looking(self):
        # 12-17：后台标签页不渲染，验证框透明度停在 0，不画一帧就漏了
        page = BoxPage([None])
        real = page.eval
        page.eval = lambda e: "安全验证" if e == webread.BLOCKER_JS and getattr(page, "painted", False) else real(e)
        self.assertEqual(webread.find_blocker(page, f"A1\n查询不到\n{LIMIT}\n安全验证"), "安全验证")
        self.assertEqual(webread.find_blocker(page, "请拖动物体完成验证"), "安全验证")

    def test_limited_text_alone_counts(self):
        self.assertIn("访问太频繁", webread.find_blocker(BoxPage([None]), f"A1\n查询不到\n{LIMIT}"))

    def test_really_not_found_is_not_blocked(self):
        self.assertIsNone(webread.find_blocker(BoxPage([None]), "A1\n查询不到\n暂无信息"))
        self.assertEqual(self.clock[0], 0)  # 没有迹象的不多等

    def test_track123_hidden_box_is_not_blocked(self):
        # Track123 屏幕外常年藏着一个验证框
        self.assertIsNone(webread.find_blocker(BoxPage([None]), "Not found\n请拖动物体完成验证\n安全验证"))
        self.assertLessEqual(self.clock[0], 3)

    def test_closing_the_box_is_not_passing(self):
        self.assertFalse(webread._wait_verified(BoxPage([None], [LIMIT]), 10))
        self.assertTrue(webread._wait_verified(BoxPage(["安全验证", None], [LIMIT, "查询中"]), 10))

    def test_mark_unchecked(self):
        raw = f"全部\n(3)\n查询不到\n(2)\n收到信息\n(0)\nA1\n查询不到\n{LIMIT}\nB2\n查询不到\n暂无信息\nC3\n成功签收"
        text, nums = webread.mark_unchecked(raw)
        self.assertEqual(nums, ["A1"])
        self.assertIn("A1\n没查成", text)
        self.assertIn("B2\n查询不到", text)  # 真查过、没有的照旧
        self.assertNotIn("查询不到\n(2)", text)

    def test_wait_counts_from_notice(self):
        with mock.patch.object(webread, "VERIFY_WAIT", 300):
            for ago, want in ((None, 300), (0, 300), (100, 200), (900, webread.SHORT_WAIT)):
                with mock.patch.object(webread, "_notified_ago", return_value=ago):
                    self.assertEqual(webread._verify_wait("t.17track.net"), want)


class Wiring(unittest.TestCase):
    def test_default_gone(self):
        self.assertEqual(webread.default_gone("https://t.17track.net/zh-cn#nums=1"), ("查询中",))
        self.assertEqual(webread.default_gone("https://www.yuntrack.com/parcelTracking?id=1"), ())

    def test_only_http(self):
        with self.assertRaises(ValueError):
            webread.read("file:///etc/passwd")

    def test_headed_by_default(self):
        with mock.patch.dict(webread.os.environ, {}, clear=False):
            webread.os.environ.pop("ODO_WEBREAD_HEADLESS", None)
            self.assertFalse(webread.headless())
        with mock.patch.dict(webread.os.environ, {"ODO_WEBREAD_HEADLESS": "1"}):
            self.assertTrue(webread.headless())

    def test_restarts_when_mode_differs(self):
        # 昨天起的是无头的：现在默认有头，要关掉重起
        running = [{"User-Agent": "HeadlessChrome/158"}, None, {"User-Agent": "Chrome/158"}]
        with mock.patch.dict(webread.os.environ, {"ODO_WEBREAD_HEADLESS": ""}), \
                mock.patch.object(webread, "_running", side_effect=lambda **k: running.pop(0) if len(running) > 1 else running[0]), \
                mock.patch.object(webread, "stop") as stop, \
                mock.patch.object(webread.subprocess, "Popen") as popen, \
                mock.patch.object(webread, "_window_state"), \
                mock.patch.object(webread.os.path, "exists", return_value=True), \
                mock.patch.object(webread.os, "makedirs"), mock.patch.object(webread.os, "chmod"):
            info = webread.ensure_browser()
        stop.assert_called_once()
        self.assertNotIn("--headless=new", popen.call_args[0][0])
        self.assertEqual(info["User-Agent"], "Chrome/158")

    def test_notify_owner_once_per_host(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(webread, "PROFILE", d), \
                mock.patch.dict(webread.os.environ, {"FEISHU_OWNER_CHAT_ID": "oc_owner"}), \
                mock.patch.object(webread.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertEqual(webread._notify_owner("t.17track.net", "安全验证"), "已私聊主人")
            self.assertIn("oc_owner", run.call_args[0][0])
            self.assertIn("30 分钟内", webread._notify_owner("t.17track.net", "安全验证"))
            self.assertEqual(webread._notify_owner("www.track123.com", "拖动"), "已私聊主人")
            self.assertEqual(run.call_count, 2)

    def test_notify_owner_without_chat(self):
        with mock.patch.dict(webread.os.environ, {"FEISHU_OWNER_CHAT_ID": ""}):
            self.assertIn("没通知", webread._notify_owner("t.17track.net", "x"))

    def test_local_only_read_tier(self):
        self.assertIn("web-read", hubclient.LOCAL_ONLY)
        self.assertEqual(policy.TOOL_TIER.get("web-read"), "read")

    def test_prune_tabs_closes_dead_expired_and_excess_kept(self):
        import tempfile
        tabs = [
            {"id": "blank", "type": "page", "url": "about:blank"},
            {"id": "live_busy", "type": "page", "url": "https://t.17track.net/live"},
            {"id": "dead_leak", "type": "page", "url": "https://t.17track.net/leak"},
            {"id": "kept_expired", "type": "page", "url": "https://t.17track.net/old"},
            {"id": "kept_1", "type": "page", "url": "https://t.17track.net/k1"},
            {"id": "kept_2", "type": "page", "url": "https://t.17track.net/k2"},
            {"id": "kept_3", "type": "page", "url": "https://t.17track.net/k3"},
        ]
        closed = []

        def fake_get(path, **kw):
            if path == "/json/list":
                return tabs
            if path.startswith("/json/close/"):
                closed.append(path.split("/")[-1])
                return "Target is closing"
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(webread, "PROFILE", d), \
                mock.patch.object(webread, "_get", side_effect=fake_get), \
                mock.patch.object(webread, "_pid_alive", side_effect=lambda pid: pid == 111):
            webread._update_tabs(lambda m: m.update({
                "live_busy": {"at": 9900, "pid": 111, "keep": False},
                "dead_leak": {"at": 9900, "pid": 222, "keep": False},
                "kept_expired": {"at": 7000, "pid": 222, "keep": True},
                "kept_1": {"at": 9100, "pid": 222, "keep": True},
                "kept_2": {"at": 9200, "pid": 222, "keep": True},
                "kept_3": {"at": 9300, "pid": 222, "keep": True},
            }))
            got = webread.prune_tabs(now=10000, max_keep=2, max_age=1800)
        self.assertEqual(set(got), {"dead_leak", "kept_expired", "kept_1"})
        self.assertEqual(got, closed)
        self.assertNotIn("live_busy", got)
        self.assertNotIn("blank", got)

    def test_ephemeral_browser_auto_stops_when_started_here(self):
        import tempfile
        fake_page = mock.Mock()
        fake_page.eval.side_effect = lambda expr: {"location.href": "https://example.com", "document.title": "Ex"}.get(expr, "hello world")
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(webread, "PROFILE", d), \
                mock.patch.object(webread, "PORT", 19431), \
                mock.patch.object(webread, "_running", return_value=None), \
                mock.patch.object(webread, "ensure_browser", return_value={"User-Agent": "HeadlessChrome/159"}), \
                mock.patch.object(webread, "prune_tabs", return_value=[]), \
                mock.patch.object(webread, "_new_tab", return_value={"id": "t1", "webSocketDebuggerUrl": "ws://127.0.0.1:19431/devtools/page/t1"}), \
                mock.patch.object(webread, "Page", return_value=fake_page), \
                mock.patch.object(webread, "wait_text", return_value=("hello world", True)), \
                mock.patch.object(webread, "find_blocker", return_value=None), \
                mock.patch.object(webread, "_get", return_value="Target is closing"), \
                mock.patch.object(webread, "stop") as stop:
            res = webread.read("https://example.com")
        self.assertEqual(res["title"], "Ex")
        stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
