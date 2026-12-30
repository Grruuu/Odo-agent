"""群登记表：每个群 Odo 听什么、谁说的算、办什么、在哪说，都在 groups.json。

以前散在 grouppending.py 的五六个常量、codex/group-chat.md 和各 SOP 里，加一种情况就多一个常量。现在分四类：

  A 被叫到   mention：anyone 谁 @Odo 都接，staff 只认公司同事（外部群），owner 只认主人；引用 Odo 的话一律接。没登记的群按 anyone（新拉进的群谁 @ 都接，sync 发现时私聊主人群名和 chat_id，要改再写进这里）。
             anyone 的群里别的智能体 @Odo 也接，没有同事说话时连着最多 3 次（grouppending._bot_round）；staff / owner 的不接
  B 流程     type=flow：流程里某个人说了某句话，不用 @ 就接。Odo 正跟着的事优先用在办的 --watch（todos.py），这里只放没有在办的
  C 固定任务 type=fixed：指定的群、指定的人发了文件或关键词，不用 @ 就办，在群里照「收到 → DONE」收尾
  D 主动发现 type=discover：群里有人派活给某个运营、而且是 Odo 会办的事。只在那个运营（dm）的私聊里办到闭环，群里不说话

rules 每条（写了的条件全部满足才算）：
  id / type / on        名字、哪一类、开没开
  since                 北京时间；这之前的消息不算（新开的规则不去捞旧消息）
  from / mentions       谁发的 / @ 了谁里的任何一个（open_id；owner 是主人）
  no_mentions           这条不能 @ 任何人（别家机器人的通知带 @ 的，是在回某个同事）
  from_app              别家机器人发的：历史同步里是 app_id（cli_…），实时推送里是 open_id（ou_…，sender_type=bot），两个都要写；写了它的规则只认这几个机器人，没写的只认人
  not_from / called     谁发的不算 / 没 @ 但正文里叫了名字（正则）也算 mentions
  msg_type / not_type   消息类型
  text / not_text       正文（去掉 @ 占位和标签）要匹配 / 不能匹配的正则
  parent_from / parent_text   引用的那条是谁发的 / 正文要匹配什么
  wait_min              发出后这么多分钟、该答的人还没接才算
  max_age_min           超过这么多分钟就不接了
  fill                  帖子里有空着没填的才算：{key, empty, value} 三个正则，按 key（如单号）切段，段里匹配 empty 的算缺；
                        等 wait_min 分钟，群里后来的消息（谁发的都算）给出了 value 的不算缺，全补上了就不叫
  label / duty / sop    给 Codex 看：为什么叫它、要办什么、照哪份办
  dm                    discover 才有：在谁的私聊里办
  same_as               [群, 规则 id]：跟那条一样

群上写 "open": {"since": 北京时间}：不用 @ 也看，since 之前的消息不算。同事没 @ 任何人的话都给 Codex 看，是不是在跟 Odo 说由它判断；
  @ 了别人的、纯情绪的、主人自己没 @Odo 的不看。别的智能体话里叫到 Odo 的名字也接，跟真的 @ 一起算，没有同事说话时连着最多 3 次。只给内部群、mention 是 anyone 的用
群上写 "speak": "confirm"：默认不说话。只有主人本人当条 @Odo、或引用 Odo 的消息才直接回；别人 @Odo 的拟好了先私聊他确认，别的一律不接，见 silentgroup.py
  再写 "free": {"from", "to"}（北京时间到秒）：这段时间里发的、跟 Odo 有关的消息可以直接引用回，不逐条确认；到点自动恢复，见 silentgroup.free
群上还可以写 bots：{app_id: 名字}，给 Codex 看的上下文里别家机器人显示成这个名字，不显示成 Odo
"""
import datetime
import json
import os
import re

