"""聊天打包：本人转发的才收、没聊天授权不发卡、合并转发里的附件用根消息 id 下、包只发本人。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import types
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import chatpack, hubclient, policy, userauth, userscan  # noqa: E402

ME, OTHER = "ou_me", "ou_other"


def msg(mid, t="text", content=None, sender=ME, upper=None, thread=None, ts=1796600000000):
    x = {"message_id": mid, "msg_type": t, "create_time": str(ts), "sender": {"id": sender},
         "body": {"content": json.dumps(content or {"text": mid})}}
    if upper:
        x["upper_message_id"] = upper
    if thread:
        x["thread_id"] = thread
    return x


MERGE = [msg("om_root", "merge_forward", {}),
         msg("om_a", upper="om_root", sender=OTHER),
         msg("om_b", "image", {"image_key": "img_1"}, upper="om_root", sender=OTHER),
         msg("om_c", "file", {"file_key": "file_1", "file_name": "报价.xlsx"}, upper="om_root")]


class Leaves(unittest.TestCase):
    def test_merge_forward_drops_wrapper(self):
        self.assertEqual([x["message_id"] for x in chatpack._leaves(MERGE)], ["om_a", "om_b", "om_c"])

    def test_plain_message_kept(self):
        self.assertEqual(chatpack._leaves([msg("om_x")])[0]["message_id"], "om_x")

    def test_resources(self):
        self.assertEqual(chatpack.resources(MERGE[2]), [("img_1", "image", "img_1.png")])
        self.assertEqual(chatpack.resources(MERGE[3]), [("file_1", "file", "报价.xlsx")])
        self.assertEqual(chatpack.resources(msg("om_t")), [])


@mock.patch.object(userauth, "_who", lambda sid: {"ou_me": "雨辰", "ou_other": "小王"}.get(sid, sid))
class Forward(unittest.TestCase):
    def test_only_his_own_messages(self):
        def items(token, mid):
            self.assertIsNone(token)   # 机器人身份读他发给 Odo 的
            return {"om_root": MERGE, "om_bad": [msg("om_bad", sender=OTHER)]}[mid]
        with mock.patch.object(chatpack, "_get_items", items):
            r = chatpack.list_forward(ME, ["om_root", "om_bad"], "打包", "odo.chat_pack", "Odo")
        self.assertEqual([x["message_id"] for x in r["messages"]], ["om_a", "om_b", "om_c"])
        self.assertTrue(all(x["_root"] == "om_root" for x in r["messages"]))
        self.assertEqual(r["messages"][0]["sender_name"], "小王")
        self.assertIn("不是他本人", r["missing"][0]["why"])

    def test_bad_ids(self):
        with self.assertRaises(ValueError):
            chatpack.list_forward(ME, ["om_x;rm"], "r", "f", "i")


@mock.patch.object(userauth, "_who", lambda sid: sid)
class Chat(unittest.TestCase):
    def test_no_auth_never_sends_card(self):
        with mock.patch.object(userscan, "_token", return_value=None), \
                mock.patch.object(userauth, "send_auth_card") as card:
            r = chatpack.list_chat(ME, "oc_x", "打包", "odo.chat_pack", "Odo")
        self.assertEqual(r["status"], "no_auth")
        self.assertIn("合并转发", r["hint"])
        card.assert_not_called()

    def test_missing_chat_scope_is_no_auth(self):
        with mock.patch.object(userscan, "_token", return_value="tok"), \
                mock.patch.object(userauth, "scopes_ok", return_value=False), \
                mock.patch.object(userauth, "_ureq") as ureq:
            r = chatpack.list_chat(ME, "oc_x", "打包", "odo.chat_pack", "Odo")
        self.assertEqual(r["status"], "no_auth")
        ureq.assert_not_called()

    def _ureq(self, in_chat=True):
        pages = {None: ([msg("om_1"), msg("om_m", "merge_forward", {}), msg("om_2", thread="omt_1")], "p2"),
                 "p2": ([msg("om_3")], None)}

        def ureq(token, method, path, step, params=None, **kw):
            if not in_chat and path == "/im/v1/messages":
                raise chatpack.FeishuError("以本人身份翻会话", 230002, "Bot/User can NOT be out of the chat.")
            if path == "/im/v1/chats/oc_x":
                return {"name": "项目群"}
            if params and params.get("container_id_type") == "thread":
                return {"items": [msg("om_2"), msg("om_t1", thread="omt_1")], "has_more": False}
            items, nxt = pages[params.get("page_token")]
            return {"items": items, "has_more": bool(nxt), "page_token": nxt}
        return ureq

    def test_not_member(self):
        with mock.patch.object(userscan, "_token", return_value="tok"), \
                mock.patch.object(userauth, "scopes_ok", return_value=True), \
                mock.patch.object(userauth, "_ureq", self._ureq(in_chat=False)):
            r = chatpack.list_chat(ME, "oc_x", "打包", "odo.chat_pack", "Odo")
        self.assertEqual(r["status"], "failed")
        self.assertIn("读不到这个会话", r["error"])

    def test_pages_threads_and_merges(self):
        subs = [msg("om_m", "merge_forward", {}), msg("om_s", upper="om_m")]
        with mock.patch.object(userscan, "_token", return_value="tok"), \
                mock.patch.object(userauth, "scopes_ok", return_value=True), \
                mock.patch.object(userauth, "_ureq", self._ureq()), \
                mock.patch.object(chatpack, "_get_items", lambda token, mid: subs):
            r = chatpack.list_chat(ME, "oc_x", "打包", "odo.chat_pack", "Odo")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["chat_name"], "项目群")
        self.assertEqual([x["message_id"] for x in r["messages"]], ["om_1", "om_m", "om_s", "om_2", "om_3", "om_t1"])
        self.assertEqual(r["messages"][2]["_in_merge"], "om_m")
        self.assertEqual(r["messages"][5]["_in_thread"], "omt_1")


class Resource(unittest.TestCase):
    def body(self, **kw):
        return {"user": ME, "message_id": "om_b", "key": "img_1", "rtype": "image", "name": "图片001.png", **kw}

    def test_forward_downloads_with_root_id(self):
        with mock.patch.object(chatpack, "_get_items", return_value=MERGE), \
                mock.patch.object(chatpack, "_stream", return_value="resp") as st:
            item, resp = chatpack.open_resource(self.body(root="om_root"))
        st.assert_called_once_with(None, "om_root", "img_1", "image")   # 子消息 id 飞书回 234003
        self.assertEqual(item["name"], "图片001.png")

    def test_forward_root_must_be_his(self):
        theirs = [dict(MERGE[0], sender={"id": OTHER})] + MERGE[1:]
        with mock.patch.object(chatpack, "_get_items", return_value=theirs), \
                mock.patch.object(chatpack, "_stream") as st:
            with self.assertRaises(ValueError):
                chatpack.open_resource(self.body(root="om_root"))
        st.assert_not_called()

    def test_key_must_be_in_message(self):
        with mock.patch.object(chatpack, "_get_items", return_value=MERGE), \
                mock.patch.object(chatpack, "_stream") as st:
            with self.assertRaises(ValueError):
                chatpack.open_resource(self.body(root="om_root", key="img_other"))
        st.assert_not_called()

    def test_chat_uses_his_token_and_merge_id(self):
        with mock.patch.object(userscan, "_token", return_value="tok"), \
                mock.patch.object(chatpack, "_get_items", return_value=MERGE) as gi, \
                mock.patch.object(chatpack, "_stream", return_value="resp") as st:
            chatpack.open_resource(self.body(via="om_root"))
        gi.assert_called_once_with("tok", "om_root")
        st.assert_called_once_with("tok", "om_root", "img_1", "image")

    def test_chat_without_token(self):
        with mock.patch.object(userscan, "_token", return_value=None), \
                mock.patch.object(chatpack, "_stream") as st:
            with self.assertRaises(ValueError):
                chatpack.open_resource(self.body())
        st.assert_not_called()


class Build(unittest.TestCase):
    def test_zip_with_missing_listed(self):
        rows = [dict(x, _root="om_root", sender_name="小王") for x in chatpack._leaves(MERGE)]

        def call(body, out):
            if body["op"] == "list":
                return {"status": "done", "source": "forward", "messages": rows, "missing": []}
            if body["key"] == "file_1":
                raise ValueError("飞书没给下载")
            p = os.path.join(out, "tmp-" + body["name"])
            with open(p, "wb") as f:
                f.write(b"png")
            return {"path": p}
        out = tempfile.mkdtemp()
        with mock.patch.object(chatpack, "_call", call):
            r = chatpack.build(ME, "打包", "odo.chat_pack", "Odo", from_ids=["om_root"], out_dir=out)
        self.assertEqual((r["status"], r["messages"], r["files"]), ("done", 3, 1))
        z = zipfile.ZipFile(r["path"])
        names = z.namelist()
        self.assertTrue(any(n.endswith("附件/图片001.png") for n in names))
        manifest = z.read(next(n for n in names if n.endswith("清单.txt"))).decode()
        self.assertIn("缺项", manifest)
        self.assertIn("报价.xlsx", manifest)
        page = z.read(next(n for n in names if n.endswith("聊天记录.html"))).decode()
        self.assertIn("附件/图片001.png", page)
        self.assertEqual(os.listdir(out), [os.path.basename(r["path"])])   # 拼包的目录删掉了

    def test_list_not_done_passthrough(self):
        with mock.patch.object(chatpack, "_call", return_value={"status": "no_auth", "hint": "x"}):
            r = chatpack.build(ME, "r", "f", "i", chat="oc_x", out_dir=tempfile.mkdtemp())
        self.assertEqual(r["status"], "no_auth")


class Run(unittest.TestCase):
    def args(self, **kw):
        d = {"user": ME, "chat": None, "from_ids": ["om_root"], "reason": "r", "flow": "odo.chat_pack", "identity": "i",
             "requested_by": None, "no_send": False, "reply_to": "om_ask"}
        d.update(kw)
        return types.SimpleNamespace(**d)

    def test_sends_only_to_him(self):
        with mock.patch.object(chatpack, "build", return_value={"status": "done", "path": "/x/a.zip"}), \
                mock.patch.object(chatpack.subprocess, "run",
                                  return_value=types.SimpleNamespace(returncode=0, stdout="ok", stderr="")) as run:
            r = chatpack.run(self.args())
        argv = run.call_args[0][0]
        self.assertEqual(argv[argv.index("--to") + 1], ME)
        self.assertEqual(argv[argv.index("--to-type") + 1], "open_id")
        self.assertIn("om_ask", argv)
        self.assertEqual(r["sent"]["code"], 0)

    def test_chat_and_from_exclusive(self):
        with self.assertRaises(ValueError):
            chatpack.run(self.args(chat="oc_x"))
        with self.assertRaises(ValueError):
            chatpack.run(self.args(from_ids=None))


class Policy(unittest.TestCase):
    def test_registered(self):
        self.assertEqual(policy.tool_of(["chat-pack", "--user", ME])[1], "read")
        self.assertIn("chat-pack", hubclient.LOCAL_ONLY)

    def test_only_for_the_person(self):
        self.assertFalse(policy.person_check(["chat-pack", "--user", OTHER], ME)[2])
        self.assertTrue(policy.person_check(["chat-pack", "--user", ME], ME)[2])


class OneMessageImages(unittest.TestCase):
    """msg-image --user：只取点名那一条里的图，不带回正文"""
    KW = dict(reason="看登记", flow="odo.so_reissue", identity="Odo")

    def test_only_keys_of_that_message(self):
        post = msg("om_p", "post", {"content": [[{"tag": "text", "text": "私事"}], [{"tag": "img", "image_key": "k1"}], [{"tag": "img", "image_key": "k2"}]]})
        with mock.patch.object(userscan, "_token", return_value="t"), mock.patch.object(chatpack, "_get_items", return_value=[post]) as g:
            r = chatpack.list_images(ME, "om_p", **self.KW)
        g.assert_called_once_with("t", "om_p")
        self.assertEqual([x["key"] for x in r["images"]], ["k1", "k2"])
        self.assertNotIn("私事", json.dumps(r, ensure_ascii=False))

    def test_recalled_no_auth_and_bad_id(self):
        with mock.patch.object(userscan, "_token", return_value="t"), mock.patch.object(chatpack, "_get_items", return_value=[{**msg("om_p", "image", {"image_key": "k"}), "deleted": True}]):
            self.assertEqual(chatpack.list_images(ME, "om_p", **self.KW)["images"], [])
        with mock.patch.object(userscan, "_token", return_value=None):
            self.assertEqual(chatpack.list_images(ME, "om_p", **self.KW)["status"], "no_auth")
        with self.assertRaises(ValueError):
            chatpack.list_images(ME, "../x", **self.KW)

    def test_download_each(self):
        calls = []

        def call(body, out):
            calls.append(body)
            return {"status": "done", "images": [{"message_id": "om_p", "via": "om_p", "key": "k1"}]} if body["op"] == "images" else {"path": "/x/" + body["name"]}
        with mock.patch.object(chatpack, "_call", call):
            self.assertEqual(chatpack.fetch_images(ME, "om_p", **self.KW), ["/x/k1.png"])
        self.assertEqual([c["op"] for c in calls], ["images", "resource"])
        with self.assertRaises(ValueError):
            chatpack.fetch_images(ME, "om_p", "", "f", "i")


if __name__ == "__main__":
    unittest.main()
