"""把一张飞书电子表格原样复制成几份，只换文件名，例：一张预估表给九个人各复制一份。

    python3 -m odo sheet-copy --user ou_xxx --url https://…/sheets/xxx --message om_xxx --name "甲 2027 预估" --name "乙 2027 预估" --reason … --flow …

用飞书自带的「复制文件」，公式、合并、格式、图片由飞书带过去，不逐格重写；原表只读不动。
- 用谁的身份：提的人自己能编辑原表、Odo 应用也能复制它时，用应用身份复制，再把所有者转给他，不用他点授权。
  别的情况（他只能看、应用没权限）一律用他本人的身份，能不能复制由飞书按他的权限定；缺权限发一次授权卡。
- 防重：同一条消息 + 原表 + 文件名 + 这个名字的第几份，只建一份。名单里同名两个人就建两份。
  发出去没等到结果的那份记成 unknown，重跑先去找有没有建出来，找不准就停下，不再建。
- 一份一份来：飞书这个接口不支持并发。重跑接着上次没做完的往下做。
"""
import fcntl
import json
import os
import time

import requests

from . import botconfig, store, userauth
from .config import DATA_DIR, L2_OFF_MSG, L2_ON, SHEET_COPY_SCOPES
from .feishu import FeishuError, client
from .usersheet import IDENTITY, NeedAuth, SheetError, _audit, _sheet_access, col_name

MAX_COPIES = 30
MAX_NAME = 256          # 文件名上限，飞书按字节算
ROWS = 2000             # 一次读多少行来核对
RETRY = 1061045         # 复制太快，飞书让稍后再试
PROCESSING = 601124041  # 刚复制完内容还在处理，读不了（公式多的表会碰上）
UNSURE = {1061001}      # 飞书内部错误（含超时）：可能已经建出来了
CHECKS = 6              # 转所有者后最多核对几次，每次隔 3 秒
SETTLE = 300            # 没等到结果的那份，过这么久还找不到才当没建成


def _as_app():
    return client().request


def _as_user(token):
    return lambda method, path, step, **kw: userauth._ureq(token, method, path, step, **kw)


def _patient(call):
    """飞书说内容还在处理就等几秒再来，最多等半分钟；这时什么都没做成，重来不会重复"""
    def go(*a, **kw):
        for i in range(10):
            try:
                return call(*a, **kw)
            except FeishuError as e:
                if e.code != PROCESSING or i == 9:
                    raise
                time.sleep(3)
    return go


# ---------------- 用谁的身份 ----------------
def _app_can(open_id, obj):
    """提的人能编辑原表、应用也能复制，才用应用身份。只能看的人不走这条：原表可能关了复制，不能借应用绕过去"""
    call = _as_app()
    try:
        items = call("GET", f"/drive/v1/permissions/{obj}/members", "看表格协作者", params={"type": "sheet"}).get("items") or []
        if not any(m.get("member_id") == open_id and m.get("perm") in ("edit", "full_access") for m in items):
            return False
        return bool(call("GET", f"/drive/v1/permissions/{obj}/members/auth", "看应用能不能复制",
                         params={"type": "sheet", "action": "copy"}).get("auth_result"))
    except FeishuError:
        return False


def _user_token(open_id, reason, flow, identity):
    tok = userauth.valid_token(open_id)
    if tok and userauth.scopes_ok(open_id, SHEET_COPY_SCOPES):
        return tok
    if not L2_ON:
        raise SheetError(L2_OFF_MSG)
    lines = [f"**为什么要授权**：{reason}", f"授权后 {botconfig.NAME} 用你自己的身份复制这张表，副本放在你的云空间里，原表不动。"]
    if not userauth.send_auth_card(open_id, f"授权 {botconfig.NAME} 帮你复制表格", lines, identity, flow, scope=SHEET_COPY_SCOPES):
        tok = userauth.valid_token(open_id)   # 没发卡：他刚在别处授权过、权限够了
        if tok:
            return tok
    raise NeedAuth("原表机器人应用复制不了，要用他本人的身份，授权卡已经在他那里，他点完再跑一次（已经建好的不会重复建）")


