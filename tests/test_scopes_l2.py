"""第二批飞书权限（scopes-L2.json）：没开通就不进授权链接，要用到时说清楚去哪开；导入清单和代码要的对得上。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from odo import config, doctor, larkrun, sheetcopy, usersheet  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
L2 = set(" ".join((config.MAIL_DRAFT_SCOPES, config.SHEET_COPY_SCOPES, config.LARK_SCOPES)).split())


def user_scopes(name):
    with open(os.path.join(ROOT, "deploy", "feishu", name), encoding="utf-8") as f:
        return set(json.load(f)["scopes"]["user"])


class ScopesL2Test(unittest.TestCase):
    def full(self, on):
        env = {k: v for k, v in os.environ.items() if k != "ODO_SCOPES_L2"}
        if on:
            env["ODO_SCOPES_L2"] = "1"
        out = subprocess.run([sys.executable, "-c", "from odo import config; print(config.FULL_SCOPES)"], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return set(out.stdout.split())

    def test_off_by_default(self):
        off, on = self.full(False), self.full(True)
        self.assertTrue(off <= user_scopes("scopes-L1.json"), off - user_scopes("scopes-L1.json"))   # 只导了 L1 的，授权链接里不能有别的
        self.assertTrue(L2 <= on)

    def test_import_files_cover_code(self):
        self.assertTrue(L2 <= user_scopes("scopes-L1.json") | user_scopes("scopes-L2.json"))

    def test_off_says_where_to_turn_on(self):
        with mock.patch.object(larkrun, "L2_ON", False), mock.patch.object(larkrun, "FULL_SCOPES", "offline_access"), \
                mock.patch.object(larkrun, "token_scopes", return_value=set()):
            with self.assertRaises(larkrun.LarkError) as e:
                larkrun._askable("ou_me", ["base:field:update"])
        self.assertIn("scopes-L2.json", str(e.exception))
        with mock.patch.object(sheetcopy, "L2_ON", False), mock.patch.object(sheetcopy.userauth, "valid_token", return_value=None):
            with self.assertRaises(usersheet.SheetError) as e:
                sheetcopy._user_token("ou_me", "复制", "x", "y")
        self.assertIn("ODO_SCOPES_L2", str(e.exception))

    def test_doctor_only_hints(self):
        """可选项没配只提示，不算没装好；提示要能找到去哪配"""
        with mock.patch.object(config, "L2_ON", False), mock.patch.object(larkrun, "_bin", side_effect=larkrun.LarkError("没装")):
            (state, _, note), = doctor.extras(None)
            self.assertEqual(state, doctor.WARN)
            self.assertIn("没装 lark-cli", note)
            self.assertIn("SETUP_FOR_AI.md「表格的通用口子」", note)
            self.assertIn("服务端", doctor.extras("http://x")[0][2])
        with open(os.path.join(ROOT, "SETUP_FOR_AI.md"), encoding="utf-8") as f:
            self.assertIn("## 表格的通用口子", f.read())
        with mock.patch.object(config, "L2_ON", True), mock.patch.object(larkrun, "_bin", return_value="/x/lark-cli"):
            self.assertEqual(doctor.extras(None)[0][0], doctor.OK)


if __name__ == "__main__":
    unittest.main()
