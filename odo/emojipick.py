"""Odo 用的表情跟同事学、别老重复。

表情按意思分组（FAMILIES，主人 12-13 看图定的），同一组里互相能换。Odo 不管是正文里写的 `:NAME:`，
还是贴在消息下面的，都在组里挑一个：
- 避开这个会话最近用过的几个（RECENT_AVOID）；
- 大家常用的权重高，对方本人常用的更高（贴表情记录 msg_reactions + 正文里夹的），黄豆脸再乘 FACE_W。

    pick("thanks", chat_id="oc_x", person="ou_y")   # -> "LOVE" / "ThanksFace" / ...
    vary("THANKS", chat_id=...)                       # 名字所在组里重挑；不在任何组的原样返回
    vary_text("谢谢你指路 :THANKS:", chat_id=...)     # 正文里的 :NAME: 逐个重挑

停用的（双手合十、抱拳、比心、鼓掌、肌肉、碰拳、OK 手势、黄色的赞……，主人 12-10、12-13、12-14，名单 emotion.BANNED）不在任何组里，
写了会换成同类的。黄豆脸（FACES）多挑一些（主人 12-13）。
"""
import random
import re
import time

from . import store

FAMILIES = {
    "thanks": ["LOVE", "HEART", "YouAreTheBest", "ThanksFace", "ThanksHoldingBoard", "SaluteFace"],   # 谢谢 / 辛苦啦 / 谢谢指路
    "got": ["Get", "OK", "DarkThumbsup", "LGTM", "SaluteFace"],              # 明白啦 / 记下啦 / 收到
    "onit": ["OnIt", "GoGoGo", "SaluteFace"],                                   # 好嘞我去办 / 马上
    "done": ["DONE", "CheckMark", "YEAH"],                                      # 改好了 / 已下推
    "news": ["PARTY", "CLAP", "Partying", "YEAH", "JubilantRabbit", "FIREWORKS"],   # 签收啦 / 通过了
    "found": ["PROUD", "WITTY", "SHOWOFF", "WOW"],                              # 问到啦 / 找到啦 / 翻完啦
    "oops": ["FACEPALM", "EMBARRASSED", "DULL", "WHIMPER"],                     # 不好意思 / 是我搞错了
    "laugh": ["LOL", "LAUGH", "BLUSH", "CHUCKLE", "TRICK", "JOYFUL"],           # 哈哈
    "shy": ["SHY", "LOVE", "XBLUSH", "Delighted"],                              # 被夸
    "praise": ["YouAreTheBest", "DarkThumbsup", "PRAISE", "AWESOMEN", "Hundred", "Trophy", "RoarForYou"],   # 夸人
    "love": ["LOVE", "HEART", "ROSE", "OBSESSED", "RAINBOWPUKE"],
    "cheer": ["GoGoGo", "Fire", "RoarForYou"],                                  # 加油
    "comfort": ["HUG", "COMFORT", "BubbleTea"],                                 # 安慰
    "sad": ["TEARS", "CRY"],                                                    # 泪奔、泣不成声
    "yes": ["Yes"],                                                             # 对、是的：查清了，回个「对」就够（主人 12-28 收）
    "checkin": ["JIAYI"],                                                       # 对方说查完回 +1：查完点 +1 报到（主人 12-28 收）
    "look": ["GLANCE"],
    "dark": ["BLACKFACE"],                                                      # 新月脸
    "wait": ["OneSecond"],
}
# 黄豆脸：同组里多挑
FACES = frozenset("""
LOVE ThanksFace ThanksHoldingBoard SaluteFace Get LGTM OnIt GoGoGo DONE YEAH CLAP Partying PROUD WITTY SHOWOFF WOW
FACEPALM EMBARRASSED WHIMPER LOL LAUGH BLUSH CHUCKLE TRICK JOYFUL SHY XBLUSH Delighted PRAISE OBSESSED HUG COMFORT
TEARS CRY OneSecond
""".split())
# 一个表情在几组里都有时，写它的名字按哪组换；停用的（emotion.BANNED）也在这里归组
FAMILY_OF = {"SaluteFace": "got", "YEAH": "news", "THANKS": "thanks", "SALUTE": "thanks", "FINGERHEART": "thanks", "SHAKE": "thanks",
             "APPLAUSE": "praise", "MUSCLE": "cheer", "FISTBUMP": "cheer", "HIGHFIVE": "news", "OKHand": "got",
             "THUMBSUP": "got", "LightThumbsup": "got", "MediumLightThumbsup": "got",
             "MediumThumbsup": "got", "MediumDarkThumbsup": "got"}
