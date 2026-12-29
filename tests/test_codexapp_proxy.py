import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest

from odo import codexapp


class LocalNoProxyTest(unittest.TestCase):
    def test_adds_local_hosts_when_missing(self):
        env = codexapp.local_no_proxy({"PATH": "/bin"})
        for key in ("NO_PROXY", "no_proxy"):
            self.assertEqual(env[key].split(","), ["127.0.0.1", "localhost", "::1"])

    def test_keeps_existing_entries_without_duplicates(self):
        env = codexapp.local_no_proxy({"NO_PROXY": "localhost,.corp"})
        self.assertEqual(env["NO_PROXY"].split(","), ["localhost", ".corp", "127.0.0.1", "::1"])

    def test_does_not_touch_caller_env(self):
        src = {"PATH": "/bin"}
        codexapp.local_no_proxy(src)
        self.assertNotIn("NO_PROXY", src)


if __name__ == "__main__":
    unittest.main()
