"""代回启动时服务端没响应要接着等，不能退出（不然电脑重启后反复起、断上十几分钟）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import codexreply  # noqa: E402

OK, BAD = SimpleNamespace(returncode=0), SimpleNamespace(returncode=1)
SLOW = subprocess.TimeoutExpired(["odo", "pending"], 30)


class WaitReadyTest(unittest.TestCase):
    def _run(self, replies, proxy=True, warn_after=600, tell=None, conf="127.0.0.1:10100"):
        with mock.patch.object(codexreply, "odo", side_effect=replies) as odo, \
                mock.patch.object(codexreply, "PROXY", conf), \
                mock.patch.object(codexreply, "_port_ok", **({"side_effect": proxy} if isinstance(proxy, list) else {"return_value": proxy})), \
                mock.patch.object(codexreply, "log"), \
                mock.patch.object(codexreply, "tell_owner", side_effect=tell) as told:
            codexreply.wait_ready(interval=0, warn_after=warn_after)
        return odo.call_count, told.call_count

    def test_timeout_keeps_waiting(self):
        self.assertEqual(self._run([SLOW, SLOW, BAD, OK]), (4, 0))

    def test_tell_timeout_keeps_waiting(self):
        self.assertEqual(self._run([OK, OK], proxy=[False, True], warn_after=-1, tell=SLOW), (2, 1))

    def test_no_proxy_configured_starts_right_away(self):
        """默认没配代理：不能等一个不存在的代理，否则代回永远起不来"""
        self.assertEqual(self._run([OK], proxy=[False, False], conf=""), (1, 0))


if __name__ == "__main__":
    unittest.main()