def _source(url):
    from . import knowledge
    try:
        p = knowledge.parse_url(url)
    except ValueError as e:
        raise SheetError(str(e))
    kind, tok = p["type"], p["token"]
    if kind == "wiki":
        try:
            kind, tok, _ = knowledge._app_doc({"type": kind, "token": tok})
        except knowledge.NotCollaborator as e:
            raise SheetError(f"{e}：请他打开这张表，把 /sheets/ 开头的链接发过来")
    if kind != "sheet":
        raise SheetError("只能复制飞书在线电子表格（/sheets/ 链接），这个不是")
    return tok


# ---------------- 核对 ----------------
def _plain(v):
    """格子内容去掉每份副本都会变的附件编号，其余原样比"""
    if isinstance(v, dict):
        skip = ("fileToken", "file_token", "link") if v.get("type") == "embed-image" else ()
        return {k: _plain(x) for k, x in v.items() if k not in skip}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _merges(s):
    return sorted((m["start_row_index"], m["start_column_index"], m["end_row_index"], m["end_column_index"]) for m in s.get("merges") or [])


def snapshot(call, obj):
    """一张表现在的样子：分页（名字、顺序、行列、冻结、隐藏、合并）和每格的内容，公式按公式读"""
    out = []
    for s in call("GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query", "读表格分页").get("sheets") or []:
        g = s.get("grid_properties") or {}
        rows, cols = g.get("row_count") or 0, g.get("column_count") or 0
        cells = []
        if (s.get("resource_type") or "sheet") == "sheet":   # 嵌进来的多维表没有格子可读
            for a in range(1, rows + 1, ROWS):
                d = call("GET", f"/sheets/v2/spreadsheets/{obj}/values/{s['sheet_id']}!A{a}:{col_name(max(cols, 1))}{min(a + ROWS - 1, rows)}",
                         "读表格内容", params={"valueRenderOption": "Formula"})
                cells += (d.get("valueRange") or {}).get("values") or []
        out.append({"title": s.get("title"), "hidden": bool(s.get("hidden")), "kind": s.get("resource_type") or "sheet",
                    "size": (rows, cols), "frozen": (g.get("frozen_row_count") or 0, g.get("frozen_column_count") or 0),
                    "merges": _merges(s), "cells": _plain(cells)})
    return out


def _formulas(snap):
    return sum(isinstance(v, str) and v.startswith("=") for t in snap for r in t["cells"] for v in r or [])


def diff(src, dst):
    """两份样子哪里不一样，一样就是空列表"""
    if [t["title"] for t in src] != [t["title"] for t in dst]:
        return [f"分页不一样：原表 {[t['title'] for t in src]}，副本 {[t['title'] for t in dst]}"]
    names = {"hidden": "隐藏", "kind": "分页类型", "size": "行列数", "frozen": "冻结", "merges": "合并格", "cells": "内容或公式"}
    return [f"「{a['title']}」{label}不一样" for a, b in zip(src, dst) for k, label in names.items() if a[k] != b[k]]


def _title(call, obj):
    d = call("GET", f"/sheets/v3/spreadsheets/{obj}", "读表格名字")
    return (d.get("spreadsheet") or {}).get("title")


# ---------------- 复制一份 ----------------
def _copy(call, obj, name, folder):
    for i in range(4):
        try:
            f = call("POST", f"/drive/v1/files/{obj}/copy", "复制表格", timeout=60,
                     json={"name": name, "type": "sheet", "folder_token": folder}).get("file") or {}
            if not f.get("token"):
                raise FeishuError("复制表格", 1061001, "飞书没返回新表格")
            return f
        except FeishuError as e:
            if e.code != RETRY or i == 3:
                raise
            time.sleep(2 * (i + 1))


def _find(call, folder, name, since, known):
    """没等到结果的那份：去放副本的文件夹里按名字和时间找，别的份已经认领的不算"""
    page, hits = None, []
    for _ in range(10):
        d = call("GET", "/drive/v1/files", "找刚才那份副本", params={
            "folder_token": folder, "page_size": 200, "order_by": "CreatedTime", "direction": "DESC", **({"page_token": page} if page else {})})
        files = d.get("files") or []
        hits += [f for f in files if f.get("type") == "sheet" and f.get("name") == name and f.get("token") not in known
                 and int(f.get("created_time") or 0) >= since - 60]
        page = d.get("next_page_token")
        if not d.get("has_more") or not page or (files and int(files[-1].get("created_time") or 0) < since - 60):
            break
    return hits


