"""以本人身份翻一遍他最近的飞书会话，给 Codex 找潜在待办用。

和 user-search 的区别：user-search 是按关键词查几条、结果卡片发给本人；这里不搜关键词，把一段时间内
他有动静的会话按会话整理出来（每个会话最近若干条，标出哪条是他本人说的、哪条 @ 了他），只返回给调用方
（Codex 的定时任务会话），由它判断哪些是没闭环的事、再私聊发给本人。不发卡片、不转给任何别人。

    python3 -m odo user-scan --user ou_xxx --hours 24 --reason 每天帮她找漏掉的待办 --flow crm.todo_scan \
        --identity "<签名>"
    # 补查（待办扫描进容器跑脚本逐条取回缺的消息）：只看这几个会话、往前多读；或按消息 ID 取原文
    python3 -m odo user-scan --user ou_xxx --chat oc_… [--chat …] --hours 72 --per-chat 200 --reason … --flow … --identity …
    python3 -m odo user-scan --user ou_xxx --message om_… [--message …] --reason … --flow … --identity …

结果里 `漏了` 写明这次哪里没读全（消息搜索到上限、会话超过 --max-chats、某会话超过 --per-chat），照着用 --chat 补；
回复引用的上一条不在这段时间里的，会自动取回来放在 `replied`（每次最多 MAX_PARENTS 条）。

核对：搜索命中按消息 ID 去重，和按会话读到的原文逐条对；对不上的（多半是群里话题内的回复——
按会话列消息不返回话题里的回复）用他的授权逐条补读，补回来的插回会话、标 `话题内`；撤回 / 删了 / 他看不到的
算核实过、只记条数。网络或限流读不到、超过 MAX_FILL、没读的会话、搜索到上限这些没核实的，结果是 `partial`，
带 `未核实`（哪个会话、几条、从几点起，照着 --chat 续查）和 `可推进到`；同时按会话记一个「卡点」
（meta `userscan:hold:<open_id>`，只存会话和时间），chat-todo 推进 `--scanned-until` 时不越过它；
只看清单上次断点之后的卡点，别的任务扫更早时间段留下的不拦。
之后覆盖那段时间、核实全了的扫描（全量或 --chat）会解开对应的卡点。

规矩同 userauth：每次以谁的身份、为什么翻都记在 user_queries（filters 里 scan=true），结果只存条数不存原文。
做法：飞书消息搜索不带关键词只给时间段，就能列出他这段时间所有会话里的消息（只有元数据），
据此挑出有动静的会话，再按会话把这段时间的消息原文读出来。
"""
import json
import time
from datetime import datetime

from . import store, userauth
from .config import USER_SCOPES
from .feishu import FeishuError

MAX_HITS = 900
MAX_PARENTS = 30
MAX_IDS = 50
MAX_FILL = 100     # 每次最多逐条补读几条
MAX_HOLDS = 20     # 每个会话最多记几个卡点（超了丢最早的）
RATE_LIMIT = {99991400, 99991401}
ALL = "*"          # 搜索到上限：整段时间都没核实


def _transient(e):
    """网络、HTTP 层、限流：过会儿再读可能就有了。飞书业务码（撤回、删了、他看不到）重读也不会有"""
    code = getattr(e, "code", None)
    return not isinstance(code, int) or code < 1000 or code in RATE_LIMIT


def _hold_key(open_id):
    return f"userscan:hold:{open_id}"


def _times(v):
    """一个会话的卡点：旧数据是一个秒级时间，现在是几个"""
    return sorted(set(v if isinstance(v, list) else [v]))


def holds(open_id):
    """{会话或 ALL: 最早一条没核实消息的秒级时间}（每个会话取最早的那个）"""
    return {k: _times(v)[0] for k, v in (store.get_meta(_hold_key(open_id)) or {}).items() if _times(v)}


