"""把私聊 / 群聊里某条消息带的图片下载到本机（主人 11-25：他发截图给 Odo 说「以这个位置的信息为准」，
Codex 只看到文字，看不到图）。只在本机跑：Codex 拿到本地路径后自己打开看。

    python3 -m odo msg-image om_xxx      → 每张图一行本地路径
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "images")
KEY_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def image_keys(msg_type, content):
    """消息里的图片 key：image 消息一张；post（图文）里每个 img"""
    try:
        c = json.loads(content or "{}")
    except ValueError:
        return []
    if msg_type == "image":
        return [c["image_key"]] if c.get("image_key") else []
    keys = []

    def walk(x):
        if isinstance(x, dict):
            if x.get("tag") == "img" and x.get("image_key"):
                keys.append(x["image_key"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(c)
    return list(dict.fromkeys(keys))


def download(message_id, client=None):
    if not KEY_RE.match(message_id or ""):
        raise ValueError("消息 id 不对")
    from .feishu import client as _client
    cl = client or _client()
    m = cl.get_message(message_id)
    if not m:
        raise ValueError(f"读不到消息 {message_id}")
    if m.get("msg_type") == "merge_forward":   # 转来的聊天里的图；下载时飞书只认合并转发这一条的 id
        keys = list(dict.fromkeys(k for x in cl.message_items(message_id)
                                  for k in image_keys(x.get("msg_type"), (x.get("body") or {}).get("content"))))
    else:
        keys = image_keys(m.get("msg_type"), (m.get("body") or {}).get("content"))
    os.makedirs(OUT, exist_ok=True)
    paths = []
    for k in keys:
        if not KEY_RE.match(k):
            continue
        r = cl.message_resource(message_id, k, "image")
        path = os.path.join(OUT, k + EXT.get((r.headers.get("Content-Type") or "").split(";")[0], ".png"))
        with open(path, "wb") as f:
            f.write(r.content)
        paths.append(path)
    return paths


# ---- 文件（运营把 TikTok 后台导出的订单明细发给 Odo，Codex 要拿到原文件）----
FILE_OUT = os.path.join(ROOT, "data", "files")


def file_items(msg_type, content):
    """消息里的文件：file 消息一个（file_key + file_name）；post（图文）里 files 每个附件一个（几份文件随文字一起发，
    飞书放在 content.files 里），里面的文件夹看 post_folders"""
    try:
        c = json.loads(content or "{}")
    except ValueError:
        return []
    if msg_type in ("file", "media", "folder") and c.get("file_key"):
        return [(c["file_key"], c.get("file_name") or c["file_key"])]
    if msg_type == "post":
        return [(f["file_key"], f.get("file_name") or f["file_key"]) for f in post_files(c)]
    return []


def _post_attached(c):
    if not isinstance(c, dict):
        return []
    if "files" not in c and "content" not in c and "title" not in c:  # 多语言包了一层
        c = next((v for v in c.values() if isinstance(v, dict)), {})
    return [f for f in c.get("files") or [] if isinstance(f, dict) and f.get("file_key")]


def post_files(c):
    """图文消息内容里带的附件（dict 列表，有 file_key、不是文件夹的）"""
    return [f for f in _post_attached(c) if not f.get("is_folder")]


def post_folders(c):
    """图文消息里夹带的文件夹的名字（以前直接跳过，Codex 不知道对方发了文件夹）"""
    return [f.get("file_name") or f["file_key"] for f in _post_attached(c) if f.get("is_folder")]


def safe_name(name):
    name = os.path.basename(name or "").strip()
    name = re.sub(r"[^\w.\-（）() 一-鿿]+", "_", name)
    return name[:120] or "file"


def folder_note(names):
    """文件夹飞书不给下载（官方文档写明，实测也下不了），说清接下来怎么办"""
    return ("、".join(f"「{n}」" for n in names)
            + "是文件夹，飞书不给下载里面的文件。请对方打成 ZIP 再发，或者传到飞书云盘发链接")


PART = 16 * 1048576        # 分段下载每段多大（飞书一段最多 32MB）
PART_TRIES = 3             # 一段断了重试几次
MAX_FILE = 2 * 1024 ** 3   # 再大就不往本机下了


def _part(cl, message_id, key, start, end):
    import requests
    for n in range(PART_TRIES):
        try:
            return cl.message_resource(message_id, key, "file", (start, end))
        except requests.RequestException:
            if n == PART_TRIES - 1:
                raise


def _download_parts(cl, message_id, key, name, path, limit=None):
    """超过 100MB 的文件分段下：边下边写 .part，每段核对位置和长度，总大小对上了才改成正式文件名"""
    tmp, pos, total = path + ".part", 0, None
    try:
        with open(tmp, "wb") as f:
            while total is None or pos < total:
                end = pos + PART - 1 if total is None else min(pos + PART, total) - 1
                r = _part(cl, message_id, key, pos, end)
                m = re.match(r"^bytes (\d+)-(\d+)/(\d+)$", r.headers.get("Content-Range") or "")
                if not m:
                    raise ValueError(f"「{name}」分段下载没成：飞书没按段返回")
                first, last, size = map(int, m.groups())
                if first != pos or len(r.content) != last - first + 1 or size != (total or size):
                    raise ValueError(f"「{name}」分段下载没成：第 {pos} 字节起这一段对不上")
                total = size
                if total > (limit or MAX_FILE):
                    raise ValueError(f"「{name}」有 {total / 1024 ** 3:.1f}GB，太大了没下。请对方分成几个小一点的再发")
                f.write(r.content)
                pos = last + 1
        if os.path.getsize(tmp) != total:
            raise ValueError(f"「{name}」分段下载没成：下到的大小跟原文件对不上")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def download_files(message_id, client=None, notes=None):
    """下到 data/files/<消息id>-<原文件名>（不进 git），返回本地路径。
    图文里文件和文件夹都有时，文件照下，文件夹怎么办写进 notes（给了列表才写）"""
    if not KEY_RE.match(message_id or ""):
        raise ValueError("消息 id 不对")
    from .feishu import FeishuError, client as _client
    cl = client or _client()
    m = cl.get_message(message_id)
    if not m:
        raise ValueError(f"读不到消息 {message_id}")
    mtype, content = m.get("msg_type"), (m.get("body") or {}).get("content")
    if mtype == "merge_forward":
        items = [f for x in cl.message_items(message_id) if x.get("msg_type") != "folder"
                 for f in file_items(x.get("msg_type"), (x.get("body") or {}).get("content"))]
        if not items:
            raise ValueError("转来的聊天里没有能下载的文件；图片用 msg-image")
    else:
        items = file_items(mtype, content)
    if mtype == "folder":
        raise ValueError(folder_note([n for _, n in items] or ["这条消息"]))
    folders = []
    if mtype == "post":
        try:
            folders = post_folders(json.loads(content or "{}"))
        except ValueError:
            pass
    if not items:
        if folders:
            raise ValueError(folder_note(folders))
        if mtype == "post":
            raise ValueError("这条图文消息里没有附件；图片用 msg-image")
        raise ValueError(f"这条消息不是文件（{mtype}）；图片用 msg-image")
    if folders and notes is not None:
        notes.append(folder_note(folders))
    os.makedirs(FILE_OUT, exist_ok=True)
    paths = []
    for key, name in items:
        if not KEY_RE.match(key):
            continue
        path = os.path.join(FILE_OUT, f"{message_id}-{safe_name(name)}")
        if path in paths:  # 同一条里两个同名附件，别互相覆盖
            stem, ext = os.path.splitext(path)
            path = f"{stem}-{key[-8:]}{ext}"
        try:
            r = cl.message_resource(message_id, key, "file")
        except FeishuError as e:
            if "234037" not in str(e):   # 234037：超过 100MB，整份下不了
                raise
            _download_parts(cl, message_id, key, name, path)
        else:
            with open(path, "wb") as f:
                f.write(r.content)
        paths.append(path)
    return paths
