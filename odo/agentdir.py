"""全公司的智能体名单：按名字找到它、拉进小群里 @ 它对话。

    python3 -m odo bot-search <名字或用途>

飞书不让机器人私聊机器人（230001「this operation to bots is currently not supported」），要跟别的智能体说话只能在同一个群里 @ 它：
先在这里按名字找到，再 bot-line 单独跟它说（botline.py），要同事一起看的用 chat-create --bot 拉小群。

只读，用 Odo 自己的身份列企业应用，不用谁授权（飞书另有按名字搜机器人的接口，只认本人授权，而且不给拉群要的 cli_…）。
一共两千多个应用、拉一遍一分半，所以后台 6 小时拉一次存在 meta 里，搜的时候只查存下来的。多维表自动化、停用的、收不到群消息的不算智能体。
"""
import json
import re
import threading
import time

from . import store
from .botconfig import NAME
from .feishu import client

TTL = 6 * 3600
META = "agent_directory"
ROOMS = "agent_rooms"      # Odo 为了跟智能体说话用的群：{chat_id: {apps, at, line}}，grouppending 看它决定智能体的哪些话算在叫 Odo；line 是只有 Odo 和它、没有同事的（botline.py）
MAX_PAGES = 200
OWN = 2                    # 应用归属：企业成员自己建的（0 飞书、1 服务商）
# 有这两个权限之一，别的机器人 @ 它才收得到；只有普通的群 @ 权限，只听得到真人 @
HEARS_BOTS = {"im:message.group_at_msg.include_bot:readonly", "im:message.group_msg.include_bot:read"}
IN_GROUP = HEARS_BOTS | {"im:message.group_at_msg", "im:message.group_at_msg:readonly", "im:message.group_msg"}
_SEP = re.compile(r"[·•・|/（）()【】\[\],，、\s]+")
_lock = threading.Lock()
NOT_INVITABLE = 230003   # Bot is not allowed to be invited by other app：各应用自己的情况，只有真人拉得进来


class PickError(ValueError):
    """按名字定不下来是哪一个智能体"""


def fetch():
    """把企业里的应用拉一遍。返回 {"apps": {cli_…: {...}}, "skipped": [不算智能体的 cli_…]}"""
    apps, skipped, tok = {}, [], None
    for _ in range(MAX_PAGES):
        p = {"page_size": 50, "lang": "zh_cn", "user_id_type": "open_id"}
        if tok:
            p["page_token"] = tok
        d = client().get("/application/v6/applications", "列企业应用", **p)
        for a in d.get("app_list") or []:
            scopes = {s.get("scope") for s in a.get("scopes") or []}
            owner = a.get("owner") or {}
            if a.get("status") != 1 or owner.get("type") != OWN or a.get("create_source") == "base" or not scopes & IN_GROUP:
                skipped.append(a["app_id"])
                continue
            apps[a["app_id"]] = {"name": (a.get("app_name") or "").strip(), "desc": (a.get("description") or "").strip()[:120],
                                 "owner": owner.get("owner_id") or a.get("creator_id"), "hears": bool(scopes & HEARS_BOTS)}
        tok = d.get("page_token")
        if not d.get("has_more") or not tok:
            break
    return {"apps": apps, "skipped": skipped}


def refresh(force=False):
    """过期了才重拉；拉失败沿用旧名单。返回是否拉到了新的"""
    old = store.get_meta(META) or {}
    if not force and old.get("apps") and time.time() - (old.get("at") or 0) < TTL:
        return False
    if not _lock.acquire(blocking=False):
        return False
    try:
        data = fetch()
        if not data["apps"]:
            return False
        store.set_meta(META, {**data, "at": int(time.time())})
        return True
    except Exception as e:
        print(f"[智能体名单] 刷新失败：{e}", flush=True)
        return False
    finally:
        _lock.release()


def loop(interval=1800):
    while True:
        refresh()
        time.sleep(interval)


def entries():
    """[{app_id, name, desc, owner, hears_bots, met}]。met：跟 Odo 在同一个群里待过。
    名单里没有、但在群里见过的（外部公司的、应用列表不给的）也算上，这种不知道听不听得到别的机器人，hears_bots 是 None"""
    from . import directory
    data, met, people = store.get_meta(META) or {}, store.bot_names(), directory.users()
    me, out = store.odo_app_id(), []
    for app, a in (data.get("apps") or {}).items():
        if app != me:
            out.append({"app_id": app, "name": a["name"], "desc": a.get("desc") or None,
                        "owner": (people.get(a.get("owner")) or {}).get("name"), "hears_bots": a.get("hears"), "met": app in met})
    seen = {x["app_id"] for x in out} | set(data.get("skipped") or []) | {me}
    out += [{"app_id": k, "name": v, "desc": None, "owner": None, "hears_bots": None, "met": True}
            for k, v in met.items() if k.startswith("cli_") and k not in seen]
    return out


