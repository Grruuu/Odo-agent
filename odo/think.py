"""发之前先想：思考卡。

手册里一直写着「想完再往下想几层」「一次只说一件」，Codex 读了却常常直接答所问、或者一口气甩一堆。
所以把「想」做成发送前必须走的一步：回运营之前先写四行——他真正要办成什么、下一步会卡在哪、
他没问但查到依据该知道的、这次只说哪一件（其余的排着）。send-note / send-card 发现这段对话 45 分钟内
没有思考卡就退出码 6，不发。卡片留在会话库里，带教时能看到它当时怎么想的、哪一层没想到。

    python3 -m odo think --to <chat_id> --need "…" --block "…" --unasked "…" --say "…"

只管 Codex 对同事说的、40 字以上的消息（各系统的 <系统>.reply、odo.reply、群里回话、odo.ponder，全局都管）；「好嘞记下了」这类收尾短句、发给主人的、
排着晚点发的（发的时候已经想过了）不管。
"""
import os
import sys

from . import store

FIELDS = (("need", "他真正要办成什么"), ("block", "下一步会卡在哪"), ("unasked", "他没问、但有依据该知道的（没有就写「无」）"),
          ("say", "这次只说哪一件；其余的排着（用 --later-min）还是不说"))
# 对方前几天答过的事不要再拿去问。要对方拍板 / 补信息之前，先写查过哪儿、为什么还得问
ASKING = ("ask_decision", "ask_info")
CHECKED_HINT = ("要问对方之前先自己找答案，--checked 写查过哪儿、为什么还得问："
                "已定的事（decision list --who）、开发需求（dev show）、他 7 天以上的原话（digest --person … --days 14）、在办进展。"
                "他定过规则的就照规则做、说一句照哪条办的，别把你观察到的另一种做法拿去让他选")
FRESH = 45 * 60
SHORT = 40
KEEP = 20


def _key(chat):
    return f"think:{chat}"


def _chat_of(to):
    from .later import _chat_of
    return _chat_of(to)


def save(to, owner, intent=None, confirmed_by=None, checked=None, kind=None, work=None, must_self=None, past=None, **parts):
    missing = [label for name, label in FIELDS if not (parts.get(name) or "").strip()]
    if missing:
        raise ValueError("思考卡每一行都要写：" + "、".join(missing))
    if intent in ASKING and len((checked or "").strip()) < 8:
        raise ValueError(CHECKED_HINT)
    if intent:
        from . import semantic
        if intent not in semantic.INTENTS:
            raise ValueError("intent 只能是：" + " / ".join(semantic.INTENTS))
    from . import triage
    kind = triage.validate_kind(kind)
    chat = _chat_of(to)
    if intent in ASKING:
        from . import leave
        stop = leave.ask_gate(chat, must_self, past)
        if stop:
            raise ValueError(stop)
    card = {name: parts[name].strip()[:500] for name, _ in FIELDS}
    if intent:
        card["intent"] = intent
    if kind:
        card["kind"] = kind
    if (work or "").strip():
        card["work"] = work.strip()[:300]
    if (checked or "").strip():
        card["checked"] = checked.strip()[:500]
    if (must_self or "").strip():
        card["must_self"] = must_self.strip()[:300]
    if (past or "").strip():
        card["past"] = past.strip()[:300]
    if (confirmed_by or "").strip():
        card["confirmed_by"] = confirmed_by.strip()[:200]
    card.update(at=store.now(), owner=owner or "")
    cards = ([card] + (store.get_meta(_key(chat)) or []))[:KEEP]
    store.set_meta(_key(chat), cards)
    if kind or (work or "").strip():
        triage.record_run(store.current_run() or os.environ.get("ODO_RUN") or "", kind=kind, work=work, intent=intent, chat=chat)
    return {"chat": chat, "saved": True, "card": card}


def latest(to, now=None):
    cards = store.get_meta(_key(_chat_of(to))) or []
    return cards[0] if cards and int(now or store.now()) - int(cards[0].get("at") or 0) <= FRESH else None


def needed(cmd, flow, text, who, to):
    """这条要不要先有思考卡"""
    if who != "codex" or cmd not in ("send-note", "send-card") or os.environ.get("ODO_DEFERRED") == "1":
        return False
    f = flow or ""
    # 全局：各系统回人的 <系统>.reply、没归到系统的人 odo.reply、群里回话、离线琢磨 odo.ponder
    talking = ".reply" in f or f.endswith(".ponder")
    if not talking or f.endswith(".edit") or f.startswith("odo.reflect"):
        return False
    me = {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}
    if to in me:
        return False
    return len((text or "").strip()) > SHORT


def gate(a, text):
    from . import owner
    if not needed(getattr(a, "cmd", None), getattr(a, "flow", None), text, owner.current(), getattr(a, "to", None)):
        return
    if latest(a.to):
        return
    print("发之前先想一下：这段对话 45 分钟内还没有思考卡。先跑\n"
          f"  python3 -m odo think --to {a.to} --need \"他真正要办成什么\" --block \"下一步会卡在哪\" "
          "--unasked \"他没问但该知道的（没有写「无」）\" --say \"这次只说哪一件，其余排着还是不说\""
          "（要问他的，再加 --intent ask_decision|ask_info --checked \"问之前查过哪儿、为什么还得问\"）\n"
          "想完再发；这条消息只写 --say 那一件。", file=sys.stderr)
    sys.exit(6)