def hold_until(open_id, since=None, before=None):
    """断点最多能推到的秒级时间（不含）；没有卡点返回 None。
    since / before：只看落在 [since, before) 里的卡点——别的任务扫更早的时间段留下的卡点，
    不该拦住只管这之后的清单（扫几个月前历史的任务，不该把这个月的待办断点拦住）"""
    ts = [t for v in (store.get_meta(_hold_key(open_id)) or {}).values() for t in _times(v)
          if (since is None or t >= since) and (before is None or t < before)]
    return min(ts) if ts else None


def _update_holds(open_id, start, end, covered, new):
    """covered：这次核对过的会话，全量扫描是 {ALL}；new：这次没核实的 {会话或 ALL: 秒}。
    旧卡点落在这次时间段里、又被这次覆盖的，以这次为准（核实全了就解开）；其余照留。
    同一个会话可以有几个卡点（各扫各的时间段），不再只留最早的一个——不然别的任务留的旧卡点会盖掉清单范围里的新卡点"""
    h = {k: _times(v) for k, v in (store.get_meta(_hold_key(open_id)) or {}).items()}
    for k in list(h):
        if ALL in covered or k in covered:
            h[k] = [t for t in h[k] if not start <= t < end]
    for k, t in new.items():
        h[k] = sorted(set(h.get(k, []) + [t]))[-MAX_HOLDS:]
    h = {k: v for k, v in h.items() if v}
    store.set_meta(_hold_key(open_id), h)
    return h


def _hit_id(h):
    return (h.get("meta_data") or {}).get("message_id") or h.get("message_id") or h.get("id")


def _ms(iso):
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)
    except (AttributeError, ValueError):
        return 0


def _bj(ms):
    return datetime.fromtimestamp(ms / 1000, userauth.CN).strftime("%m-%d %H:%M")


def _token(open_id):
    token = userauth.valid_token(open_id)
    if token and userauth.relay_enabled(open_id) and not userauth.scopes_ok(open_id, USER_SCOPES):
        return None
    return token


def _chat_messages(token, chat_id, start, end, limit, more=None):
    """这个会话在时间段里最近的 limit 条（时间正序）。more 是 dict 时，读满 limit 还有更早的就记 more[chat_id]=True"""
    out, params = [], {"container_id_type": "chat", "container_id": chat_id, "sort_type": "ByCreateTimeDesc",
                       "start_time": str(start), "end_time": str(end), "page_size": 50,
                       "card_msg_content_type": "user_card_content"}
    while len(out) < limit:
        d = userauth._ureq(token, "GET", "/im/v1/messages", "以用户身份读会话", params=params)
        out += d.get("items") or []
        if not d.get("has_more") or not d.get("page_token"):
            break
        params["page_token"] = d["page_token"]
    else:
        if more is not None:
            more[chat_id] = True
    if more is not None and len(out) > limit:
        more[chat_id] = True
    return out[:limit][::-1]


def _get_message(token, mid):
    d = userauth._ureq(token, "GET", f"/im/v1/messages/{mid}", "以用户身份读消息",
                       params={"card_msg_content_type": "user_card_content"})
    return (d.get("items") or [None])[0]


def _row(x, open_id):
    sid = (x.get("sender") or {}).get("id")
    ms = int(x.get("create_time") or 0)
    mentions = [mm.get("id") for mm in x.get("mentions") or []]
    return {"message_id": x.get("message_id"), "chat_id": x.get("chat_id"), "at": _bj(ms),
            "who": "本人" if sid == open_id else userauth._who(sid),
            "at_me": open_id in mentions or None,
            "reply_to": x.get("parent_id") or None,
            "话题内": True if x.get("thread_id") else None,
            "撤回": True if x.get("deleted") else None,
            "text": userauth._text(x.get("msg_type"), (x.get("body") or {}).get("content"))}