FILE = os.environ.get("ODO_GROUPS_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "groups.json")
BJ = datetime.timezone(datetime.timedelta(hours=8))
_cache = {}
_AT = re.compile(r"@_user_\d+|@_all")
_TAG = re.compile(r"</?(p|b|i|u|at)\b[^>]*>")


def all_groups():
    mtime = os.path.getmtime(FILE)
    if _cache.get("mtime") != mtime:
        with open(FILE, encoding="utf-8") as f:
            data = json.load(f)
        for g in data.values():
            g["rules"] = [_resolve(data, r) for r in g.get("rules") or []]
        _cache.update(mtime=mtime, data=data)
    return _cache["data"]


def _resolve(data, r):
    if not r.get("same_as"):
        return r
    cid, rid = r["same_as"]
    return next(x for x in data[cid]["rules"] if x.get("id") == rid)


def get(chat_id):
    return all_groups().get(chat_id) or {}


def mention(chat_id):
    """谁 @Odo 算数：anyone / staff / owner"""
    return get(chat_id).get("mention") or "anyone"


def open_to(row):
    """这条所在的群是不是不用 @ 也看（open），而且这条是放开之后发的"""
    g = get(row["chat_id"])
    return bool(g.get("open")) and (g.get("mention") or "anyone") == "anyone" and int(row["create_time"] or 0) >= since_ms(g["open"])


def rules(chat_id):
    return [r for r in get(chat_id).get("rules") or [] if r.get("on")]


def rule(chat_id, rid):
    return next((r for r in get(chat_id).get("rules") or [] if r.get("id") == rid), None)


def duties(chat_id):
    """这个群开着的固定任务和流程，一句话（给 Codex 的开场）"""
    return "、".join(dict.fromkeys(r["duty"] for r in rules(chat_id) if r["type"] != "discover" and r.get("duty")))


def plain(text):
    return _TAG.sub("", _AT.sub("", text or "")).strip()


def since_ms(r):
    s = r.get("since")
    return int(datetime.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=BJ).timestamp() * 1000) if s else 0


def _segments(f, text):
    """按 key 切开：[(key, 到下一个 key 之前的正文)]"""
    ms = list(re.finditer(f["key"], text or ""))
    return [(m.group(0), text[m.end():n.start() if n else len(text)]) for m, n in zip(ms, ms[1:] + [None])]


def unfilled(f, text):
    """帖子里还空着的 key，按出现的先后"""
    return list(dict.fromkeys(k for k, seg in _segments(f, text) if re.search(f["empty"], seg)))


def filled(f, text):
    """这条消息里给出了值的 key"""
    return {k for k, seg in _segments(f, text) if re.search(f["value"], seg)}


def hit(r, row, text, mention_ids, owner, parent=None):
    """parent()：返回 (引用那条谁发的, 正文)，没有引用返回 None。时间类条件（wait_min、max_age_min）在 grouppending 里看"""
    ids = lambda xs: {owner if x == "owner" else x for x in xs} - {None}  # noqa: E731
    if int(row["create_time"] or 0) < since_ms(r):
        return False
    if (row["sender_type"] in ("app", "bot")) != bool(r.get("from_app")):
        return False  # 写了 from_app 的规则只认那几个机器人，没写的只认人
    if r.get("from_app") and row["sender_id"] not in r["from_app"]:
        return False
    if r.get("from") and row["sender_id"] not in ids(r["from"]):
        return False
    if row["sender_id"] in ids(r.get("not_from") or []):
        return False
    if r.get("no_mentions") and set(mention_ids) - {None}:
        return False
    if r.get("mentions") and not (ids(r["mentions"]) & set(mention_ids)) and not (r.get("called") and re.search(r["called"], text or "")):
        return False
    if r.get("msg_type") and row["msg_type"] not in r["msg_type"]:
        return False
    if row["msg_type"] in (r.get("not_type") or []):
        return False
    t = plain(text)
    if r.get("text") and not re.search(r["text"], t):
        return False
    if r.get("not_text") and re.search(r["not_text"], t):
        return False
    if r.get("fill") and not unfilled(r["fill"], t):
        return False
    if r.get("parent_from") or r.get("parent_text"):
        p = parent() if parent else None
        if not p or (r.get("parent_from") and p[0] not in ids(r["parent_from"])):
            return False
        if r.get("parent_text") and not re.search(r["parent_text"], plain(p[1])):
            return False
    return True