def _create(call, app, obj, name, folder, key, known):
    """返回这一份的记录（state=copied）。结果不明的抛 SheetError，记录留着 unknown"""
    rec = store.get_meta(key) or {}
    if rec.get("state") in ("copied", "moving", "done"):
        return rec
    if rec.get("state") == "unknown":
        hits = _find(call, folder, name, rec["at"], known) if app else None   # 本人身份没有翻文件夹的权限，找不了
        if hits and len(hits) == 1:
            rec = {**rec, "state": "copied", "token": hits[0]["token"], "url": hits[0].get("url")}
            store.set_meta(key, rec)
            return rec
        if hits or hits is None or store.now() - rec["at"] < SETTLE:
            raise SheetError("上次复制没等到飞书的结果，不确定建没建出来，没有再建" + (
                f"；找到 {len(hits)} 份同名的，要人看一眼" if hits else "；5 分钟后再跑一次" if app else "；请他在云空间里看一眼有没有这份"))
    rec = {"state": "unknown", "at": store.now(), "name": name, "source": obj, "as": "app" if app else "user"}
    store.set_meta(key, rec)   # 先记再发：发到一半进程没了，下次也知道可能建过
    try:
        f = _copy(call, obj, name, folder)
    except FeishuError as e:
        if e.code not in UNSURE and isinstance(e.code, int) and e.code > 1000:   # 飞书明确说没建成（小于 1000 的是网关的 HTTP 状态）
            store.set_meta(key, {**rec, "state": "failed"})
        raise
    rec = {**rec, "state": "copied", "token": f["token"], "url": f.get("url")}
    store.set_meta(key, rec)
    return rec


def _finish(call, app, open_id, obj, rec, key, src):
    """核对内容 → 关掉链接分享 → 转给本人 → 核对只有本人能看"""
    new = rec["token"]
    if rec["state"] == "moving":   # 上次转所有者没等到结果：转成了的话应用已经看不到它，用他本人的令牌确认
        try:
            _title(call, new)
        except FeishuError:
            tok = userauth.valid_token(open_id)
            if not tok:
                raise SheetError("上次转给他没等到结果，他又没授权过 Odo 读表格，确认不了，请他看一眼能不能打开这份")
            _sheet_access(tok, new, open_id)   # 他读得到就是转成了，读不到照样报错
            rec = {**rec, "state": "done", "done_at": store.now()}
            store.set_meta(key, rec)
            return rec
    if _title(call, new) != rec["name"]:
        raise SheetError("副本的文件名不对")
    bad = diff(src["snap"], snapshot(call, new))
    if bad:   # 复制的这会儿原表可能正好被改：重读一次原表再比
        src["snap"] = snapshot(call, obj)
        bad = diff(src["snap"], snapshot(call, new))
    if bad:
        raise SheetError("副本和原表对不上：" + "；".join(bad[:5]))
    call("PATCH", f"/drive/v2/permissions/{new}/public", "关掉副本的链接分享", params={"type": "sheet"},
         json={"link_share_entity": "closed", "external_access_entity": "closed"})
    if app:
        rec = {**rec, "state": "moving"}
        store.set_meta(key, rec)
        call("POST", f"/drive/v1/permissions/{new}/members/transfer_owner", "把副本转给本人",
             params={"type": "sheet", "remove_old_owner": "true", "stay_put": "false"},
             json={"member_type": "openid", "member_id": open_id})
    rec = {**rec, "state": "done", "done_at": store.now()}
    store.set_meta(key, rec)
    return rec


def _check_access(open_id, items):
    """全部转完再统一核对只有本人看得到：要用他的令牌读，他没授权过读表格就如实说没读回。
    转所有者过几秒才生效（刚转完还读到应用在协作者里），没生效的等一等重读。items 是 [(结果, 存档的键)]"""
    todo = []
    for item, key in items:
        rec = store.get_meta(key)
        item["private"] = rec.get("private") or None
        if not item["private"]:
            todo.append((item, key, rec))
    tok = userauth.valid_token(open_id) if todo else None
    if not tok:
        for item, _, _ in todo:
            item["note"] = "已转给他、关了链接分享；他没授权过 Odo 读表格，分享设置没能读回"
        return
    for i in range(CHECKS):
        left = []
        for item, key, rec in todo:
            try:
                acc = _sheet_access(tok, item["token"], open_id)
            except (FeishuError, requests.RequestException) as e:
                acc = {"private": False, "error": str(e)[:200]}
            if acc["private"]:
                item["private"] = True
                item.pop("error", None)
                store.set_meta(key, {**rec, "private": True})
            else:
                item["error"] = f"副本建好了，但没核对到只有本人能看：{acc}"
                left.append((item, key, rec))
        todo = left
        if not todo or i == CHECKS - 1:
            break
        time.sleep(3)
    for item, _, _ in todo:
        item.update(status="failed", private=False)


