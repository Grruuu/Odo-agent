"""超过飞书消息单文件上限（30MB）的文件：传到 Odo 自己的云盘，只给收件人开查看权限，再把链接发给他。

send-file 自动走这里，用法不变。上传在本机分片做，不经 odo-hub（容器内存 512MB，整个文件读进去会撑爆）；
开权限和发链接在服务那边，照样过防重复、复核、转交这些拦截，拦下来的不会开权限。
"""
import json
import os
import zlib
from concurrent.futures import ThreadPoolExecutor

from .feishu import FeishuError, client

IM_LIMIT = 30 * 1024 * 1024
ONE_SHOT = 20 * 1024 * 1024   # 云盘一次传完的上限，再大要分片
MEMBER_TYPE = {"open_id": "openid", "union_id": "unionid", "user_id": "userid", "email": "email"}


def is_big(path):
    return os.path.isfile(path) and os.path.getsize(path) > IM_LIMIT


def human(n):
    return f"{n / 1024 / 1024:.1f}MB"


def _root(cl):
    return cl.request("GET", "/drive/explorer/v2/root_folder/meta", "看 Odo 云盘根目录")["token"]


def upload(path, name=None, parent=None):
    """分片传到 Odo 云盘（默认根目录），返回文件 token；这时只有 Odo 自己看得到"""
    cl, size = client(), os.path.getsize(path)
    name = name or os.path.basename(path)
    root = parent or _root(cl)
    p = cl.request("POST", "/drive/v1/files/upload_prepare", "准备上传到云盘",
                   json={"file_name": name, "parent_type": "explorer", "parent_node": root, "size": size})
    block, sent = int(p["block_size"]), 0
    with open(path, "rb") as f:
        for seq in range(int(p["block_num"])):
            part = f.read(block)
            cl.request("POST", "/drive/v1/files/upload_part", "上传到云盘", timeout=180,
                       data={"upload_id": p["upload_id"], "seq": str(seq), "size": str(len(part)),
                             "checksum": str(zlib.adler32(part) & 0xFFFFFFFF)},
                       files={"file": (name, part)})
            sent += len(part)
    if sent != size:
        raise FeishuError("上传到云盘", msg=f"只传了 {sent} / {size} 字节")
    return cl.request("POST", "/drive/v1/files/upload_finish", "完成上传",
                      json={"upload_id": p["upload_id"], "block_num": int(p["block_num"])})["file_token"]


def upload_folder(files, title):
    """[(相对路径, 本机路径)] 照原来的目录结构传进一个新建的云盘文件夹，返回文件夹 token；没传完整就报错，不发半个文件夹（multifile.py）。
    夹子里的文件默认「公司内拿到链接就能看」，逐个关掉，只留文件夹上单独开的权限"""
    empty = [rel for rel, path in files if not os.path.getsize(path)]
    if empty:
        raise FeishuError("上传到云盘", msg=f"{empty[0]} 是空文件")
    cl = client()

    def make(name, parent):
        return cl.request("POST", "/drive/v1/files/create_folder", "建云盘文件夹", json={"name": name, "folder_token": parent})["token"]
    dirs = {"": make(title, _root(cl))}
    for rel, _ in files:
        cur = ""
        for part in os.path.dirname(rel).split(os.sep) if os.path.dirname(rel) else []:
            up, cur = cur, os.path.join(cur, part)
            if cur not in dirs:
                dirs[cur] = make(part, dirs[up])

    def put(item):
        rel, path = item
        (d, name), size = os.path.split(rel), os.path.getsize(path)
        if size > ONE_SHOT:
            token = upload(path, name, dirs[d])
        else:
            with open(path, "rb") as f:
                token = cl.request("POST", "/drive/v1/files/upload_all", "上传到云盘", timeout=180,
                                   data={"file_name": name, "parent_type": "explorer", "parent_node": dirs[d], "size": str(size)},
                                   files={"file": (name, f)})["file_token"]
        _lock(token)
    with ThreadPoolExecutor(3) as pool:   # 飞书上传每秒最多 5 次
        list(pool.map(put, files))
    return dirs[""]


