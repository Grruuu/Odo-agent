"""跟一个智能体单独说话的群：群里只有 Odo 和它，没有同事。

    python3 -m odo bot-line <名字或 cli_…> [--for <让你问的同事 ou_…>] --flow …

飞书不让机器人私聊机器人（230001），但没有同事的群能建，两边 @ 得到。一个智能体一个群，反复用，不每次新建。
让 Odo 问的那位自己已经拉过「他、它、Odo」的群，就用那个：都是他自己的事，不另开。

有的智能体不让别的应用拉进群（230003，各应用自己的设置）：不建群，回 chat_id=null，附上它和 Odo 已经同在的群、群里有谁。
已经同在的群放在最前面说，请同事建群放在最后：提示里只说「建个群拉进来就行」，就会照着请人再建一个。
它没说过话的群也算：同事刚建好、它还没开口的，只看聊天记录找不到。

这里只给出在哪个群、@ 谁；问什么由 Odo 接着 send-note。它在这种群里说的话都算在回 Odo，见 grouppending._bot_calls。
"""
import hashlib
import json
import time

from . import agentdir, groups, runs, store
from .botconfig import NAME
from .feishu import FeishuError, client

GONE = {232006, 232009, 232011}   # 群号不对、群解散了、Odo 不在群里：这个群用不了了，重建
QUIET_DAYS, QUIET_MAX = 14, 10    # 它没说过话的群，只翻最近新进的、让 Odo 问的那位说过话的，各最多这么多个（一个群要调一次飞书）
NAMES_MAX = 15                    # 群里有谁最多列这么多个名字


class Deaf(ValueError):
    """它收不到别的机器人 @"""


class Shut(ValueError):
    """它不让别的应用拉进群"""
    def __init__(self, agent, shared):
        owner = agent["owner"] or "它的主人"
        if shared is None:
            how = "已经同在的群这会儿没查全，不是没有：过几分钟再跑一次，先别请人建群"
        elif shared:
            how = (f"你们已经同在 {len(shared)} 个群：{'、'.join(g['name'] or g['chat_id'] for g in shared)}。要问的事群里的人（members）都看得，就去那里 @ 它，"
                   f"不用另建群；不方便让他们看到的，才请{owner}建个群把它和 {NAME} 拉进来")
        else:
            how = f"也没有已经同在的群，请{owner}建个群把它和 {NAME} 拉进来"
        super().__init__(f"{agent['name']}不让别的应用拉它进群，没有新建群。{how}")
        self.shared = shared


def _ou_in(c, chat_id, agent):
    """它在不在这个群里：在就返回 @ 它要用的 ou_…"""
    try:
        bots = c.chat_bots(chat_id)
    except FeishuError as e:
        if e.code in GONE:
            return None
        raise
    pairs = store.chat_bot_ids(chat_id)[1]
    same = [b.get("bot_id") for b in bots if (b.get("bot_name") or "").strip() == agent["name"]]
    return next((ou for ou in same if pairs.get(ou) == agent["app_id"]), None) or next((ou for ou in same if ou not in pairs), None)


def _ids(agent):
    """它在聊天记录里可能用的发送人编号：cli_… 和各个 ou_…（按名字，重名的也在里面）"""
    return [k for k, v in store.bot_names().items() if v == agent["name"]] + [agent["app_id"]]


def _shared(c, agent):
    """它说过话、Odo 也还在的群，最近说话的在前：(群号, 群信息, @ 它要用的 ou_…)"""
    ids = _ids(agent)
    for (cid,) in store.db().execute(f"""SELECT chat_id FROM messages WHERE sender_type IN ('app','bot') AND sender_id IN ({','.join('?' * len(ids))})
                                         GROUP BY chat_id ORDER BY MAX(create_time) DESC LIMIT 10""", ids).fetchall():
        ch = store.chat(cid) or {}
        if ch.get("chat_mode") == "p2p" or ch.get("dissolved_at") or groups.mention(cid) != "anyone":
            continue
        ou = _ou_in(c, cid, agent)
        if ou:
            yield cid, ch, ou


