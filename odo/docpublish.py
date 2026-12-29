"""把 Markdown 发布成飞书云文档（Odo 应用身份建），只给指定的人看，例如每天自动出的一份报告。

- 不给 --doc：新建一篇；给了：清空原文重写，链接不变（同一天第二次出报告用）。
- 每次都把链接分享关掉、只留 share_to 一个协作者（可管理），里面可能有内部数字，不开组织内可读。
- Markdown 用开放平台的 blocks/convert 转成块，再按顶层块分批写进去（一次最多 1000 块）。
"""
from __future__ import annotations

import os
import re
import time

from .config import FEISHU_DOMAIN as DOMAIN
from .feishu import FeishuError, client

BATCH = 400           # 每次写多少个块（接口上限 1000，表格单元格也算块，留余量）
CHUNK = 20000         # 一次转换多少字的 Markdown；按标题切开，不切断表格


def _chunks(md: str) -> list[str]:
    """按二、三级标题切成不超过 CHUNK 的段，标题和后面的表格在同一段。"""
    parts, cur = [], ""
    for sec in re.split(r"(?m)^(?=#{2,3} )", md):
        if cur and len(cur) + len(sec) > CHUNK:
            parts.append(cur)
            cur = ""
        cur += sec
    if cur.strip():
        parts.append(cur)
    return parts


def _clean(block: dict) -> dict:
    """convert 给出的块里有只读字段，写回去会报错。"""
    b = dict(block)
    if "table" in b:
        t = dict(b["table"])
        prop = dict(t.get("property") or {})
        prop.pop("merge_info", None)
        t["property"] = prop
        b["table"] = t
    return b


def _lock(c, doc: str, share_to: str) -> None:
    c.request("PATCH", f"/drive/v1/permissions/{doc}/public", "关掉链接分享", params={"type": "docx"},
              json={"external_access": False, "security_entity": "only_full_access", "comment_entity": "anyone_can_view",
                    "share_entity": "only_full_access", "link_share_entity": "closed", "invite_external": False})
    try:
        c.request("POST", f"/drive/v1/permissions/{doc}/members", "给本人加权限",
                  params={"type": "docx", "need_notification": "false"},
                  json={"member_type": "openid", "member_id": share_to, "perm": "full_access"})
    except FeishuError as e:
        if "exist" not in str(e).lower() and "1063" not in str(e):     # 已经是协作者就算好了
            raise


def _clear(c, doc: str) -> None:
    while True:
        kids = c.request("GET", f"/docx/v1/documents/{doc}/blocks/{doc}/children", "读原文",
                         params={"page_size": 500}).get("items") or []
        if not kids:
            return
        c.request("DELETE", f"/docx/v1/documents/{doc}/blocks/{doc}/children/batch_delete", "清空原文",
                  json={"start_index": 0, "end_index": len(kids)})
        time.sleep(0.4)


def _write(c, doc: str, md: str) -> int:
    n = 0
    for part in _chunks(md):
        conv = c.request("POST", "/docx/v1/documents/blocks/convert", "转换 Markdown",
                         json={"content_type": "markdown", "content": part})
        blocks = {b["block_id"]: _clean(b) for b in conv.get("blocks") or []}
        tops = conv.get("first_level_block_ids") or []

        def tree(bid):                   # 一个顶层块连同它的全部子块
            out, stack = [], [bid]
            while stack:
                x = stack.pop()
                out.append(blocks[x])
                stack.extend(reversed(blocks[x].get("children") or []))
            return out

        group, ids = [], []
        for top in tops:
            sub = tree(top)
            if group and len(group) + len(sub) > BATCH:
                c.request("POST", f"/docx/v1/documents/{doc}/blocks/{doc}/descendant", "写入正文",
                          params={"document_revision_id": -1}, json={"index": -1, "children_id": ids, "descendants": group})
                n += len(group)
                group, ids = [], []
                time.sleep(0.4)
            group += sub
            ids.append(top)
        if group:
            c.request("POST", f"/docx/v1/documents/{doc}/blocks/{doc}/descendant", "写入正文",
                      params={"document_revision_id": -1}, json={"index": -1, "children_id": ids, "descendants": group})
            n += len(group)
            time.sleep(0.4)
    return n


def publish(title: str, markdown: str, doc: str | None = None, share_to: str | None = None) -> dict:
    share_to = (share_to or os.environ.get("FEISHU_OWNER_OPEN_ID") or "").strip()
    if not share_to:
        raise ValueError("缺 --share-to（也没配 FEISHU_OWNER_OPEN_ID）")
    c = client()
    if doc:
        try:
            c.request("GET", f"/docx/v1/documents/{doc}", "读文档")
        except FeishuError:
            doc = None                   # 原文档被删了：新建一篇
    created = doc is None
    if created:
        doc = c.request("POST", "/docx/v1/documents", "建文档", json={"title": title})["document"]["document_id"]
    _lock(c, doc, share_to)              # 先锁再写，写到一半出错也不会是公开的
    if not created:
        _clear(c, doc)
    n = _write(c, doc, markdown)
    return {"document_id": doc, "url": f"{DOMAIN}/docx/{doc}", "created": created, "blocks": n}
