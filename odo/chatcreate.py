"""建群：应用身份建一个私有群，Odo 自己是群主，所以一定在群里；只拉点了名的人，不自动加主人。建完读回成员核对。

同事要求了就建，不用先跟主人确认。
能按名字拉智能体（--bot，见 agentdir.py）。飞书不让机器人私聊机器人，要跟哪个智能体对话就建个小群 @ 它；
群里至少有一位同事，看得到它们在说什么。
"""
import hashlib
import time

from . import agentdir, store
from .botconfig import NAME
from .chatrename import MAX_LEN
from .feishu import FeishuError, client

MAX_BOTS = 5   # 飞书建群一次最多拉 5 个机器人


def create(name, members, flow, bots=()):
    name = (name or "").strip()
    members = list(dict.fromkeys(m.strip() for m in members if m.strip()))
    if not name or len(name) > MAX_LEN:
        raise ValueError(f"群名要 1–{MAX_LEN} 个字")
    if bots and not members:
        raise ValueError("拉智能体的群里至少要有一位同事（--member），一般是让你去问的那位")
    if not bots and len(members) < 2:
        raise ValueError("至少拉两个人；只有一个人直接私聊")
    bad = [m for m in members if not m.startswith("ou_")]
    if bad:
        raise ValueError(f"--member 要 open_id（ou_…）：{'、'.join(bad)}；拉智能体用 --bot")
    agents = list({a["app_id"]: a for a in map(agentdir.pick, bots)}.values())
    if len(agents) > MAX_BOTS:
        raise ValueError(f"一次最多拉 {MAX_BOTS} 个智能体")
    apps = [a["app_id"] for a in agents]
    c = client()
    # 同名同人当天重跑只会得到同一个群（飞书按 uuid 去重，10 小时内有效）
    key = hashlib.sha1("|".join([name, *sorted(members), *sorted(apps), time.strftime("%Y%m%d")]).encode()).hexdigest()[:32]
    try:
        chat_id = (c.create_chat(name, members, key, apps) if apps else c.create_chat(name, members, key))["chat_id"]
    except FeishuError as e:
        if not apps or e.code != agentdir.NOT_INVITABLE:
            raise
        raise ValueError(f"群没建：{'、'.join(a['name'] for a in agents)}{'里有' if len(agents) > 1 else ''}不让别的应用拉进群的，"
                         f"请{'、'.join(dict.fromkeys(a['owner'] or '它的主人' for a in agents))}自己建群，把它和 {NAME} 拉进来") from None
    if apps:
        agentdir.add_room(chat_id, apps)   # 先记下再读回：读回失败，它的回话也要接得到
    got = {m.get("member_id"): m.get("name") for m in c.chat_members(chat_id)}
    missing = [m for m in members if m not in got]
    try:
        store.register_chat(chat_id, "created", "group")
        store.update_chat(chat_id, name=name)
    except Exception:
        pass  # 本地库没登记上不影响群，下次 sync 会补
    out = {"chat_id": chat_id, "name": name, "members": got, "missing": missing, "ok": not missing, "flow": flow}
    return {**out, **_bots_in(c, chat_id, agents, missing)} if apps else out


def _bots_in(c, chat_id, agents, missing):
    """读回群里的机器人：@ 它要用 ou_…，群列表才给；列表里没有 cli_…，按名字对"""
    inside = {}
    for b in c.chat_bots(chat_id):
        inside.setdefault((b.get("bot_name") or "").strip(), []).append(b.get("bot_id"))
    out, lost = [], []
    for a in agents:
        ous = inside.get(a["name"]) or []
        if not ous:
            lost.append(a["name"])
            continue
        out.append({"name": a["name"], "app_id": a["app_id"], "open_id": ous.pop(0), "hears_bots": a["hears_bots"]})
    store.add_bots({k: b["name"] for b in out for k in (b["app_id"], b["open_id"])}, {})
    deaf = [b["name"] for b in out if b["hears_bots"] is False]
    r = {"bots": out, "missing_bots": lost, "ok": not missing and not lost}
    if deaf:
        r["note"] = f"{'、'.join(deaf)}没开「接收其他机器人 @」的权限，{NAME} @ 它收不到，要请群里的同事 @ 它"
    return r
