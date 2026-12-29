"""quotes.py：对方引用一条消息回话，把原话和它记在哪几件在办里交给代回当线索。

起因：同事引用机器人那条「请给某人发管理员邀请」问「她的邮箱是多少？」，代回是靠在办里碰巧写着他名字才接上；
按名字找会漏，群聊提示原来也不带在办。只当线索：引用旧消息说新事很常见，不能硬归进那件在办。
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import unittest
from unittest import mock

from odo import codexreply, quotes, store, todos  # noqa: E402

NOW = 1_800_000_000
P2P, GROUP = "oc_zhou", "oc_proj"


def msg(mid, cid, text, t, sender="user", sid="ou_zhou", parent=None):
    store.upsert_message({"message_id": mid, "chat_id": cid, "msg_type": "text", "create_time": t * 1000,
                          "update_time": t * 1000, "sender": {"id": sid, "sender_type": sender},
                          "body": {"content": json.dumps({"text": text})}, "parent_id": parent})


def sent(mid, cid, text, t):
    """Odo 发出去的一条：sends 记一笔，消息库里也有"""
    store.db().execute("INSERT INTO sends (message_id, chat_id, flow, sent_at, msg_type, content) VALUES (?,?,?,?,?,?)",
                       (mid, cid, "crm.notify", t, "text", json.dumps({"text": text})))
    msg(mid, cid, text, t, sender="app", sid="cli_odo")


class QuotesTest(unittest.TestCase):
    def setUp(self):
        for t in ("todos", "todo_logs", "sends", "messages"):
            store.db().execute(f"DELETE FROM {t}")
        env = mock.patch.dict("os.environ", {"ODO_TODO_EXPIRE_DAYS": "3650"})
        env.start()
        self.addCleanup(env.stop)

    def _add(self, title, **kw):
        args = dict(title=title, for_name="小禾", waiting="等人回", next_at=store.now() + 3600, done_when="办完告诉 小禾")
        args.update(kw)
        return todos.add(**args)

    def test_odo_message_in_parent_and_child_logs_child_first(self):
        sent("om_ask", P2P, "公司的共享盘在统一管理，想请木子一起接手，麻烦给她发个管理员邀请", NOW - 86400)
        main = self._add("小禾的项目群：周报数据自动回填", chat_id=GROUP)
        kid = self._add("木子加入共享盘管理员", parent=main, waiting="等老周确认邀请已发")
        todos.note(main, "已私聊请老周发邀请（om_ask）")
        todos.note(kid, "已私聊请老周发邀请（om_ask）")
        hit = quotes.lookup(store.db(), "om_ask")
        self.assertTrue(hit["quoted"]["odo"])
        self.assertIn("木子", hit["quoted"]["text"])
        self.assertEqual([t["id"] for t in hit["todos"]], [kid, main], "子项比主线具体，排前面")

    def test_asked_counts_and_cap_four(self):
        sent("om_multi", P2P, "这几件一起问下", NOW - 600)
        ids = [self._add(f"第 {i} 件") for i in range(6)]
        for i in ids:
            todos.note(i, "合着问了", asked="om_multi")
        hit = quotes.lookup(store.db(), "om_multi")
        self.assertEqual(len(hit["todos"]), quotes.MAX_TODOS, "一条合问多件，最多带 4 件")

    def test_user_message_only_matches_source_not_logs(self):
        """人发的消息只认「提这件事的那条」：进展里记着的人话常是反面记录（另由某单跟、已撤回）"""
        msg("om_user", GROUP, "建议由业务伙伴部门承接公司资产管理", NOW - 600, sid="ou_muzi")
        a = self._add("公司共享资料牵头", message_id="om_user", chat_id=GROUP)
        b = self._add("木子加入共享盘管理员")
        todos.note(b, "木子建议（om_user）由另一件跟，这里不管")
        hit = quotes.lookup(store.db(), "om_user")
        self.assertFalse(hit["quoted"]["odo"])
        self.assertEqual([t["id"] for t in hit["todos"]], [a])

    def test_closed_only_gives_hint(self):
        sent("om_old", P2P, "单子发出了吗", NOW - 600)
        t = self._add("旧事")
        todos.note(t, "问了 om_old")
        todos.close(t, "办完了")
        hit = quotes.lookup(store.db(), "om_old")
        self.assertEqual(hit["todos"], [])
        self.assertEqual([x["id"] for x in hit["closed"]], [t])

    def test_unknown_and_no_todo(self):
        self.assertIsNone(quotes.lookup(store.db(), "om_nowhere"))
        sent("om_chat", P2P, "好的～", NOW - 600)
        hit = quotes.lookup(store.db(), "om_chat")
        self.assertEqual((hit["todos"], hit["closed"]), ([], []))

    def test_annotate_marks_message_and_merges(self):
        sent("om_ask", P2P, "麻烦给木子发个管理员邀请", NOW - 86400)
        kid = self._add("木子加入共享盘管理员")
        todos.note(kid, "问了", asked="om_ask")
        items = [{"new": [{"message_id": "om_q1", "parent_id": "om_ask", "text": "她的邮箱是多少？"},
                          {"message_id": "om_q2", "parent_id": "om_ask", "text": "我先发了"},
                          {"message_id": "om_q3", "text": "另外周报按周三"}]}]
        quotes.annotate(items)
        new = items[0]["new"]
        self.assertEqual(new[0]["quoted_todos"], [{"id": kid, "parent_id": None}])
        self.assertNotIn("quoted", new[2])
        self.assertEqual([t["id"] for t in items[0]["quote_todos"]], [kid], "同一件只带一次")

    def test_prompt_shows_quote_as_clue_and_adds_unmatched_todo(self):
        """名字没对上（在办里只写了「老周」）也接得上；文案是线索，不是「回的就是」"""
        sent("om_ask", P2P, "公司的共享盘在统一管理，想请木子一起接手，麻烦给她发个管理员邀请", NOW - 86400)
        main = self._add("小禾的项目群")
        kid = self._add("木子加入共享盘管理员", parent=main, waiting="等老周确认邀请已发")
        todos.note(kid, "问了", asked="om_ask")
        item = {"chat_id": P2P, "name": "老周", "open_id": "ou_zhou",
                "new": [{"message_id": "om_q", "at": "12-16 08:41:00", "parent_id": "om_ask", "text": "她的邮箱是多少？"}],
                "recent": []}
        quotes.annotate([item])
        hist = "\n".join(codexreply._history_lines(item))
        self.assertIn("引用的是 你（Odo）", hist)
        self.assertIn("想请木子一起接手", hist, "被引用的原话给出来")
        self.assertIn(f"#{kid}（主线 #{main}）", hist)
        self.assertIn("引用只是线索", hist)
        self.assertNotIn("回的就是", hist)
        with mock.patch.object(codexreply, "todo_items", return_value=[]):
            extra = codexreply.quote_todo_lines(item, have=[])
        self.assertTrue(extra and extra[0].startswith(f"- #{kid} 木子加入共享盘管理员"))
        self.assertEqual(codexreply.quote_todo_lines(item, have=[str(kid)]), [], "名字已经找到的不重复列")

    def test_group_prompt_lists_quoted_todos(self):
        """群聊提示原来不带在办：引用到的在办整件列出来"""
        sent("om_ask", GROUP, "木子收到邀请后用自己的账号接受就好", NOW - 3600)
        kid = self._add("木子加入共享盘管理员", chat_id=GROUP)
        todos.note(kid, "群里说明了怎么接受（om_ask）")
        item = {"chat_id": GROUP, "group_name": "项目群", "waiting_sec": 30, "last_message_id": "om_g",
                "new": [{"message_id": "om_g", "at": "12-16 09:30:00", "from": "木子", "open_id": "ou_muzi", "kind": "reply_odo",
                         "parent_id": "om_ask", "text": "邀请收到了，接受了"}],
                "recent": []}
        quotes.annotate([item])
        with mock.patch.object(codexreply, "decision_lines", return_value=[]):
            p = codexreply.build_group_prompt(item, dry=True)
        self.assertIn("引用到的消息记在这几件在办里", p)
        self.assertIn(f"- #{kid} 木子加入共享盘管理员", p)
        self.assertIn("引用只是线索", p)

    def test_no_quote_no_nudge(self):
        item = {"new": [{"message_id": "om_q", "at": "12-16 08:41:00", "text": "在吗"}], "recent": []}
        self.assertNotIn("引用只是线索", "\n".join(codexreply._history_lines(item)))


if __name__ == "__main__":
    unittest.main()