def copy_sheets(open_id, url, names, message, reason, flow, identity=IDENTITY, dry_run=False):
    names = [(n or "").strip() for n in names or []]
    if not (open_id or "").startswith("ou_"):
        raise SheetError("--user 要给本人 open_id（ou_ 开头）")
    if not (message or "").startswith("om_"):
        raise SheetError("--message 要给他让复制的那条消息（om_ 开头），防重靠它")
    if not names or any(not n for n in names):
        raise SheetError("每份都要给文件名（--name）")
    if len(names) > MAX_COPIES:
        raise SheetError(f"一次最多 {MAX_COPIES} 份")
    if any(len(n.encode()) > MAX_NAME for n in names):
        raise SheetError("文件名太长（飞书上限 256 字节，约 85 个汉字）")
    obj = _source(url)
    app = _app_can(open_id, obj)
    if dry_run and not app:
        return {"status": "dry_run", "as": "user", "names": names, "note": "应用身份复制不了这张表，要用他本人的身份；没发授权卡、没复制"}
    token = None if app else _user_token(open_id, reason, flow, identity)
    call = _patient(_as_app() if app else _as_user(token))
    try:
        src = {"snap": snapshot(call, obj), "title": _title(call, obj)}
    except (FeishuError, requests.RequestException) as e:
        raise SheetError(f"读不了原表，没有复制：{str(e)[:200]}")
    info = {"source": src["title"], "tabs": [t["title"] for t in src["snap"]], "formulas": _formulas(src["snap"]),
            "merges": sum(len(t["merges"]) for t in src["snap"])}
    if dry_run:
        return {"status": "dry_run", "as": "app", "names": names, **info}
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "sheet_copy.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            folder = call("GET", "/drive/explorer/v2/root_folder/meta", "找云空间根目录").get("token")
        except (FeishuError, requests.RequestException) as e:
            raise SheetError(f"没有复制：{str(e)[:200]}")
        if not folder:
            raise SheetError("飞书没返回云空间根目录")
        seen, keys = {}, []
        for n in names:
            seen[n] = seen.get(n, 0) + 1
            keys.append(f"sheet_copy:{message}:{obj}:{open_id}:{n}:{seen[n]}")
        out = []
        for name, key in zip(names, keys):
            item = {"name": name}
            try:
                known = {(store.get_meta(k) or {}).get("token") for k in keys if k != key}
                rec = _create(call, app, obj, name, folder, key, known)
                if rec["state"] != "done":
                    rec = _finish(call, app, open_id, obj, rec, key, src)
                item.update(status="done", token=rec["token"], url=rec.get("url") or f"https://feishu.cn/sheets/{rec['token']}")
            except (FeishuError, SheetError, requests.RequestException) as e:
                rec = store.get_meta(key) or {}
                item.update(status="unknown" if rec.get("state") == "unknown" else "failed", error=str(e)[:300],
                            **({"token": rec["token"], "url": rec.get("url")} if rec.get("token") else {}))
            out.append(item)
            if item["status"] == "unknown":   # 结果不明就停：后面的等弄清楚了再说
                break
        _check_access(open_id, [(x, k) for x, k in zip(out, keys) if x["status"] == "done"])
    ok = [x for x in out if x["status"] == "done"]
    tokens = [x["token"] for x in ok]
    if len(set(tokens)) != len(tokens) or obj in tokens:
        raise SheetError("副本的链接重复了，别交付，先查")
    status = "done" if len(ok) == len(names) else "partial" if ok else "failed"
    _audit(open_id, obj, "sheet-copy", src["title"], names, out, reason, flow, status, len(ok))
    r = {"status": status, "as": "app" if app else "user", **info, "done": len(ok), "total": len(names), "copies": out}
    same = sorted({n for n in names if names.count(n) > 1})
    if same:
        r["same_name"] = same
    if status != "done":
        r["next"] = "原样再跑一次：建好的不会重建，只接着做没完的"
    return r