def prepare(argv):
    """本机转发前：send-file 的文件超过上限就先传云盘，换成 --drive-token"""
    if not argv or argv[0] != "send-file":
        return argv
    out, path, name, i = [argv[0]], None, None, 1
    while i < len(argv):
        opt, eq, val = argv[i].partition("=")
        if opt in ("--attach", "--name", "--attach-name"):
            if not eq:
                i += 1
                val = argv[i] if i < len(argv) else ""
            if opt == "--attach":
                path = os.path.expanduser(val)
            elif opt == "--name" or not name:
                name = val
        else:
            out.append(argv[i])
        i += 1
    if not path or not is_big(path):
        return argv
    name = name or os.path.basename(path)
    return [*out, "--drive-token", upload(path, name), "--name", name, "--drive-size", str(os.path.getsize(path))]


def _member(to, to_type):
    """收件人 → 云盘协作者：单聊是对方本人，群聊是这个群"""
    if to_type != "chat_id":
        return {"member_type": MEMBER_TYPE[to_type], "member_id": to, "type": "user"}
    from . import store
    row = store.db().execute("SELECT chat_mode, peer_open_id FROM chats WHERE chat_id=?", (to,)).fetchone()
    if row and row["peer_open_id"]:
        return {"member_type": "openid", "member_id": row["peer_open_id"], "type": "user"}
    if client().chat_info(to).get("chat_mode") != "p2p":
        return {"member_type": "openchat", "member_id": to, "type": "chat"}
    raise ValueError("查不到这个单聊对方是谁，没法给他开查看权限：改用 --to-type open_id 发")


def _meta(token, kind="file"):
    d = client().request("POST", "/drive/v1/metas/batch_query", "看云盘文件",
                         json={"request_docs": [{"doc_token": token, "doc_type": kind}], "with_url": True})
    m = (d.get("metas") or [None])[0]
    if not m or not m.get("url"):
        raise FeishuError("看云盘文件", msg="找不到这个文件")
    return m


def _lock(token, kind="file"):
    """关掉链接分享和对外分享，读回确认：只有单独开了权限的人能看。
    文件夹飞书不给改这项（99992402），新建出来就是关着的，只读回确认"""
    path, params = f"/drive/v2/permissions/{token}/public", {"type": kind}
    if kind != "folder":
        client().request("PATCH", path, "关掉链接分享", params=params,
                         json={"external_access_entity": "closed", "link_share_entity": "closed"})
    got = client().request("GET", path, "看分享设置", params=params).get("permission_public") or {}
    if got.get("link_share_entity") != "closed":
        raise FeishuError("关掉链接分享", msg=f"没关上：{got.get('link_share_entity')}")


def send(a):
    """给收件人开查看权限、发链接；没发出去就把权限收回"""
    from . import send as sender
    token, kind = a.drive_token, getattr(a, "drive_type", None) or "file"
    meta, member = _meta(token, kind), _member(a.to, a.to_type)
    name = a.name or meta.get("title") or "文件"
    if meta.get("title") and a.name and meta["title"] != a.name:
        raise ValueError("云盘文件和要发的文件名对不上，没发")
    _lock(token, kind)
    client().request("POST", f"/drive/v1/permissions/{token}/members", "给收件人开查看权限",
                     params={"type": kind, "need_notification": "false"}, json={**member, "perm": "view"})
    size = f"（{human(int(a.drive_size))}）" if a.drive_size else ""
    if getattr(a, "drive_count", None):
        size = f"（{a.drive_count} 个文件）"
    content = {"zh_cn": {"title": "", "content": [[{"tag": "a", "text": name, "href": meta["url"]},
                                                   {"tag": "text", "text": size}]]}}
    try:
        return sender.send_message(a.to, "post", json.dumps(content, ensure_ascii=False), None, a.flow, a.to_type, a.uuid, a.reply_to)
    except (ValueError, FeishuError):   # 明确没发出去才收回；超时这类说不准的不收，免得对方拿到打不开的链接
        try:
            client().request("DELETE", f"/drive/v1/permissions/{token}/members/{member['member_id']}", "收回查看权限",
                             params={"type": kind, "member_type": member["member_type"]})
        except Exception:
            pass
        raise
