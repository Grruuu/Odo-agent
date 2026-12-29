"""callname：怎么叫同事，不直呼全名（主人 12-28）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import unittest
from unittest import mock

import odo.__main__ as cli  # noqa: E402
from odo import callname, store, todos  # noqa: E402
from odo.botconfig import OWNER_NAME  # noqa: E402

DIR = {"at": 0, "depts": {"d1": "运营部"}, "users": {
    "ou_cn1": {"name": "方致远（Wendy/小熊）", "depts": ["d1"]},
    "ou_cn2": {"name": "钟灵毓", "depts": ["d1"]},
    "ou_cn3": {"name": "邱晨", "depts": ["d1"]},
    "ou_cn4": {"name": "邱露（Dolly/向日葵）", "depts": ["d1"]},
    "ou_cn5": {"name": "潘小雅（Coco）", "depts": ["d1"]},
    "ou_cn6": {"name": "潘小雅（Mimi/ 豆包）", "depts": ["d1"]},
    "ou_cn7": {"name": OWNER_NAME, "en_name": "Boss", "depts": ["d1"]}}}


class CallNameTest(unittest.TestCase):
    def test_english_first(self):
        for display, en, want in [
                ("方致远（Wendy/小熊）", None, "Wendy"), ("邱露（Dolly/向日葵）", None, "Dolly"),
                ("骆志刚（骆工 /Lukas）", None, "Lukas"), ("唐海波（ Quen/小百科）", None, "Quen"), ("李钧（JASPER/小贾)", None, "Jasper"),
                ("奥提Otis", None, "Otis"), ("Anya Dewi Lestari", None, "Anya"),
                ("庄泽明", "Benny", "Benny"), ("谢艺文", "amber", "Amber"),
                ("霍咏梅（Milo/米粒）", "Amanda", "Milo")]:          # 名字后面写的比英文名那一栏准
            self.assertEqual(callname.call_name(display, en), want, display)

    def test_no_english(self):
        for display, en, want in [
                ("钟灵毓", None, "灵毓"), ("姚彩云（豆豆）", None, "彩云"), ("欧阳春晓", None, "春晓"),
                ("欧阳娜", None, "欧阳娜"), ("邱晨", None, "邱晨"), ("张炜（上海）", None, "张炜"),
                ("徐邦国", "徐邦国（开机）", "邦国"), ("", None, "")]:   # 英文名那一栏填的是中文，不用
            self.assertEqual(callname.call_name(display, en), want, display)


class FullNamesTest(unittest.TestCase):
    def setUp(self):
        store.set_meta("directory", DIR)
        self.addCleanup(store.set_meta, "directory", {})

    def names(self, text):
        return dict(callname.full_names(text))

    def test_hits(self):
        self.assertEqual(self.names("同步这事，方致远有单独回过你嘛？我明天再找钟灵毓"), {"方致远": ["Wendy"], "钟灵毓": ["灵毓"]})
        self.assertEqual(self.names("我去问问邱露"), {"邱露": ["Dolly"]})
        self.assertEqual(self.names("潘小雅说可以"), {"潘小雅": ["Coco", "Mimi"]})

    def test_known_but_not_in_directory(self):
        store.upsert_user("ou_cn8", "石广田（Perry）", source="member")
        self.addCleanup(lambda: (store.db().execute("DELETE FROM users WHERE open_id='ou_cn8'"), store.db().commit()))
        self.assertEqual(self.names("石广田说可以"), {"石广田": ["Perry"]})

    def test_not_hits(self):
        for ok in ["Wendy 有单独回过你嘛？灵毓说可以", "邱晨说可以", f"已经交给{OWNER_NAME}啦", "找潘小雅（Mimi）问", "找 Mimi（潘小雅）问",
                   '<at user_id="ou_cn1">方致远</at> 麻烦看下', "她原话是“找方致远就行”", "表是[方致远的排期](https://x.cn/a)",
                   "文件叫 方致远-排期.xlsx", "@方致远 麻烦看下", "收件人写方致远", "由邱露远负责", ""]:
            self.assertEqual(self.names(ok), {}, ok)

    def test_gate(self):
        a = type("A", (), {"style_ok": False, "to": "oc_x"})()
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_claude", "FEISHU_OWNER_CHAT_ID": "oc_owner"}):
            with self.assertRaises(SystemExit) as e, mock.patch("sys.stderr") as err:
                cli._style_gate(a, "方致远有单独回过你嘛？")
            self.assertEqual(e.exception.code, 5)
            self.assertIn("方致远 叫 Wendy", "".join(str(c.args[0]) for c in err.write.call_args_list))
            cli._style_gate(a, "Wendy 有单独回过你嘛？")
            a.style_ok = True
            cli._style_gate(a, "方致远有单独回过你嘛？")

    def test_gate_covers_small_print(self):
        """「替某某问」那行灰字也算"""
        a = type("A", (), {"style_ok": False, "to": "oc_x", "footnote": "替方致远问"})()
        with mock.patch.dict(os.environ, {"ODO_OWNER": "local_claude", "FEISHU_OWNER_CHAT_ID": "oc_owner"}):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                cli._style_gate(a, "这单什么时候能发呀？")
            a.footnote = "替 Wendy 问"
            cli._style_gate(a, "这单什么时候能发呀？")

    def test_of(self):
        with mock.patch.dict(os.environ, {"FEISHU_OWNER_OPEN_ID": "ou_cn7"}):
            self.assertEqual([callname.of(x) for x in ("ou_cn1", "ou_cn2", "ou_cn7", "ou_没这个人", None)],
                             ["Wendy", "灵毓", OWNER_NAME, "ou_没这个人", None])

    def test_who_gives_call(self):
        self.assertEqual([h["call"] for h in todos.find_people("方致远")], ["Wendy"])
        self.assertEqual([h["call"] for h in todos.find_people("灵毓")], ["灵毓"])


if __name__ == "__main__":
    unittest.main()