def _parents(token, chats, open_id):
    """回复引用的上一条不在读到的范围里：取回来，免得只看到半句"""
    have = {m["message_id"] for c in chats for m in c.get("messages") or []}
    want = [m["reply_to"] for c in chats for m in c.get("messages") or [] if m.get("reply_to") and m["reply_to"] not in have]
    out = {}
    for mid in list(dict.fromkeys(want))[:MAX_PARENTS]:
        try:
            x = _get_message(token, mid)
        except FeishuError:
            continue
        if x:
            r = _row(x, open_id)
            out[mid] = {k: v for k, v in r.items() if v is not None and k not in ("message_id", "chat_id")}
    return out


def fetch_messages(open_id, message_ids, reason, flow, identity, requested_by=None):
    """按消息 ID 取原文（本人看得到的才取得到），记 user_queries"""
    ids = list(dict.fromkeys(m.strip() for m in message_ids if m and m.strip()))[:MAX_IDS]
    if not open_id.startswith("ou_") or not ids:
        raise ValueError("要给 --user ou_… 和至少一个 --message om_…")
    if not reason or not identity:
        raise ValueError("要写清楚为什么翻（reason）和这次 Odo 的身份（identity）")
    cur = store.db().execute(
        """INSERT INTO user_queries(open_id, query, filters, reason, flow, requested_by, identity, status, created_at)
           VALUES(?, '', ?, ?, ?, ?, ?, 'running', ?)""",
        (open_id, json.dumps({"scan": True, "messages": len(ids)}), reason, flow, requested_by, identity, store.now()))
    store.db().commit()
    qid = cur.lastrowid
    token = _token(open_id)
    if not token:
        userauth._finish(qid, status="failed", error="没有可用的授权")
        return {"id": qid, "status": "no_auth", "hint": "他还没授权 Odo 查消息，或授权过期"}
    got, missing = [], []
    for mid in ids:
        try:
            x = _get_message(token, mid)
        except FeishuError as e:
            if e.code in userauth.TOKEN_INVALID:
                userauth.drop_token(open_id)
                userauth._finish(qid, status="failed", error=str(e))
                return {"id": qid, "status": "failed", "error": str(e)}
            missing.append({"message_id": mid, "error": str(e)[:160]})
            continue
        if x:
            got.append({k: v for k, v in _row(x, open_id).items() if v is not None})
        else:
            missing.append({"message_id": mid, "error": "没取到（撤回了或他看不到）"})
    userauth._finish(qid, status="done", result_count=len(got), result=json.dumps({"messages": len(got)}), error=None)
    return {"id": qid, "status": "done", "user": open_id, "messages": got, **({"没取到": missing} if missing else {})}