for _f, _members in FAMILIES.items():
    for _e in _members:
        FAMILY_OF.setdefault(_e, _f)

RECENT_AVOID = 3       # 这个会话最近用过的几个不再挑
PERSON_W, TEAM_W, FACE_W = 4.0, 2.0, 3.0
_CACHE_TTL = 600
_cache = {}


def _counts(person=None):
    """大家（person=None）或某人贴过的表情次数，10 分钟缓存。"""
    key = person or "*"
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        q = "SELECT emoji_type, COUNT(*) FROM msg_reactions WHERE operator_type='user' AND COALESCE(deleted,0)=0"
        args = ()
        if person:
            q += " AND operator_id=?"
            args = (person,)
        rows = store.db().execute(q + " GROUP BY 1", args).fetchall()
        c = {r[0]: r[1] for r in rows}
    except Exception:
        c = {}
    _cache[key] = (time.time() + _CACHE_TTL, c)
    return c


def recent(chat_id, n=8):
    """这个会话里 Odo 最近用过的表情（新的在前）：贴的 + 发的正文里夹的。"""
    if not chat_id:
        return []
    from . import emotion
    db = store.db()
    got = []
    try:
        for r in db.execute("""SELECT e.emoji_type, e.at FROM emotions e JOIN messages m ON m.message_id=e.message_id
                               WHERE m.chat_id=? AND e.emoji_type IS NOT NULL ORDER BY e.at DESC LIMIT ?""", (chat_id, n)):
            got.append((r[1] or 0, [r[0]]))
        for r in db.execute("""SELECT content, sent_at FROM sends WHERE (chat_id=? OR receive_id=?) AND error IS NULL
                               ORDER BY id DESC LIMIT ?""", (chat_id, chat_id, n)):
            codes = emotion.codes_in(r[0] or "")
            if codes:
                got.append((r[1] or 0, list(reversed(codes))))
    except Exception:
        return []
    got.sort(key=lambda x: -x[0])
    return [e for _, es in got for e in es][:n]


def peer_of(chat_id):
    """单聊的对方 open_id（群聊返回 None）。"""
    if not chat_id:
        return None
    if chat_id.startswith("ou_"):
        return chat_id
    try:
        r = store.db().execute("SELECT peer_open_id FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
        return r[0] if r else None
    except Exception:
        return None


def weights(members, person=None):
    team, mine = _counts(), _counts(person) if person else {}
    tmax = max([team.get(e, 0) for e in members] + [1])
    pmax = max([mine.get(e, 0) for e in members] + [1])
    return [(1.0 + TEAM_W * team.get(e, 0) / tmax + PERSON_W * mine.get(e, 0) / pmax) * (FACE_W if e in FACES else 1.0)
            for e in members]


def pick(family, chat_id=None, person=None, rng=None, avoid=()):
    members = FAMILIES.get(family)
    if not members:
        return None
    if len(members) == 1:
        return members[0]
    used = set(recent(chat_id)[:RECENT_AVOID]) | set(avoid)
    cands = [e for e in members if e not in used] or [e for e in members if e not in set(avoid)] or members
    return (rng or random).choices(cands, weights=weights(cands, person))[0]


def vary(emoji_type, chat_id=None, person=None, rng=None):
    """在 emoji_type 所在的组里重挑；不在任何组的原样返回。"""
    fam = FAMILY_OF.get(emoji_type)
    return pick(fam, chat_id, person, rng) if fam else emoji_type


_CODE_RX = re.compile(r":([A-Za-z0-9_]+):")


def vary_text(text, chat_id=None, person=None, rng=None):
    """正文里每个 `:NAME:` 在它的组里重挑（发出去之前调）。不认识的、不在组里的不动。"""
    if not text or ":" not in text:
        return text
    person = person or peer_of(chat_id)
    taken = []

    def sub(m):
        fam = FAMILY_OF.get(m.group(1))
        if not fam:
            return m.group(0)
        e = pick(fam, chat_id, person, rng, avoid=taken)
        taken.append(e)
        return f":{e}:"
    return _CODE_RX.sub(sub, text)
