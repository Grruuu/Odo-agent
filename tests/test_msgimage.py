import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest

from odo import msgimage


class MsgImageTest(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(msgimage.image_keys("image", json.dumps({"image_key": "img_a"})), ["img_a"])
        post = {"title": "", "content": [[{"tag": "img", "image_key": "img_b"}], [{"tag": "text", "text": "x"}, {"tag": "img", "image_key": "img_b"}]]}
        self.assertEqual(msgimage.image_keys("post", json.dumps(post)), ["img_b"])
        self.assertEqual(msgimage.image_keys("text", "not json"), [])


class FolderTest(unittest.TestCase):
    """同事发来文件夹「素材图-image」：Codex 看到的不能只有 [folder]，要有名字"""
    CONTENT = {"file_key": "file_v3_x", "file_name": "素材图-image"}

    def test_name_shown(self):
        from odo import pending, userauth
        raw = json.dumps(self.CONTENT)
        self.assertEqual(userauth._text("folder", raw), "[文件夹] 素材图-image")
        self.assertEqual(pending._text("folder", raw), "[文件夹] 素材图-image")
        self.assertEqual(pending._text("folder", "This message was recalled"), "[folder]")

    def _client(self, msg_type, content):
        from unittest import mock
        cl = mock.Mock()
        cl.get_message.return_value = {"msg_type": msg_type, "body": {"content": json.dumps(content)}}
        return cl

    def test_folder_says_what_to_do(self):
        """飞书不给下载文件夹：不去试，直接说怎么重发；不再说「每个不超过 100MB」（大的能分段下）"""
        cl = self._client("folder", self.CONTENT)
        with self.assertRaisesRegex(ValueError, "「素材图-image」是文件夹.*ZIP.*云盘") as e:
            msgimage.download_files("om_x", cl)
        self.assertNotIn("100MB", str(e.exception))
        cl.message_resource.assert_not_called()

    def test_folder_in_post(self):
        """随文字一起发的文件夹：文字里看得到名字；只有文件夹时提示怎么重发，还有文件时文件照下"""
        import tempfile
        from unittest import mock
        from odo import userauth
        folder = {"file_key": "k_d", "file_name": "素材图", "is_folder": True}
        post = {"title": "", "content": [[{"tag": "text", "text": "图在这"}]], "files": [folder]}
        self.assertEqual(userauth._text("post", json.dumps(post)), "图在这\n[文件夹] 素材图")
        with self.assertRaisesRegex(ValueError, "「素材图」是文件夹.*ZIP"):
            msgimage.download_files("om_x", self._client("post", post))
        post["files"].append({"file_key": "k_f", "file_name": "说明.txt"})
        cl = self._client("post", {"zh_cn": post})
        cl.message_resource.return_value = mock.Mock(content=b"hi")
        notes = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(msgimage, "FILE_OUT", d):
            paths = msgimage.download_files("om_x", cl, notes)
            self.assertEqual([os.path.basename(p) for p in paths], ["om_x-说明.txt"])
        self.assertEqual(len(notes), 1)
        self.assertIn("「素材图」是文件夹", notes[0])


class BigFileTest(unittest.TestCase):
    """超过 100MB 的文件分段下载：整份下报 234037，改带 Range 一段一段取"""
    DATA = bytes(range(256)) * 10   # 2560 字节，每段 1000

    def _run(self, part=None, code=234037):
        import tempfile
        from unittest import mock
        from odo.feishu import FeishuError
        self.ranges = []

        def res(mid, key, rtype, byte_range=None):
            if byte_range is None:
                raise FeishuError("下载消息资源", 400, json.dumps({"code": code}))
            self.ranges.append(byte_range)
            if part:
                got = part(byte_range, len(self.ranges))
                if got is not None:
                    return got
            return self.reply(byte_range)
        cl = mock.Mock()
        cl.get_message.return_value = {"msg_type": "file", "body": {"content": json.dumps({"file_key": "k", "file_name": "大包.zip"})}}
        cl.message_resource.side_effect = res
        with tempfile.TemporaryDirectory() as d, mock.patch.object(msgimage, "FILE_OUT", d), mock.patch.object(msgimage, "PART", 1000):
            try:
                path, = msgimage.download_files("om_x", cl)
                with open(path, "rb") as f:
                    return os.path.basename(path), f.read()
            finally:
                self.left = os.listdir(d)

    def reply(self, rng, total=None, cut=0):
        from unittest import mock
        body = self.DATA[rng[0]:rng[1] + 1]
        return mock.Mock(content=body[:len(body) - cut], headers={
            "Content-Range": f"bytes {rng[0]}-{rng[0] + len(body) - 1}/{total or len(self.DATA)}"})

    def test_parts_joined(self):
        self.assertEqual(self._run(), ("om_x-大包.zip", self.DATA))
        self.assertEqual(self.ranges, [(0, 999), (1000, 1999), (2000, 2559)])
        self.assertEqual(self.left, ["om_x-大包.zip"])

    def test_retry_broken_part(self):
        import requests

        def part(rng, n):
            if n == 2:
                raise requests.ConnectionError("断了")
        self.assertEqual(self._run(part)[1], self.DATA)

    def test_no_half_file(self):
        """中途短了、一直断、没按段返回、太大：都报错，不留半截文件"""
        import requests
        from unittest import mock

        def broken(rng, n):
            if n > 1:
                raise requests.ConnectionError("断了")
        cases = [(lambda r, n: self.reply(r, cut=1) if n == 2 else None, ValueError, "对不上"),
                 (broken, requests.ConnectionError, "断了"),
                 (lambda r, n: mock.Mock(content=b"x", headers={}), ValueError, "没按段返回"),
                 (lambda r, n: self.reply(r, total=msgimage.MAX_FILE + 1), ValueError, "太大了")]
        for part, err, msg in cases:
            with self.subTest(msg), self.assertRaisesRegex(err, msg):
                self._run(part)
            self.assertEqual(self.left, [])

    def test_other_errors_not_retried(self):
        from odo.feishu import FeishuError
        with self.assertRaises(FeishuError):
            self._run(code=14048)
        self.assertEqual(self.ranges, [])

    def test_range_header_sent(self):
        from unittest import mock
        from odo.feishu import Client
        cl = Client("a", "b")
        cl._token, cl._expire = "t", 9e12
        cl.session = mock.Mock()
        cl.session.request.return_value = mock.Mock(status_code=206)
        cl.message_resource("om_x", "k", "file", (0, 9))
        self.assertEqual(cl.session.request.call_args.kwargs["headers"], {"Authorization": "Bearer t", "Range": "bytes=0-9"})
        cl.message_resource("om_x", "k", "file")
        self.assertNotIn("Range", cl.session.request.call_args.kwargs["headers"])


class PostImageMarkTest(unittest.TestCase):
    """群里发「截图 + @Odo 帮忙看下 BX…」：图在转文字时不能丢，不然 Codex 不知道有图"""

    def test_post_keeps_image_mark(self):
        from odo.userauth import _text
        post = {"title": "", "content": [[{"tag": "img", "image_key": "img_a"}],
                                         [{"tag": "at", "user_name": "Odo"}, {"tag": "text", "text": " 帮忙看下BX1"}]]}
        self.assertEqual(_text("post", json.dumps(post)), "[图片]\nOdo 帮忙看下BX1")

    def test_image_messages_picked(self):
        from odo import codexreply
        item = {"new": [{"message_id": "om_new", "text": "[图片]\nOdo 帮忙看下"},
                        {"message_id": "om_q", "text": "看这个", "parent_id": "om_old"}],
                "recent": [{"who": "张三", "message_id": "om_old", "text": "[图片]"},
                           {"who": "Odo", "message_id": "om_o", "text": "好的"},
                           {"who": "张三", "message_id": "om_after", "text": "[图片]"},
                           {"who": "张三", "message_id": "om_new", "text": "[图片]\nOdo 帮忙看下"}]}
        # 新来的、引用的那张、Odo 上次说话之后接着贴的；Odo 之前的图不带
        self.assertEqual(codexreply._image_messages(item), ["om_new", "om_old", "om_after"])
        self.assertEqual(codexreply._image_messages({"new": [{"message_id": "om_t", "text": "在吗"}], "recent": []}), [])

    def test_fetch_and_prompt_lines(self):
        from unittest import mock
        from odo import codexreply, msgimage

        def fake(mid):
            if mid == "om_bad":
                raise ValueError("读不到")
            return [f"/tmp/{mid}-1.png", f"/tmp/{mid}-2.png"]
        item = {"new": [{"message_id": "om_a", "text": "[图片]"}, {"message_id": "om_bad", "text": "[图片]"}], "recent": []}
        with mock.patch.object(msgimage, "download", side_effect=fake):
            item["_images"] = codexreply.fetch_images(item)
        self.assertEqual(item["_images"], (["/tmp/om_a-1.png", "/tmp/om_a-2.png"], ["om_bad"]))
        text = "\n".join(codexreply.image_lines(item))
        self.assertIn("2 张", text)
        self.assertIn("以图为准", text)
        self.assertIn("msg-image", text)
        self.assertIn("om_bad", text)
        self.assertEqual(codexreply.image_lines({}), [])

    def test_turn_input_carries_images(self):
        from unittest import mock
        from odo import codexapp
        sent = {}

        class Conn:
            def request(self, method, params, deadline, on_event=None):
                if method == "turn/start":
                    sent.update(params)
                    raise RuntimeError("stop")
                return {"thread": {"id": "t1"}}

            def send(self, msg):
                pass

            def close(self):
                pass

        with mock.patch.object(codexapp, "connect", return_value=Conn()):
            try:
                codexapp.run_turn("hi", "codex", {}, "/tmp", images=["/tmp/a.png"])
            except Exception:
                pass
        self.assertEqual(sent["input"], [{"type": "text", "text": "hi"}, {"type": "localImage", "path": "/tmp/a.png"}])


class BinForwardTest(unittest.TestCase):
    def test_image_bytes_round_trip(self):
        """send-image 经 /hub/cli 转到服务端：图片按二进制带过去、原样写回"""
        import os
        import tempfile
        from odo import hubclient
        data = bytes(range(256))
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(data)
        body = hubclient.build_payload(["send-image", "--to", "oc_x", "--image", f.name, "--flow", "t"])
        self.assertTrue(body["files"]["@@odo-file-0"].startswith(hubclient.BIN_MARK))
        body2 = hubclient.build_payload(["send-image", "--to", "oc_x", f"--image={f.name}", "--flow", "t"])
        self.assertEqual(body["files"]["@@odo-file-0"], body2["files"]["@@odo-file-0"])
        os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