def _norm(s):
    return re.sub(r"\s+", "", s or "").lower()


def _rank(q, a):
    """0 全名一样；1 名字里的一段一样（小云 → 小云 · 财务）；2 名字里含；3 简介或主人的名字里含；None 对不上"""
    name = _norm(a["name"])
    if q == name:
        return 0
    if q in {_norm(x) for x in _SEP.split(a["name"])}:
        return 1
    if q in name:
        return 2
    return 3 if q in _norm(a["desc"]) or q in _norm(a["owner"]) else None


def _hits(query):
    q = _norm(query)
    got = [(r, a) for a in entries() for r in [_rank(q, a)] if r is not None] if q else []
    return sorted(got, key=lambda x: (x[0], not x[1]["met"], x[1]["name"]))


def _at():
    from .pending import _bj
    at = (store.get_meta(META) or {}).get("at")
    return _bj(at * 1000) if at else None


def search(query, limit=20):
    hits = _hits(query)
    out = {"query": query, "count": len(hits), "bots": [a for _, a in hits[:limit]], "list_at": _at()}
    if not out["list_at"]:
        out["note"] = f"全公司名单还没拉好，这里只有跟 {NAME} 同过群的，过几分钟再搜；没搜到不等于没有"
    elif len(hits) > limit:
        out["note"] = f"对上 {len(hits)} 个，只列了前 {limit} 个，换个更具体的词"
    return out


def _line(a):
    bits = [a["app_id"], a["name"], a["owner"] and f"{a['owner']}的", a["desc"] and a["desc"][:40], a["met"] and f"跟 {NAME} 同过群"]
    return "　".join(x for x in bits if x)


def pick(who):
    """chat-create --bot 给的名字或 cli_… 定成一个智能体。只认全名、或名字里完整的一段；对上不止一个、只是沾边的都不猜"""
    who = (who or "").strip()
    if who.startswith("cli_"):
        a = next((x for x in entries() if x["app_id"] == who), None)
        if not a:
            raise PickError(f"没有这个智能体，或者它停用了、不收群消息：{who}")
        return a
    hits = _hits(who)
    for rank in (0, 1):
        got = [a for r, a in hits if r == rank]
        if len(got) == 1:
            return got[0]
        if got:
            raise PickError(f"叫「{who}」的智能体有 {len(got)} 个，定下来是哪个再用它的 cli_…：\n" + "\n".join(_line(a) for a in got[:10]))
    near = "\n沾边的：\n" + "\n".join(_line(a) for _, a in hits[:5]) if hits else ""
    late = "" if _at() else "（全公司名单还没拉好，过几分钟再试）"
    raise PickError(f"没找到叫「{who}」的智能体{late}{near}")


def add_room(chat_id, apps, line=False):
    store.set_meta(ROOMS, {**(store.get_meta(ROOMS) or {}), chat_id: {"apps": apps, "at": int(time.time()), **({"line": True} if line else {})}})


def drop_room(chat_id):
    store.set_meta(ROOMS, {k: v for k, v in (store.get_meta(ROOMS) or {}).items() if k != chat_id})


def is_room(chat_id):
    return chat_id in (store.get_meta(ROOMS) or {})


def lines(app_id):
    """只有 Odo 和这个智能体的群"""
    return [k for k, v in (store.get_meta(ROOMS) or {}).items() if v.get("line") and v.get("apps") == [app_id]]


def is_line(chat_id):
    """群里只有 Odo 和一个智能体。后来有同事进来说过话的，不再当它说什么都是在跟 Odo 说"""
    return bool((store.get_meta(ROOMS) or {}).get(chat_id, {}).get("line")) and not store.db().execute(
        "SELECT 1 FROM messages WHERE chat_id=? AND sender_type='user' LIMIT 1", (chat_id,)).fetchone()


def line_app(chat_id):
    """只有 Odo 和它的群里，它是哪个应用（cli_…）"""
    return ((store.get_meta(ROOMS) or {}).get(chat_id, {}).get("apps") or [None])[0]


# 智能体先占个位、正文另发的：「Completed」「Working」「收到，我先帮你看一下，马上回复你。」「⏳ 收到，正在处理中...」。
# 占位大多是这几种；拿它当答案会报错结论，也白占一次来回
_STATUS = re.compile(r"(working|completed|thinking|processing|done)\W*", re.I)
_HOLD = re.compile(r"(我先|正在|还在|稍等).{0,24}(稍等|处理中|(马上|很快|稍后|尽快).{0,3}(回|答|给你|同步))")


def busy(text):
    t = re.sub(r"\s+", " ", text or "").strip()
    return bool(_STATUS.fullmatch(t)) or (len(t) <= 40 and not re.search(r"[?？]", t) and bool(_HOLD.search(t)))


def main(a):
    print(json.dumps(search(a.query), ensure_ascii=False, indent=1))
