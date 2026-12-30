"""私聊顶部挂说明书标签（主人 12-01）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import identity, manualtab, store  # noqa: E402

ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))


class Fake:
    def __init__(self, tabs=(), fail=False):
        self.tabs, self.fail, self.posts = list(tabs), fail, 0

    def request(self, method, path, step, **kw):
        if self.fail:
            raise RuntimeError("网络")
        if method == "POST":
            self.posts += 1
            self.tabs += kw["json"]["chat_tabs"]
        return {"chat_tabs": self.tabs}


URL = "https://example.feishu.cn/docx/manual"


@mock.patch.object(manualtab, "MANUAL_URL", URL)
class ManualTabTest(unittest.TestCase):
    def test_第一次挂_之后不再挂_移除了也不挂回去(self):
        f = Fake()
        self.assertEqual(manualtab.ensure("oc_mt1", f), "added")
        f.tabs = []
        self.assertEqual(manualtab.ensure("oc_mt1", f), "done")
        self.assertEqual(f.posts, 1)

    def test_已经有了不重复挂(self):
        f = Fake([{"tab_type": "doc", "tab_content": {"doc": URL}}])
        self.assertEqual(manualtab.ensure("oc_mt2", f), "already")
        self.assertEqual(f.posts, 0)

    def test_失败不抛_隔一天重试(self):
        self.assertEqual(manualtab.ensure("oc_mt3", Fake(fail=True)), "failed")
        f = Fake()
        self.assertEqual(manualtab.ensure("oc_mt3", f), "wait")
        store.set_meta("manual_tab:oc_mt3", {"ok": False, "at": store.now() - manualtab.RETRY - 1})
        self.assertEqual(manualtab.ensure("oc_mt3", f), "added")

    def test_没配说明书不挂也不报错(self):
        f = Fake(fail=True)
        with mock.patch.object(manualtab, "MANUAL_URL", ""):
            self.assertEqual(manualtab.ensure("oc_mt4", f), "off")
            manualtab.ensure_later("oc_mt4")
        self.assertIsNone(store.get_meta("manual_tab:oc_mt4"))

    @unittest.skipUnless(_os.path.isdir(_os.path.join(ROOT, "codex")), "发版包里没有 codex/")
    def test_语气里的链接和代码一致(self):
        self.assertIn(identity.MANUAL_URL, open(_os.path.join(ROOT, "codex", "tone.md"), encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