def _quiet(c, agent, asker):
    """它在、但还没说过话的群，新进的在前。返回（[(群号, 群信息, @ 它要用的 ou_…)], 有没有哪个群没查成）"""
    d = store.db()
    me = d.execute("SELECT DISTINCT sender_id FROM messages WHERE sender_type='bot' AND json_extract(raw, '$.sender.id')=?", (agent["app_id"],))
    known = {r[0] for r in me if (r[0] or "").startswith("ou_")}   # 同一个机器人在哪个群都是同一个 ou_…
    alone = sum(a["name"] == agent["name"] for a in agentdir.entries()) == 1
    ids = list({*_ids(agent), *known})
    spoke = {r[0] for r in d.execute(f"SELECT DISTINCT chat_id FROM messages WHERE sender_type IN ('app','bot') AND sender_id IN ({','.join('?' * len(ids))})", ids)}
    new = d.execute("SELECT chat_id FROM chats WHERE chat_mode='group' AND added_at>? ORDER BY added_at DESC LIMIT ?", (time.time() - QUIET_DAYS * 86400, QUIET_MAX))
    his = d.execute("SELECT chat_id FROM messages WHERE sender_id=? GROUP BY chat_id ORDER BY MAX(create_time) DESC LIMIT ?", (asker or "", QUIET_MAX))
    out, missed = [], False
    for cid in dict.fromkeys(r[0] for r in [*new, *his]):
        ch = store.chat(cid) or {}
        if cid in spoke or ch.get("chat_mode") != "group" or ch.get("dissolved_at") or groups.mention(cid) != "anyone" or agentdir.is_line(cid):
            continue
        try:
            bots = c.chat_bots(cid)
        except FeishuError as e:
            missed = missed or e.code not in GONE
            continue
        same = [b.get("bot_id") for b in bots if (b.get("bot_name") or "").strip() == agent["name"]]
        ou = next((x for x in same if x in known), None) or (same[0] if len(same) == 1 and alone and not known else None)   # 有重名的认不准就不算
        if ou:
            out.append((cid, ch, ou))
    return out, missed


def _his_own(c, asker, rows):
    """asker 自己拉的「他、它、Odo」三个的群"""
    for cid, _, ou in rows:
        if len(c.chat_bots(cid)) == 2 and {m.get("member_id") for m in c.chat_members(cid)} == {asker}:
            return cid, ou
    return None, None


def _describe(c, rows, asker):
    """已经同在的群，挑哪个去问看这几样：让 Odo 问的那位在不在、群里有谁。他在的在前，人少的在前"""
    out = []
    for cid, ch, ou in rows:
        try:
            people = c.chat_members(cid)
        except FeishuError:
            people = None
        g = {"chat_id": cid, "name": ch.get("name"), "at": ou, "people": None if people is None else len(people),
             "members": [m.get("name") for m in (people or [])[:NAMES_MAX]]}
        if asker:
            g["asker_in"] = None if people is None else asker in {m.get("member_id") for m in people}
        out.append(g)
    return sorted(out, key=lambda g: (not g.get("asker_in"), g["people"] is None, g["people"] or 0))


def open_line(who, flow, asker=None):
    agent = agentdir.pick(who)
    out = {"agent": agent["name"], "app_id": agent["app_id"], "owner": agent["owner"]}
    if agent["hears_bots"] is False:
        raise Deaf(f"{agent['name']}没开「接收其他机器人 @」的权限，{NAME} 在哪个群 @ 它都收不到，请{agent['owner'] or '它的主人'}去问它")
    c = client()

    def his(rows):
        cid, ou = _his_own(c, asker, rows)
        if cid:
            agentdir.add_room(cid, [agent["app_id"]])   # 他也在群里：引用 Odo 才算回 Odo，不是说什么都算
            return {**out, "chat_id": cid, "at": ou, "people": [asker], "new": False}
    got = his(_shared(c, agent)) if asker else None
    if got:
        return got
    for cid in agentdir.lines(agent["app_id"]):
        ou = _ou_in(c, cid, agent)
        if ou:
            return {**out, "chat_id": cid, "at": ou, "people": [], "new": False}
        agentdir.drop_room(cid)
    quiet, missed = _quiet(c, agent, asker)
    got = his(quiet) if asker else None   # 他刚建好、它还没说过话的
    if got:
        return got
    name = f"{NAME} × {agent['name']}"
    key = hashlib.sha1(f"bot-line|{agent['app_id']}|{store.now() // 3600}".encode()).hexdigest()[:32]   # 一小时内重跑只会得到同一个群
    try:
        cid = c.create_chat(name, [], key, [agent["app_id"]])["chat_id"]
    except FeishuError as e:
        if e.code != agentdir.NOT_INVITABLE:
            raise
        try:
            shared = _describe(c, [*_shared(c, agent), *quiet], asker) or (None if missed else [])
        except FeishuError:
            shared = None   # 这会儿没查到，不是没有；拉不进来这件事照说
        raise Shut(agent, shared) from None
    agentdir.add_room(cid, [agent["app_id"]], line=True)
    try:
        store.register_chat(cid, "created", "group")
        store.update_chat(cid, name=name)
    except Exception:
        pass  # 本地库没登记上不影响群，下次 sync 会补
    ou = _ou_in(c, cid, agent)
    if not ou:
        raise ValueError(f"群建了（{cid}），但{agent['name']}没拉进来，这次没法直接问它，去找{agent['owner'] or '它的主人'}")
    store.add_bots({agent["app_id"]: agent["name"], ou: agent["name"]}, {})
    return {**out, "chat_id": cid, "at": ou, "people": [], "new": True, "flow": flow}


def main(a):
    try:
        print(json.dumps(open_line(a.who, a.flow, a.asker), ensure_ascii=False))
    except (Deaf, Shut) as e:
        runs.not_applicable(e)
        print(json.dumps({"chat_id": None, "why": str(e), **({"shared": e.shared} if isinstance(e, Shut) else {})}, ensure_ascii=False))
