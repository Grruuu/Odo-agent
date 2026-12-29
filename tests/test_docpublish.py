"""Markdown 发成飞书云文档：先锁权限再写、原地重写链接不变。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import unittest
from unittest import mock

from odo import docpublish


class FakeClient:
    def __init__(self, existing=False):
        self.calls, self.existing, self.kids = [], existing, 3

    def request(self, method, path, step, **kw):
        self.calls.append((method, path, kw.get("json"), kw.get("params")))
        if method == "GET" and path.startswith("/docx/v1/documents/") and path.count("/") == 4:
            if not self.existing:
                raise docpublish.FeishuError(step, 1770002, "not found")
            return {}
        if path == "/docx/v1/documents":
            return {"document": {"document_id": "D1"}}
        if path.endswith("/children") and method == "GET":
            n, self.kids = self.kids, 0
            return {"items": [{}] * n}
        if path.endswith("/blocks/convert"):
            return {"first_level_block_ids": ["h", "t"],
                    "blocks": [{"block_id": "h", "block_type": 3},
                               {"block_id": "t", "block_type": 31, "children": ["c"],
                                "table": {"property": {"row_size": 1, "merge_info": [{}]}}},
                               {"block_id": "c", "block_type": 32}]}
        return {}


class DocPublishTest(unittest.TestCase):
    def test_new_doc_locked_before_writing(self):
        fake = FakeClient()
        with mock.patch.object(docpublish, "client", lambda: fake):
            r = docpublish.publish("标题", "## 一\n\n| a |\n|---|\n| 1 |\n", share_to="ou_me")
        assert r == {"document_id": "D1", "url": "https://feishu.cn/docx/D1", "created": True, "blocks": 3}
        paths = [p for _, p, _, _ in fake.calls]
        assert paths.index("/drive/v1/permissions/D1/public") < paths.index("/docx/v1/documents/D1/blocks/D1/descendant")
        public = next(j for m, p, j, _ in fake.calls if p.endswith("/public"))
        assert public["link_share_entity"] == "closed" and public["external_access"] is False
        member = next(j for m, p, j, _ in fake.calls if p.endswith("/members"))
        assert member == {"member_type": "openid", "member_id": "ou_me", "perm": "full_access"}
        written = next(j for m, p, j, _ in fake.calls if p.endswith("/descendant"))
        assert written["children_id"] == ["h", "t"] and "merge_info" not in written["descendants"][1]["table"]["property"]


    def test_existing_doc_is_cleared_and_kept(self):
        fake = FakeClient(existing=True)
        with mock.patch.object(docpublish, "client", lambda: fake):
            r = docpublish.publish("标题", "正文", doc="OLD", share_to="ou_me")
        assert r["document_id"] == "OLD" and not r["created"]
        assert not any(p == "/docx/v1/documents" for _, p, _, _ in fake.calls)
        assert any(p.endswith("/children/batch_delete") for _, p, _, _ in fake.calls)


    def test_chunks_keep_sections_whole(self):
        md = "# 总\n" + "".join(f"## 节{i}\n" + "x" * 9000 + "\n" for i in range(5))
        parts = docpublish._chunks(md)
        assert "".join(parts) == md and all(p.startswith(("# 总", "## ")) for p in parts) and len(parts) == 3


if __name__ == "__main__":
    unittest.main()
