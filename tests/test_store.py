"""本地库留住飞书上已经撤回 / 编辑掉的内容（主人 11-24）。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import atexit
import json
import os
import shutil
import tempfile
import unittest

# store 只认第一次导入时的目录，和别的测试共用一个临时库（同 test_reactions.py 的做法）
if "ODO_DATA_DIR" not in os.environ:
    os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
    atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)

from odo import store  # noqa: E402


def item(mid, text, deleted=False, updated=False, t=1000):
    content = store.RECALLED_TEXT if deleted else json.dumps({"text": text}, ensure_ascii=False)
    return {"message_id": mid, "chat_id": "oc_store", "msg_type": "text", "create_time": "1000", "update_time": str(t),
            "sender": {"sender_type": "user", "id": "ou_x"}, "body": {"content": content},
            "deleted": deleted, "updated": updated}


def row(mid):
    return store.db().execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone()


class RecallTest(unittest.TestCase):
    def test_recall_keeps_original(self):
        store.upsert_message(item("om_r1", "运单号 9361"))
        store.upsert_message(item("om_r1", "", deleted=True, t=2000))
        r = row("om_r1")
        self.assertEqual(r["deleted"], 1)
        self.assertEqual(json.loads(r["content"])["text"], "运单号 9361")
        self.assertEqual(r["recalled_at"], 2000)



    def test_edit_saves_old_version(self):
        store.upsert_message(item("om_e1", "明天发"))
        store.upsert_message(item("om_e1", "后天发", updated=True, t=2000))
        self.assertEqual(json.loads(row("om_e1")["content"])["text"], "后天发")
        old = store.db().execute("SELECT content, replaced_at FROM message_edits WHERE message_id='om_e1'").fetchall()
        self.assertEqual([(json.loads(o["content"])["text"], o["replaced_at"]) for o in old], [("明天发", 2000)])

    def test_card_fallback_does_not_overwrite(self):
        """卡片刚改过，飞书拉回「请升级至最新版本客户端」的降级版：留住原卡，不算编辑（主人 12-07）"""
        def card(mid, content, t):
            return {**item(mid, "", updated=True, t=t), "msg_type": "interactive", "body": {"content": content}}
        real = json.dumps({"schema": "2.0", "body": {"elements": [{"tag": "markdown", "content": "建单 150 件"}]}})
        fallback = {"title": "建单", "elements": [[{"tag": "img", "image_key": "img_x"},
                                                  {"tag": "text", "text": "请升级至最新版本客户端，以查看内容"}]]}
        store.upsert_message(card("om_f1", real, 1000))
        store.upsert_message(card("om_f1", json.dumps(fallback, ensure_ascii=False), 2000))
        self.assertEqual(row("om_f1")["content"], real)
        n = store.db().execute("SELECT COUNT(*) FROM message_edits WHERE message_id='om_f1'").fetchone()[0]
        self.assertEqual(n, 0)
        newer = json.dumps({"schema": "2.0", "body": {"elements": [{"tag": "markdown", "content": "已建好"}]}})
        store.upsert_message(card("om_f2", json.dumps({**fallback, "user_dsl": newer}, ensure_ascii=False), 3000))
        self.assertEqual(row("om_f2")["content"], newer)   # 带了原卡就用原卡

    def test_edit_card_keeps_sent_card_when_feishu_returns_fallback(self):
        from unittest import mock
        from odo import send
        store.upsert_message({**item("om_f3", ""), "msg_type": "interactive",
                              "body": {"content": json.dumps({"schema": "2.0", "body": {"elements": []}})}})
        fb = json.dumps({"title": "x", "elements": [[{"tag": "text", "text": "请升级至最新版本客户端，以查看内容"}]]},
                        ensure_ascii=False)
        cl = mock.Mock()
        cl.get_message.return_value = {"message_id": "om_f3", "chat_id": "oc_store", "msg_type": "interactive",
                                       "body": {"content": fb}}
        card = {"schema": "2.0", "body": {"elements": [{"tag": "markdown", "content": "已建好"}]}}
        with mock.patch("odo.send.client", return_value=cl):
            send.edit_card("om_f3", card, "t.flow")
        self.assertEqual(json.loads(row("om_f3")["content"]), card)

    def test_table_card_fallback_is_recognized(self):
        """带表格的卡片，飞书的降级版是另一句「请将客户端升级至最新版本，以查看表格内容」（主人 12-27）：
        改完存刚发上去的那张，同步拉到降级版不盖、也不当旧版本存"""
        from unittest import mock
        from odo import send
        def table(width):
            return {"config": {}, "elements": [{"tag": "markdown", "content": "缺货 3 单"},
                                               {"tag": "table", "columns": [{"name": "o", "display_name": "单号", "width": width}],
                                                "rows": [{"o": "123456"}]}]}
        fb = json.dumps({"title": None, "elements": [[{"tag": "text", "text": "缺货 3 单"}],
                                                     [{"tag": "img", "image_key": "img_x"},
                                                      {"tag": "text", "text": "请将客户端升级至最新版本，以查看表格内容"},
                                                      {"tag": "text", "text": ""}]]}, ensure_ascii=False)
        def card(content, t):
            return {**item("om_f4", "", updated=True, t=t), "msg_type": "interactive", "body": {"content": content}}
        edits = lambda: [json.loads(r[0]) for r in store.db().execute(
            "SELECT content FROM message_edits WHERE message_id='om_f4' ORDER BY id")]
        store.upsert_message({**card(json.dumps(table("auto")), 1000), "updated": False})
        cl = mock.Mock()
        cl.get_message.return_value = card(fb, 2000)
        with mock.patch("odo.send.client", return_value=cl):
            send.edit_card("om_f4", table("220px"), "t.flow")
        self.assertEqual(json.loads(row("om_f4")["content"]), table("220px"))
        store.upsert_message(card(fb, 3000))
        self.assertEqual(json.loads(row("om_f4")["content"]), table("220px"))
        self.assertEqual(edits(), [table("auto")])

    def test_resync_without_edit_flag_is_not_an_edit(self):
        store.upsert_message(item("om_e2", "a"))
        store.upsert_message(item("om_e2", "a "))  # 写法略有不同但飞书没标已编辑
        n = store.db().execute("SELECT COUNT(*) FROM message_edits WHERE message_id='om_e2'").fetchone()[0]
        self.assertEqual(n, 0)

    def test_restore_from_sends_once(self):
        store.upsert_message(item("om_s1", "", deleted=True))
        store.log_send(message_id="om_s1", chat_id="oc_store", msg_type="text", content=json.dumps({"text": "Odo 发的原文"}))
        self.assertEqual(store.restore_recalled_from_sends(), 1)
        self.assertEqual(json.loads(row("om_s1")["content"])["text"], "Odo 发的原文")
        self.assertEqual(store.restore_recalled_from_sends(), 0)


    def test_own_edit_keeps_old_and_resync_adds_nothing(self):
        store.upsert_message(item("om_o1", "收到，弄好跟你说"))
        new = item("om_o1", "已更新", updated=True, t=3000)
        store.record_own_edit(new)
        r = row("om_o1")
        self.assertEqual((json.loads(r["content"])["text"], r["updated"]), ("已更新", 1))
        store.upsert_message(new)  # 之后同步拉回同一份
        old = store.db().execute("SELECT content FROM message_edits WHERE message_id='om_o1'").fetchall()
        self.assertEqual([json.loads(o["content"])["text"] for o in old], ["收到，弄好跟你说"])

    def test_backfill_card_edits_once(self):
        def card(mid, text, t):
            c = json.dumps({"elements": [{"tag": "markdown", "content": text}]}, ensure_ascii=False)
            store.upsert_message({"message_id": mid, "chat_id": "oc_store", "msg_type": "interactive", "create_time": "1000",
                                  "update_time": str(t), "sender": {"sender_type": "app", "id": "cli_x"}, "body": {"content": c}})
            store.log_send(message_id=mid, chat_id="oc_store", msg_type="interactive", content=c, flow="t", sent_at=1)
        def edit(mid, text, at, err=None):
            c = json.dumps({"elements": [{"tag": "markdown", "content": text}]}, ensure_ascii=False)
            store.log_send(message_id=mid, chat_id="oc_store", msg_type="interactive", content=c, flow="t.edit", sent_at=at, error=err)
        text = lambda mid: json.loads(row(mid)["content"])["elements"][0]["content"]
        store.set_meta("card_edit_backfill_v1", None)
        card("om_cb1", "旧进展", 1000)
        edit("om_cb1", "新进展", 1000)           # 库里那版早于这次修改：补
        card("om_cb2", "确认卡", 1000)
        edit("om_cb2", "改过的确认卡", 1000)
        store.db().execute("UPDATE messages SET update_time=990000 WHERE message_id='om_cb2'")  # 改完马上同步回来的那版：不动
        card("om_cb3", "原卡", 1000)
        edit("om_cb3", "没改成", 1000, err="boom")  # 改失败的不算
        self.assertEqual(store.backfill_card_edits(), 1)
        self.assertEqual((text("om_cb1"), row("om_cb1")["updated"]), ("新进展", 1))
        self.assertEqual(text("om_cb2"), "确认卡")
        self.assertEqual(text("om_cb3"), "原卡")
        old = store.db().execute("SELECT content FROM message_edits WHERE message_id='om_cb1'").fetchall()
        self.assertEqual([json.loads(o["content"])["elements"][0]["content"] for o in old], ["旧进展"])
        self.assertEqual(store.backfill_card_edits(), 0)   # 只跑一次


if __name__ == "__main__":
    unittest.main()


class UnwrapPTest(unittest.TestCase):
    def test_p_paragraphs_become_lines(self):
        store.upsert_message(item("om_p1", "<p>要货申请：YHSQ1</p><p></p><p>@_user_1 a &amp; b</p>"))
        self.assertEqual(json.loads(row("om_p1")["content"])["text"], "要货申请：YHSQ1\n\n@_user_1 a & b")

    def test_edit_with_p_is_one_edit(self):
        store.upsert_message(item("om_p2", "我提交了一下月度申请"))
        store.upsert_message(item("om_p2", "<p>我提交了一下阅读申请</p>", updated=True, t=2000))
        store.upsert_message(item("om_p2", "<p>我提交了一下阅读申请</p>", updated=True, t=2000))
        self.assertEqual(json.loads(row("om_p2")["content"])["text"], "我提交了一下阅读申请")
        n = store.db().execute("SELECT COUNT(*) FROM message_edits WHERE message_id='om_p2'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_literal_tag_in_sentence_kept(self):
        store.upsert_message(item("om_p3", "html 里用 <p> 包一段"))
        self.assertEqual(json.loads(row("om_p3")["content"])["text"], "html 里用 <p> 包一段")

    def test_existing_rows_cleaned_once(self):
        store.db().execute("INSERT OR REPLACE INTO messages(message_id, chat_id, msg_type, content) VALUES(?,?,?,?)",
                           ("om_p4", "oc_store", "text", json.dumps({"text": "<p>旧的</p><p>两行</p>"}, ensure_ascii=False)))
        store.set_meta("unwrap_p_v1", "")
        self.assertGreaterEqual(store.unwrap_p_existing(), 1)
        self.assertEqual(json.loads(row("om_p4")["content"])["text"], "旧的\n两行")
        self.assertEqual(store.unwrap_p_existing(), 0)
