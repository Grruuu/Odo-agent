"""以本人身份下载飞书文档里的视频 / 附件到本机。

    python3 -m odo doc-media --user ou_xxx --url https://…/wiki/xxx --media <附件 token 或文件名> --reason … --flow … --identity … [--out 目录]

knowledge-read 的正文里写着「[视频：名字 · 大小 · 附件 token]」，要哪个给哪个，可重复 --media。
令牌留在服务端：服务以本人身份读那份文档，附件确实在里面才去取，边收边传给本机，不落盘、不整个读进内存。
"""
import json
import os
import urllib.error
import urllib.request
from urllib.parse import quote, unquote

from . import userauth
from .config import BASE
from .feishu import FeishuError, client

CHUNK = 256 * 1024
FIELDS = ("user", "url", "type", "token", "media", "reason", "flow", "identity", "requested_by")


def _argv(body):
    return ["doc-media", "--user", str(body.get("user")), "--media", str(body.get("media"))]


def open_media(body):
    """核对附件、取流。返回 (查询结果, None) 或 (附件信息, 飞书的响应流)"""
    from . import knowledge
    r = knowledge.media(body["user"], body["media"], body["reason"], body["flow"], body["identity"], body.get("url"),
                        body.get("type"), body.get("token"), body.get("requested_by"))
    if r["status"] != "done":
        return r, None
    item = r["results"]
    token = userauth.valid_token(body["user"])
    if not token:
        raise FeishuError("下载文档附件", msg="本人的授权失效了，重跑一次会发授权卡片")
    resp = client().session.get(f"{BASE}/drive/v1/medias/{item['token']}/download", stream=True, timeout=(20, 120),
                                headers={"Authorization": f"Bearer {token}"})
    if resp.status_code != 200 or "application/json" in resp.headers.get("Content-Type", ""):
        try:
            d = resp.json()
        except ValueError:
            d = {}
        resp.close()
        raise FeishuError("下载文档附件", d.get("code") or resp.status_code, d.get("msg") or "飞书没给下载（可能文档关了下载）")
    return item, resp


def serve(h, body, opener=None, argv_of=None, need=("user", "media", "reason", "flow", "identity"), fields=FIELDS):
    """服务这边（/hub/doc-media，drive-file 也走这里）：h 是 web.Handler"""
    from . import hubclient
    opener, argv_of = opener or open_media, argv_of or _argv
    if not all(isinstance(body.get(k), str) and body[k] for k in need):
        return h._error(400, "要给 " + "、".join(need))
    run, argv = hubclient._run_tag(body), argv_of(body)
    if run:
        denied = hubclient._check(run, argv)
        if denied:
            return h._error(403, denied["stderr"])
    import time
    t0 = time.time()
    try:
        item, resp = opener({k: body.get(k) for k in fields})
    except (FeishuError, ValueError) as e:
        hubclient._record(run, argv, 1, t0, str(e))
        return h._error(400, str(e))
    if resp is None:
        err = item.get("error") or ""
        if item["status"] == "not_applicable":   # 认不出本人、又不是协作者：记成「不适用」
            from .runs import NA_TAG
            err = NA_TAG + err.replace("\n", " ")[:200]
        hubclient._record(run, argv, 1 if item["status"] == "failed" else 0, t0, err)
        return h._send(200, item)
    code = 1
    try:
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("X-Odo-Media", quote(json.dumps(item, ensure_ascii=False)))
        h.send_header("Connection", "close")
        h.end_headers()
        for part in resp.iter_content(CHUNK):
            h.wfile.write(part)
        code = 0
    finally:
        resp.close()
        h.close_connection = True
        hubclient._record(run, argv, code, t0, "传到一半断了" if code else "")


def _save(item, parts, out):
    """边收边写 .part，大小和文档里写的对得上才改成正式名"""
    from .msgimage import safe_name
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, f"{item['token']}-{safe_name(item['name'])}")
    tmp, n = path + ".part", 0
    try:
        with open(tmp, "wb") as f:
            for part in parts:
                f.write(part)
                n += len(part)
        if item.get("size") and n != item["size"]:
            raise ValueError(f"{item['name']} 没下全：{n} / {item['size']} 字节，重跑一次")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return {"path": path, "name": item["name"], "size": n, "token": item["token"]}


def _fetch_hub(body, out, path="/hub/doc-media", timeout=180):
    from . import owner
    if owner.current():
        body["owner"] = owner.current()
    if os.environ.get("ODO_RUN"):
        body["run"], body["agent"] = os.environ["ODO_RUN"], os.environ.get("ODO_AGENT") or ""
    req = urllib.request.Request(os.environ["ODO_HUB_URL"].rstrip("/") + path, method="POST",
                                 data=json.dumps(body, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['ODO_HUB_TOKEN']}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 服务端在内网，不走本机代理
    try:
        with opener.open(req, timeout=timeout) as r:
            meta = r.headers.get("X-Odo-Media")
            if not meta:
                return json.loads(r.read())
            return _save(json.loads(unquote(meta)), iter(lambda: r.read(CHUNK), b""), out)
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        try:
            text = json.loads(text)["error"]
        except (ValueError, KeyError, TypeError):
            pass
        raise ValueError(text[:300])
    except urllib.error.URLError as e:
        raise ValueError(f"连不上 Odo 服务：{e.reason}")


def fetch(a):
    from .msgimage import FILE_OUT
    out = os.path.expanduser(a.out) if a.out else FILE_OUT
    res = []
    for media in a.media:
        body = {k: getattr(a, k, None) for k in FIELDS}
        body["media"] = media
        if os.environ.get("ODO_HUB_URL") and os.environ.get("ODO_HUB_TOKEN") and not os.environ.get("ODO_LOCAL"):
            r = _fetch_hub(body, out)
        else:
            item, resp = open_media(body)
            r = item if resp is None else _save(item, resp.iter_content(CHUNK), out)
        res.append(r)
        if "path" not in r:   # 等授权 / 没成：后面的也一样，不接着试
            break
    return res
