"""把一段飞书聊天连同原图、原文件打成一个压缩包，只发给本人。

    # 本人把聊天合并转发给 Odo（连同单独发来的原图、文件）：Odo 用机器人身份读这几条，不读原会话
    python3 -m odo chat-pack --user ou_xxx --from om_… [--from om_…] --reason … --flow … --identity …
    # 本人授权过聊天的：以他本人身份直接导出整个会话
    python3 -m odo chat-pack --user ou_xxx --chat oc_… --reason … --flow … --identity …

两条路：
- `--from`：只认他本人发的消息（合并转发会逐层展开），机器人读的是他发给 Odo 的东西，不碰原会话。
- `--chat`：用他本人的授权，先确认他在这个会话里，再从头翻到尾（话题里的回复、会话里的合并转发也展开），
  附件也用他的授权下；没授权聊天就返回 `no_auth`，**不发授权卡**（拒绝过聊天授权的人只走 `--from`）。
两条路都不换机器人、后台存档或别人的身份去读目标会话。

包里是「聊天记录.html」「附件/」「清单.txt」，下不下来的每一项写进清单的「缺项」。打好后用 send-file 只发给
--user 本人（--to-type open_id），超过 30MB 走 bigfile：传 Odo 云盘、只给他开查看权限。

令牌留在服务端：读消息、下附件都经 /hub/chat-pack，附件边收边传给本机；本机拼包、发文件。
查询记录（user_queries）只记会话和条数，不存聊天原文。
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone

from . import botconfig, docmedia, msgimage, store, userauth
from .config import BASE, USER_SCOPES
from .feishu import FeishuError, client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "files", "chatpack")
ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
FIELDS = ("op", "user", "chat", "from", "root", "via", "message_id", "key", "rtype", "name", "reason", "flow", "identity",
          "requested_by")
MAX_MESSAGES = 20000   # 一个会话最多翻这么多条，再多写进缺项
MAX_FROM = 50
BJ = timezone(timedelta(hours=8))
CHAT_SCOPES = " ".join(s for s in USER_SCOPES.split() if s.startswith("im:"))   # 只看读聊天要的那几项
LIST_TIMEOUT = 900   # 大会话从头翻到尾要几分钟


# ---------------- 超过 100MB 的附件分段下 ----------------
PART = 16 * 1048576          # 飞书一段最多 32MB


def _headers(token, **kw):
    return {**({"Authorization": f"Bearer {token}"} if token else client().headers()), **kw}


def _range(token, mid, key, start, end):
    r = client().session.get(f"{BASE}/im/v1/messages/{mid}/resources/{key}", params={"type": "file"}, timeout=(20, 120),
                             headers=_headers(token, Range=f"bytes={start}-{end}"))
    m = re.match(r"^bytes (\d+)-(\d+)/(\d+)$", r.headers.get("Content-Range") or "")
    if r.status_code != 206 or not m:
        raise FeishuError("分段下载消息附件", r.status_code, "飞书没按段返回")
    first, last, total = map(int, m.groups())
    if first != start or len(r.content) != last - first + 1:
        raise FeishuError("分段下载消息附件", r.status_code, f"第 {start} 字节起这一段对不上")
    return r.content, total


def size_of(token, mid, key):
    """只要第 1 个字节，总大小在 Content-Range 里"""
    return _range(token, mid, key, 0, 0)[1]


class Parts:
    """超过 100MB 的消息附件，飞书不给整份下，分段接起来；长得像 requests 的响应，好接进原来的下载通道"""

    def __init__(self, token, mid, key):
        self.args = (token, mid, key)
        self.total = size_of(*self.args)

    def iter_content(self, chunk=None):
        pos = 0
        while pos < self.total:
            data, total = _range(*self.args, pos, min(pos + PART, self.total) - 1)
            if total != self.total:
                raise FeishuError("分段下载消息附件", 0, "下到一半文件变了")
            pos += len(data)
            yield data

    def close(self):
        pass


# ---------------- 读消息（服务那边） ----------------
def _get_items(token, mid):
    """一条消息；合并转发会带上它里面的每一条（upper_message_id 指向上一层）。token=None 用机器人身份"""
    path = f"/im/v1/messages/{mid}"
    params = {"card_msg_content_type": "user_card_content"}
    if token:
        return userauth._ureq(token, "GET", path, "以本人身份读消息", params=params).get("items") or []
    return client().get(path, "读取消息", **params).get("items") or []


def _leaves(items):
    """合并转发展开后的消息：去掉合并转发那一层本身（里面的子消息已经都在 items 里）"""
    if not items:
        return []
    if len(items) == 1 or items[0].get("msg_type") != "merge_forward":
        return items[:1]
    return [x for x in items[1:] if x.get("msg_type") != "merge_forward"]


def _sender(x):
    return (x.get("sender") or {}).get("id") or ""


def _log(open_id, filters, reason, flow, identity, requested_by):
    cur = store.db().execute(
        """INSERT INTO user_queries(open_id, query, filters, reason, flow, requested_by, identity, status, created_at)
           VALUES(?, '', ?, ?, ?, ?, ?, 'running', ?)""",
        (open_id, json.dumps({"kind": "chat_pack", **filters}, ensure_ascii=False), reason, flow, requested_by, identity,
         store.now()))
    store.db().commit()
    return cur.lastrowid


def _named(rows):
    names = {}
    for x in rows:
        sid = _sender(x)
        if sid not in names:
            try:
                names[sid] = userauth._who(sid) or sid
            except Exception:
                names[sid] = sid
        x["sender_name"] = names[sid]
    return rows


def list_forward(open_id, mids, reason, flow, identity, requested_by=None):
    """他发给 Odo 的几条（合并转发 / 图片 / 文件 / 文字），机器人身份读。不是他本人发的不收"""
    mids = list(dict.fromkeys(m.strip() for m in mids or [] if m and m.strip()))[:MAX_FROM]
    if not mids or not all(ID_RE.match(m) for m in mids):
        raise ValueError("要给 --from om_…（他发给 Odo 的合并转发、图片或文件）")
    qid = _log(open_id, {"from": len(mids)}, reason, flow, identity, requested_by)
    rows, missing = [], []
    for mid in mids:
        try:
            items = _get_items(None, mid)
        except FeishuError as e:
            missing.append({"what": f"消息 {mid}", "why": str(e)[:160]})
            continue
        if not items:
            missing.append({"what": f"消息 {mid}", "why": "读不到（撤回了或不在 Odo 的会话里）"})
            continue
        if _sender(items[0]) != open_id:
            missing.append({"what": f"消息 {mid}", "why": "不是他本人发给 Odo 的，没收进包"})
            continue
        for x in _leaves(items):
            x["_root"] = mid
            rows.append(x)
    userauth._finish(qid, status="done", result_count=len(rows), result=json.dumps({"messages": len(rows)}), error=None)
    return {"id": qid, "status": "done", "source": "forward", "messages": _named(rows), "missing": missing}


def _page(token, container_type, container_id, limit, step):
    out, params = [], {"container_id_type": container_type, "container_id": container_id, "sort_type": "ByCreateTimeAsc",
                       "page_size": 50, "card_msg_content_type": "user_card_content"}
    while len(out) < limit:
        d = userauth._ureq(token, "GET", "/im/v1/messages", step, params=params, timeout=30)
        out += d.get("items") or []
        if not d.get("has_more") or not d.get("page_token"):
            return out, False
        params["page_token"] = d["page_token"]
    return out[:limit], True


def list_chat(open_id, chat_id, reason, flow, identity, requested_by=None):
    """以本人身份把整个会话翻完。没授权就返回 no_auth，不发授权卡"""
    if not chat_id or not chat_id.startswith("oc_") or not ID_RE.match(chat_id):
        raise ValueError("--chat 要给会话的 oc_…")
    qid = _log(open_id, {"chat": chat_id}, reason, flow, identity, requested_by)
    from .userscan import _token
    token = _token(open_id)
    if not token or not userauth.scopes_ok(open_id, CHAT_SCOPES):
        userauth._finish(qid, status="failed", error="没有聊天授权")
        return {"id": qid, "status": "no_auth",
                "hint": "他没授权 Odo 读聊天（或授权过期）。不发授权卡：请他把这段聊天合并转发给 Odo，原图、文件一起发来，再用 --from"}
    try:
        # 以本人身份列消息，飞书只给他在里面的会话（查成员要另一项授权，不为它让人再授权）
        try:
            rows, cut = _page(token, "chat", chat_id, MAX_MESSAGES, "以本人身份翻会话")
        except FeishuError as e:
            if e.code in userauth.TOKEN_INVALID:
                raise
            userauth._finish(qid, status="failed", error=str(e))
            return {"id": qid, "status": "failed", "error": f"以他的身份读不到这个会话（多半他不在里面）：{e}"}
        missing = []
        if cut:
            missing.append({"what": "更晚的消息", "why": f"超过 {MAX_MESSAGES} 条，只导出了最早的 {MAX_MESSAGES} 条"})
        seen = {x.get("message_id") for x in rows}
        out = []
        threads = []
        for x in rows:
            if x.get("msg_type") == "merge_forward":
                try:
                    subs = _leaves(_get_items(token, x["message_id"]))
                except FeishuError as e:
                    missing.append({"what": f"合并转发 {x['message_id']}", "why": str(e)[:160]})
                    subs = []
                out.append(x)
                for s in subs:
                    s["_in_merge"] = x["message_id"]
                    out.append(s)
            else:
                out.append(x)
            if x.get("thread_id") and x["thread_id"] not in threads:
                threads.append(x["thread_id"])
        for tid in threads:   # 按会话列不返回话题里的回复
            try:
                trs, tcut = _page(token, "thread", tid, MAX_MESSAGES, "以本人身份读话题")
            except FeishuError as e:
                missing.append({"what": f"话题 {tid} 里的回复", "why": str(e)[:160]})
                continue
            if tcut:
                missing.append({"what": f"话题 {tid} 里更晚的回复", "why": f"超过 {MAX_MESSAGES} 条"})
            for t in trs:
                if t.get("message_id") not in seen:
                    seen.add(t.get("message_id"))
                    t["_in_thread"] = tid
                    out.append(t)
    except FeishuError as e:
        if e.code in userauth.TOKEN_INVALID:
            userauth.drop_token(open_id)
        userauth._finish(qid, status="failed", error=str(e))
        return {"id": qid, "status": "failed", "error": str(e)}
    name = ""
    try:
        name = userauth._ureq(token, "GET", f"/im/v1/chats/{chat_id}", "读会话名").get("name") or ""
    except FeishuError:
        pass
    userauth._finish(qid, status="done", result_count=len(out), result=json.dumps({"messages": len(out)}), error=None)
    return {"id": qid, "status": "done", "source": "chat", "chat_name": name, "messages": _named(out), "missing": missing}


# ---------------- 附件（服务那边：核对后边收边传） ----------------
def resources(x):
    """一条消息里要下的东西：[(key, 类型, 文件名)]"""
    t, c = x.get("msg_type"), (x.get("body") or {}).get("content")
    out = [(k, "image", k + ".png") for k in msgimage.image_keys(t, c)]
    out += [(k, "file", n) for k, n in msgimage.file_items(t, c)]
    if t == "audio":
        try:
            k = json.loads(c or "{}").get("file_key")
        except ValueError:
            k = None
        if k:
            out.append((k, "file", k + ".opus"))
    return out


def _has_key(items, mid, key):
    for x in items:
        if x.get("message_id") == mid and any(k == key for k, _, _ in resources(x)):
            return True
    return False


def _stream(token, mid, key, rtype):
    headers = {"Authorization": f"Bearer {token}"} if token else client().headers()
    resp = client().session.get(f"{BASE}/im/v1/messages/{mid}/resources/{key}", params={"type": rtype},
                                headers=headers, stream=True, timeout=(20, 120))
    if resp.status_code != 200 or "application/json" in resp.headers.get("Content-Type", ""):
        try:
            d = resp.json()
        except ValueError:
            d = {}
        resp.close()
        if d.get("code") == 234037 and rtype == "file":   # 超过 100MB，整份不给下，分段取
            return Parts(token, mid, key)
        raise FeishuError("下载消息附件", d.get("code") or resp.status_code, d.get("msg") or "飞书没给下载")
    return resp


def open_resource(body):
    """核对这个附件确实在他能取的消息里，再取流。返回 (附件信息, 响应流)"""
    user, mid, key, rtype = body["user"], body.get("message_id") or "", body.get("key") or "", body.get("rtype") or "file"
    if not (ID_RE.match(mid) and ID_RE.match(key)) or rtype not in ("image", "file"):
        raise ValueError("附件参数不对")
    root, via = body.get("root"), body.get("via")
    if any(v and not ID_RE.match(v) for v in (root, via)):
        raise ValueError("附件参数不对")
    if root:   # 他转发给 Odo 的：根消息得是他本人发的，附件得在根消息展开后的某一条里
        items = _get_items(None, root)
        if not items or _sender(items[0]) != user or not _has_key(items, mid, key):
            raise ValueError("这个附件不在他发给 Odo 的消息里")
        token, dl = None, root if items[0].get("msg_type") == "merge_forward" else mid
    else:      # 直接导出：用他本人的授权，他取得到这条、附件在这条里才下
        from .userscan import _token
        token = _token(user)
        if not token:
            raise ValueError("他没授权 Odo 读聊天，或授权过期")
        if not _has_key(_get_items(token, via or mid), mid, key):
            raise ValueError("这条消息里没有这个附件")
        dl = via or mid
    resp = _stream(token, dl, key, rtype)   # 合并转发里的附件，飞书只认合并转发那一条的 id（子消息 id 回 234003）
    item = {"token": f"{mid[-8:]}-{key[-10:]}", "name": body.get("name") or key, "size": getattr(resp, "total", None)}
    return item, resp


def list_images(open_id, mid, reason, flow, identity, requested_by=None):
    """一条消息里有哪几张图：用他本人的授权读这一条，只回图片 key，不回正文、不碰这个会话里别的消息"""
    from .userscan import _token
    if not ID_RE.match(mid or ""):
        raise ValueError("要给一条消息的 id（om_…）")
    qid = _log(open_id, {"images_of": mid}, reason, flow, identity, requested_by)
    token = _token(open_id)
    if not token:
        userauth._finish(qid, status="failed", error="没有可用的授权")
        return {"id": qid, "status": "no_auth", "hint": "他没授权 Odo 读聊天，或授权过期"}
    try:
        items = _get_items(token, mid)
    except FeishuError as e:
        userauth._finish(qid, status="failed", error=str(e)[:300])
        raise
    out = [{"message_id": x.get("message_id") or mid, "via": mid, "key": k}
           for x in _leaves(items) if not x.get("deleted")
           for k in msgimage.image_keys(x.get("msg_type"), (x.get("body") or {}).get("content"))]
    userauth._finish(qid, status="done", result_count=len(out), result=json.dumps({"images": len(out)}), error=None)
    return {"id": qid, "status": "done", "images": out}


def open_list(body):
    if body.get("op") == "images":
        return list_images(body["user"], body.get("message_id"), body["reason"], body["flow"], body["identity"],
                           body.get("requested_by")), None
    if body.get("chat"):
        r = list_chat(body["user"], body["chat"], body["reason"], body["flow"], body["identity"], body.get("requested_by"))
    else:
        r = list_forward(body["user"], body.get("from") or [], body["reason"], body["flow"], body["identity"],
                         body.get("requested_by"))
    return r, None


def _argv(body):
    return ["msg-image" if body.get("op") == "images" else "chat-pack", "--user", str(body.get("user"))]


def serve(h, body):
    """服务这边（/hub/chat-pack）：op=list 读消息，op=images 一条消息里有哪几张图，op=resource 下一个附件"""
    if not isinstance(body.get("user"), str) or not body["user"].startswith("ou_"):
        return h._error(400, "要给 user（ou_…）")
    opener = open_resource if body.get("op") == "resource" else open_list
    return docmedia.serve(h, body, opener=opener, argv_of=_argv, need=("user", "reason", "flow", "identity"),
                          fields=FIELDS)


# ---------------- 本机：取、下、拼包、发 ----------------
def _via_hub():
    return bool(os.environ.get("ODO_HUB_URL") and os.environ.get("ODO_HUB_TOKEN") and not os.environ.get("ODO_LOCAL"))


def _call(body, out):
    if _via_hub():
        return docmedia._fetch_hub(dict(body), out, "/hub/chat-pack", timeout=LIST_TIMEOUT)
    if body.get("op") == "resource":
        item, resp = open_resource(body)
        try:
            return docmedia._save(item, resp.iter_content(docmedia.CHUNK), out)
        finally:
            resp.close()
    return open_list(body)[0]


def fetch_images(open_id, mid, reason, flow, identity, requested_by=None, out=msgimage.OUT):
    """msg-image --user：以他本人身份把这一条消息里的图下到本机。返回本地路径"""
    if not (open_id or "").startswith("ou_"):
        raise ValueError("--user 要给本人的 open_id（ou_…）")
    if not (reason and flow and identity):
        raise ValueError("用本人身份取图要写清 --reason、--flow、--identity")
    base = {"user": open_id, "reason": reason, "flow": flow, "identity": identity, "requested_by": requested_by}
    r = _call({**base, "op": "images", "message_id": mid}, out)
    if r["status"] != "done":
        raise ValueError(r.get("hint") or r["status"])
    return [_call({**base, "op": "resource", "message_id": x["message_id"], "via": x["via"], "key": x["key"], "rtype": "image",
                   "name": x["key"] + ".png"}, out)["path"] for x in r["images"]]


def _bj(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, BJ).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def _unique(path):
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = f"{stem}-{n}{ext}"
        n += 1
    return path


def render(title, rows, files_of, missing):
    """聊天记录.html：时间、谁、说了什么、附件链接（相对路径，解压后点开就是原文件）"""
    e = html.escape
    out = ["<!doctype html><meta charset='utf-8'><title>" + e(title) + "</title>",
           "<style>body{font:14px/1.6 -apple-system,'PingFang SC',sans-serif;max-width:860px;margin:24px auto;padding:0 16px;color:#222}"
           ".m{padding:8px 0;border-bottom:1px solid #eee}.h{color:#888;font-size:12px}.t{white-space:pre-wrap}"
           ".sub{margin-left:20px;border-left:3px solid #ddd;padding-left:10px}.miss{background:#fff4f0;padding:10px 14px}"
           "img{max-width:320px;max-height:320px;display:block;margin:6px 0}</style>",
           f"<h1>{e(title)}</h1><p class='h'>{len(rows)} 条消息</p>"]
    if missing:
        out.append("<div class='miss'><b>缺项</b><ul>" + "".join(
            f"<li>{e(m['what'])}：{e(m['why'])}</li>" for m in missing) + "</ul></div>")
    for x in rows:
        up = x.get("upper_message_id")
        sub = x.get("_in_merge") or x.get("_in_thread") or (up and up != x.get("_root"))   # 套在里面的才缩进
        text = "（已撤回）" if x.get("deleted") else ("" if x.get("msg_type") == "image" else
                                                  userauth._text(x.get("msg_type"), (x.get("body") or {}).get("content")))
        out.append(f"<div class='m{' sub' if sub else ''}'><div class='h'>{e(_bj(x.get('create_time')))} · "
                   f"{e(x.get('sender_name') or '')}</div><div class='t'>{e(text)}</div>")
        for rel, rtype in files_of.get(x.get("message_id"), []):
            href = e(rel)
            out.append(f"<a href='{href}'><img src='{href}'></a>" if rtype == "image"
                       else f"<div>📎 <a href='{href}'>{e(os.path.basename(rel))}</a></div>")
        out.append("</div>")
    return "\n".join(out)


def build(open_id, reason, flow, identity, chat=None, from_ids=None, requested_by=None, out_dir=None):
    """读、下、拼包。返回 {status, path, messages, files, missing}"""
    base = {"user": open_id, "reason": reason, "flow": flow, "identity": identity, "requested_by": requested_by}
    work = _unique(os.path.join(out_dir or OUT, datetime.now(BJ).strftime("聊天记录-%m%d-%H%M")))
    att = os.path.join(work, "附件")
    os.makedirs(att, exist_ok=True)
    try:
        r = _call({**base, "op": "list", **({"chat": chat} if chat else {"from": list(from_ids or [])})}, att)
        if r.get("status") != "done":
            return r
        rows, missing = r.get("messages") or [], list(r.get("missing") or [])
        if not rows:
            return {"status": "failed", "error": "一条消息也没读到", "missing": missing}
        files_of, n, imgs = {}, 0, 0
        for x in rows:
            mid = x.get("message_id")
            for key, rtype, name in resources(x):
                if rtype == "image":
                    imgs += 1
                    name = f"图片{imgs:03d}.png"
                body = {**base, "op": "resource", "message_id": mid, "key": key, "rtype": rtype,
                        "name": msgimage.safe_name(name), **({"root": x["_root"]} if x.get("_root") else {}),
                        **({"via": x["_in_merge"]} if x.get("_in_merge") else {})}
                try:
                    got = _call(body, att)
                    if "path" not in got:
                        raise ValueError(got.get("error") or "没下下来")
                    p = got["path"]
                    nice = _unique(os.path.join(att, msgimage.safe_name(name)))
                    os.replace(p, nice)
                    files_of.setdefault(mid, []).append(("附件/" + os.path.basename(nice), rtype))
                    n += 1
                except (FeishuError, ValueError, OSError) as e:
                    missing.append({"what": f"{_bj(x.get('create_time'))} {x.get('sender_name') or ''} 的"
                                            f"{'图片' if rtype == 'image' else '文件'} {name}", "why": str(e)[:160]})
        title = r.get("chat_name") or "聊天记录"
        with open(os.path.join(work, "聊天记录.html"), "w", encoding="utf-8") as f:
            f.write(render(title, rows, files_of, missing))
        lines = [f"来源：{'本人合并转发给 ' + botconfig.NAME + ' 的消息' if r.get('source') == 'forward' else '以本人身份导出的会话 ' + (chat or '')}",
                 f"消息 {len(rows)} 条，附件下好 {n} 个", ""]
        lines += ["缺项："] + [f"- {m['what']}：{m['why']}" for m in missing] if missing else ["没有缺项"]
        with open(os.path.join(work, "清单.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        zpath = work + ".zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for d, _, fs in os.walk(work):
                for fn in fs:
                    p = os.path.join(d, fn)
                    z.write(p, os.path.join(os.path.basename(work), os.path.relpath(p, work)))
        return {"status": "done", "path": zpath, "messages": len(rows), "files": n, "missing": missing}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def send(open_id, path, flow, reply_to=None):
    """只发给本人：私聊 open_id。走 send-file，照样过防重复、复核这些拦截"""
    argv = [sys.executable, "-m", "odo", "send-file", "--to", open_id, "--to-type", "open_id", "--attach", path,
            "--zip-asked", reply_to or "chat-pack", "--flow", flow, *(["--reply-to", reply_to] if reply_to else [])]
    p = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT)
    return {"code": p.returncode, "stdout": p.stdout[-500:], "stderr": p.stderr[-500:]}


def run(a):
    if not (a.user or "").startswith("ou_"):
        raise ValueError("--user 要给本人的 open_id（ou_…）")
    if bool(a.chat) == bool(a.from_ids):
        raise ValueError("--chat 和 --from 二选一：他转发给 Odo 的用 --from，他授权过聊天、要直接导出的用 --chat")
    r = build(a.user, a.reason, a.flow, a.identity, chat=a.chat, from_ids=a.from_ids, requested_by=a.requested_by)
    if r.get("status") == "done" and not a.no_send:
        r["sent"] = send(a.user, r["path"], a.flow, a.reply_to)
    return r