def scan(open_id, reason, flow, identity, hours=24, start=None, end=None, max_chats=30, per_chat=40,
         requested_by=None, chat_ids=None):
    if not open_id.startswith("ou_"):
        raise ValueError("open_id 应以 ou_ 开头")
    if not reason or not identity:
        raise ValueError("要写清楚为什么翻（reason）和这次 Odo 的身份（identity）")
    now = int(time.time())
    end = int(end or now)
    start = int(start or end - int(hours * 3600))
    chat_ids = list(dict.fromkeys(c.strip() for c in chat_ids or [] if c and c.strip()))
    filters = {"scan": True, "start": start, "end": end, "max_chats": max_chats, "per_chat": per_chat,
               **({"chats": len(chat_ids)} if chat_ids else {})}
    cur = store.db().execute(
        """INSERT INTO user_queries(open_id, query, filters, reason, flow, requested_by, identity, status, created_at)
           VALUES(?, '', ?, ?, ?, ?, ?, 'running', ?)""",
        (open_id, json.dumps(filters), reason, flow, requested_by, identity, store.now()))
    store.db().commit()
    qid = cur.lastrowid
    token = _token(open_id)
    if not token:
        userauth._finish(qid, status="failed", error="没有可用的授权")
        return {"id": qid, "status": "no_auth",
                "hint": "他还没授权 Odo 查消息，或授权过期：等他下次找 Odo 时用 user-search 走一次授权卡片"}
    gaps, more = [], {}
    new_holds, unverified = {}, []
    stat = {"hits": 0, "unique_hits": 0, "filled": 0, "recalled": 0, "unavailable": 0, "unverified": 0}
    try:
        # --chat 补查也搜一遍（限这几个会话）：要拿搜索命中和原文对，不然话题内的回复补查也看不出缺
        hits = userauth._search(token, "", {"start": start, "end": end, **({"chat_ids": chat_ids} if chat_ids else {})},
                                MAX_HITS)
        stat["hits"] = len(hits)
        if len(hits) >= MAX_HITS:
            gaps.append(f"消息搜索到了 {MAX_HITS} 条上限，更早的会话可能没列出来：缩短时间段，或用 --chat 指定会话补查")
            for k in chat_ids or [ALL]:
                new_holds[k] = start
        active = {c: {"p2p": None, "last": 0, "n": 0, "mine": 0, "ids": {}} for c in chat_ids}
        seen = set()
        for h in hits:
            m = h.get("meta_data") or {}
            cid = m.get("chat_id")
            mid = _hit_id(h)
            if not cid or (mid and mid in seen):   # 同一条翻页时可能出现两次
                continue
            if mid:
                seen.add(mid)
            a = active.setdefault(cid, {"p2p": None, "last": 0, "n": 0, "mine": 0, "ids": {}})
            if a["p2p"] is None and "is_p2p_chat" in m:
                a["p2p"] = bool(m["is_p2p_chat"])
            t = _ms(m.get("create_time"))
            a["last"] = max(a["last"], t)
            a["n"] += 1
            a["mine"] += m.get("from_id") == open_id
            if mid:
                a["ids"][mid] = t
        stat["unique_hits"] = sum(a["n"] for a in active.values())
        ordered = sorted(active.items(), key=lambda kv: -kv[1]["last"])
        picked = ordered if chat_ids else ordered[:max_chats]
        if len(ordered) > len(picked):
            gaps.append({"没读的会话": [{"chat_id": c, "条数": a["n"]} for c, a in ordered[len(picked):]][:50],
                         "说明": f"有动静的会话 {len(ordered)} 个，只读了最近的 {len(picked)} 个；要看的用 --chat 补"})
            for c, a in ordered[len(picked):]:
                _unverified(unverified, new_holds, c, a["n"], min(a["ids"].values() or [a["last"]]) // 1000 or start, "没读")
        chats, fills = [], 0
        for cid, a in picked:
            try:
                rows = _chat_messages(token, cid, start, end, per_chat, more)
            except FeishuError as e:
                if e.code in userauth.TOKEN_INVALID:
                    raise
                chats.append({"chat_id": cid, "error": str(e)})
                if _transient(e):
                    _unverified(unverified, new_holds, cid, a["n"] or 0,
                                min(a["ids"].values() or [start * 1000]) // 1000, "读会话失败")
                continue
            senders = [(x.get("sender") or {}).get("id") for x in rows]
            if a["p2p"] is None:   # --chat 指定的：看消息里的会话类型
                a["p2p"] = any(x.get("chat_type") == "p2p" for x in rows) if rows else False
            elif a["p2p"] and not any(x and x.startswith("ou_") and x != open_id for x in senders):
                continue  # 和机器人 / Odo 的单聊：不是人找他的事（Odo 单聊里的事代回已经在管）
            # 核对：搜到了、会话里没列出来的，逐条补读（群里话题内的回复按会话列不出来）
            have = {x.get("message_id") for x in rows}
            missing = sorted((t, mid) for mid, t in a["ids"].items() if mid not in have)
            left = []
            if more.get(cid) and rows:   # 读满了 --per-chat：更早的整段没读，不逐条补，照「没读全」加大 --per-chat
                first = min(int(x.get("create_time") or 0) for x in rows)
                older = [t for t, _ in missing if t < first]
                if older:
                    _unverified(unverified, new_holds, cid, len(older), min(older) // 1000, "没读全")
                missing = [(t, mid) for t, mid in missing if t >= first]
            for t, mid in missing:
                if fills >= MAX_FILL:
                    left.append(t)
                    continue
                fills += 1
                try:
                    x = _get_message(token, mid)
                except FeishuError as e:
                    if e.code in userauth.TOKEN_INVALID:
                        raise
                    if _transient(e):
                        left.append(t)
                    else:
                        stat["unavailable"] += 1
                    continue
                except Exception:  # noqa: BLE001  网络断了这类：下次再补
                    left.append(t)
                    continue
                if not x:
                    stat["unavailable"] += 1
                elif x.get("deleted"):
                    stat["recalled"] += 1
                elif x.get("chat_id") and x["chat_id"] != cid:
                    stat["unavailable"] += 1
                else:
                    stat["filled"] += 1
                    rows.append(x)
            rows.sort(key=lambda x: int(x.get("create_time") or 0))
            if left:
                _unverified(unverified, new_holds, cid, len(left), min(left) // 1000, "补读失败")
            msgs = []
            for x in rows:
                r = _row(x, open_id)
                r.pop("chat_id", None)
                msgs.append(r)
            last = msgs[-1] if msgs else {}
            chats.append({
                "chat_id": cid, "chat_name": userauth._chat_name(cid, a["p2p"], open_id, senders),
                "type": "单聊" if a["p2p"] else "群聊",
                "messages_in_range": a["n"] or len(msgs), "mine_in_range": a["mine"] if a["n"] else None,
                **({"没读全": f"这段时间超过 {per_chat} 条，只读了最近的；加大 --per-chat 或缩短时间段"} if more.get(cid) else {}),
                "last_from_me": last.get("who") == "本人",
                "link": f"https://applink.feishu.cn/client/chat/open?openChatId={cid}",
                "messages": [{k: v for k, v in mm.items() if v is not None} for mm in msgs],
            })
    except FeishuError as e:
        if e.code in userauth.TOKEN_INVALID:
            userauth.drop_token(open_id)
        userauth._finish(qid, status="failed", error=str(e))
        return {"id": qid, "status": "failed", "error": str(e)}
    try:
        replied = _parents(token, chats, open_id)
    except FeishuError:
        replied = {}
    stat["unverified"] = sum(u["条数"] or 0 for u in unverified)
    covered = set(chat_ids) if chat_ids else {ALL}
    _update_holds(open_id, start, end, covered, new_holds)
    until = hold_until(open_id, since=start, before=end)   # 只看这次时间段里的：更早的是别的扫描留的
    total = sum(len(c.get("messages") or []) for c in chats)
    status = "partial" if new_holds else "done"
    userauth._finish(qid, status="done", result_count=total, error=None,
                     result=json.dumps({"chats": len(chats), "active_chats": len(active), **stat,
                                        "partial": bool(new_holds), "verified_until": until}))
    out = {"id": qid, "status": status, "user": open_id, "from": _bj(start * 1000), "to": _bj(end * 1000),
           "active_chats": len(active), "chats": [{k: v for k, v in c.items() if v is not None} for c in chats],
           **({"replied": replied} if replied else {}), **({"漏了": gaps} if gaps else {})}
    if any(stat[k] for k in ("filled", "recalled", "unavailable", "unverified")) or stat["hits"] != stat["unique_hits"]:
        out["核对"] = {"搜到": stat["unique_hits"], "重复命中": stat["hits"] - stat["unique_hits"], "补读回来": stat["filled"],
                     "已撤回": stat["recalled"], "看不到": stat["unavailable"], "没核实": stat["unverified"]}
    if unverified:
        out["未核实"] = unverified[:50]
    if until is not None:
        out["可推进到"] = datetime.fromtimestamp(until - 1, userauth.CN).isoformat(timespec="seconds")
        out["说明"] = "有消息没核实：照「未核实」用 --chat 续查这段时间；chat-todo 的 --scanned-until 不会越过「可推进到」"
    return out


def _unverified(out, holds_, cid, n, t, why):
    out.append({"chat_id": cid, "条数": n, "从": _bj(t * 1000), "原因": why})
    holds_[cid] = min(t, holds_.get(cid, t))
