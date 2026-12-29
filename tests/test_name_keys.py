"""people.name_keys：按名字找人时，通讯录里别人也在用的名字不单拿来搜。

两个人英文名都叫 Hazel：按「Hazel」搜在办，两人会串到对方的在办；开发需求按名字交集也会对上。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import codexreply, people, store, todos  # noqa: E402


class NameKeysTest(unittest.TestCase):
    def setUp(self):
        for t in ("users", "todos", "todo_logs"):
            store.db().execute(f"DELETE FROM {t}")
        for oid, name in (("ou_lin", "林小禾（Hazel）"), ("ou_zeng", "曾澄（Hazel）"), ("ou_tang", "唐木子（Moss）"),
                          ("ou_wa", "王宁（Nina/ 阿柚）"), ("ou_wc", "王宁（Tess）")):
            store.upsert_user(oid, name=name)
        people._SHARED["at"] = 0   # 通讯录变了，重算
        self.addCleanup(lambda: people._SHARED.update(at=0))
        env = mock.patch.dict("os.environ", {"ODO_TODO_EXPIRE_DAYS": "3650"})
        env.start()
        self.addCleanup(env.stop)

    def test_shared_alias_dropped_unique_kept(self):
        self.assertEqual(people.name_keys("林小禾（Hazel）"), ["林小禾"])
        self.assertEqual(people.name_keys("唐木子（Moss）"), ["唐木子", "Moss"])
        self.assertEqual(people.name_keys("王宁（Nina/ 阿柚）"), ["Nina", "阿柚"], "中文名重了就靠英文名、花名分")
        self.assertEqual(people.name_keys("Hazel"), ["Hazel"], "只给了重名的那个，照原样搜")
        self.assertEqual(people.name_keys("hazel 林小禾"), ["林小禾"], "大小写不同也算重名")
        self.assertEqual(codexreply._name_keys("曾澄（Hazel）"), ["曾澄"])

    def test_todo_list_by_person_no_cross(self):
        def add(title, for_name):
            return todos.add(title=title, for_name=for_name, waiting="等人回", next_at=store.now() + 3600, done_when="办完")
        lin = add("电池单等仓库发出", "林小禾（Hazel）")
        zeng = add("Hazel 的周报回填", "曾澄（Hazel）")
        got = [t["id"] for t in todos.listing(person="林小禾（Hazel）")]
        self.assertEqual(got, [lin], "不带上曾澄（Hazel）那件")
        self.assertEqual([t["id"] for t in todos.listing(person="曾澄 Hazel")], [zeng])
        self.assertEqual(sorted(t["id"] for t in todos.listing(person="Hazel")), sorted([lin, zeng]))

    def test_dev_rows_not_matched_by_shared_alias(self):
        rows = [{"id": 1, "status": "claimed", "for_name": "曾澄（Hazel）", "chat_id": "oc_zeng"},
                {"id": 2, "status": "claimed", "for_name": "林小禾（Hazel）", "chat_id": "oc_other"}]
        got = codexreply._dev_rows_for({"name": "林小禾（Hazel）", "chat_id": "oc_lin"}, "claimed", rows)
        self.assertEqual([d["id"] for d in got], [2])


if __name__ == "__main__":
    unittest.main()
