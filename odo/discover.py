"""回完一条后的发掘复查。

手册早写了「对方提到 Odo 还没接的功能要登记开发需求」「聊天里摸出能反复用的办法要提议收录」，
但 Codex 回消息时忙着把眼前的事办完，常常顺手一句「还没接」就结束（「我这边还没接企业微信～」）。
所以不靠它记得：代回进程每回完一条，按这一轮 Odo 实际发出去的话和对方说的话看一眼——

  - cant：Odo 说了「还没接 / 做不了 / 只能你自己去点」，这一轮却没 dev add / dev plus；
  - recur：对方提的是「以后 / 每次 / 签收了提醒我」这种能反复用的要求，这一轮却没提议或优化能力，也没登记开发需求；
  - ask：对方问「是你帮我 X 吗 / 还是要我自己」，机器人回的却是「这步你来就行」「你在系统里下载……发群」，这一轮没登记
    （他要的「替我发群」没变成开发需求：那句话不在 CANT 里，在办的轮次也不复查，他那条又被下一轮当成「已经回过」）；
  - untold：这一轮在这个会话登记了开发需求，机器人的话里却没说在开发、做好会告诉他（对方追问「为什么你不能代办」才知道）。

命中就在同一段 Codex 对话里追问一轮，让它补登记，或者写明为什么不用。

    python3 -m odo discover-check --chat oc_… --since 1795600000     # 服务端上查：这段时间 Odo 发了什么、登记了什么（JSON）
"""
import json
import re

from . import botconfig, store

CANT = re.compile(
    r"还没(接|接入|接通|对接|打通|开通|这个功能)|没(接|对接|接入)(过)?(企业微信|企微|微信|钉钉|这个)|"
    r"暂时(还)?(不能|没法|做不了|接不了|办不了|不支持|帮不了)|(做|办|接|弄)不了|没(办)?法(帮你|替你|直接|自动)|"
    r"不支持|没有(这个)?(权限|入口|接口|工具)|(得|要|需要)(你|您)(本人|自己)(去|在|进|点)|只能(你|您)(本人|自己)|"
    r"发过的?截个?图给我|把[^，。？?！!]{0,12}截图发我|"
    r"去[^，。？?！!]{0,12}(后台|系统|网页)导(出|一下|个|份|明细)|"
    r"自己在[^，。？?！!]{0,12}(发|删|改|取消|反审核|点|回|填|导|弄)|"
    r"麻烦用平时的邮件|先在ERP(取消|反审核|改)|复制(这段|上面|下面)?(发给|去发)|"
    r"自己(进|去)(系统|后台|表里|ERP|CRM|邮箱)|"
    r"你在(CRM|邮箱|后台|ERP|表里)[^，。？?！!]{0,6}(发|回|改|删|点|导|取消)就行|"
    r"等(你|您)(发|改|取消|删|导|回)完(告诉|发)我|"
    r"(这步|这一步|剩下的?|后面的?|这个)(就|还是)?(你|您)来|(你|您)来(就行|就好|吧|操作)|由(你|您)(本人|自己)?(来|去)?(发|点|操作|提交)|"
    r"(你|您)[^，。？?！!]{0,20}(一起|自己)?发(到)?群(里)?(就行|就好|吧)?$")
# 对方问「你能不能替我做 / 还是我自己来」：他已经说了要机器人替他做
_ME = "odo|Odo|" + re.escape(botconfig.NAME)
ASK = re.compile(rf"(是|能|可以|会)[^，。？?！!]{{0,4}}(你|{_ME})[^，。？?！!]{{0,4}}(帮|替)(我|我们)[^？?]{{0,30}}(吗|么|嘛|？|\?)|"
                 rf"还是(需要|要|得)?(我|我们)(自己|来)|(你|{_ME})(能|可以|会)不(能|可以|会)[^，。？?！!]{{0,4}}(帮|替)|"
                 rf"能不能(帮|替)(我|我们)|(^|[，。！!\s])@?({_ME})?\s*(帮|替)(我|我们)(把|发|做|弄|建|提交|作废|取消|改|删|填|上传|下推|操作)|(你|{_ME})(能|可以|会)?(帮|替)(我|我们)[^，。？?！!]{{0,16}}(吗|么|嘛|？|\?)")
# 机器人把这步交回给他：「你在系统里下载……发群」「你点一下提交」
HANDBACK = re.compile(r"(?<![替帮给跟和])(你|您)[^，。？?！!\n]{0,12}(下载|复制|点|发到?群|发给|提交|上传|填|操作|登记|作废|取消)|"
                      r"(你|您)来|(得|要|需要)(你|您)")
RELAY = re.compile(
    r"(找|让|请)[^，。？?！!]{0,10}(去|在|到)?(ERP|后台|系统)[^，。？?！!]{0,10}(审|调|绑|取消|反审核|点|改|导)|"
    r"(调一下|调到|转到)虚拟仓|绑[^，。？?！!]{0,6}仓库|亚马逊后台[^，。？?！!]{0,8}截图")
RECUR = re.compile(
    r"以后|每次|每天|每周|每个月|定期|自动|一直(帮|盯|跟)|"
    r"(签收|到了|妥投|发出|发货|回复)[^，。？?！!]{0,8}(提醒|告诉|通知|说一声)|"
    r"提醒我|通知我|帮我(盯|跟进|看着)|(可以|能不能|能否)[^，。？?！!]{0,12}(跟进|盯|提醒)")
# 「已交给主人查，查到会回群」「核好后回群」已经说清楚了，不再追问——交给主人查 / 核、回群也算说过
TOLD = re.compile(r"开发|(交给|让|请)[^，。？?！!]{0,8}主人[^，。？?！!]{0,8}(做|加|弄|查|核|改|修|处理)|"
                  r"主人[^，。？?！!]{0,6}(在做|做好|在查|会查|在核|会核|在改|会改|在修|会修)")
TOLD_BACK = re.compile(r"(好了|做好|弄好|做完|上线|可以用了|能用了|查到|查好|查完|核好|核完|改好|修好)[^。？?！!\n]{0,14}"
                       r"(告诉|通知|叫你|喊你|戳你|跟你说|找你|回群|回你|群里说|同步(给)?你)")
SKIP_REASONS = {"reflect", "owner_followup", "owner"}  # 主人本人、复盘回话不查


def triggers(odo_texts, user_texts):
    """返回 [(类型, 命中的那句)]"""
    out = []
    for t in odo_texts:
        if CANT.search(t or ""):
            out.append(("cant", t))
            break
    if not out and any(ASK.search(t or "") for t in user_texts):
        for t in odo_texts:
            if HANDBACK.search(t or ""):
                out.append(("ask", (next(u for u in user_texts if ASK.search(u or "")), t)))
                break
    if not out:
        for t in odo_texts:
            if RELAY.search(t or ""):
                out.append(("relay", t))
                break
    for t in user_texts:
        if RECUR.search(t or ""):
            out.append(("recur", t))
            break
    return out


def need_followup(trig, logged):
    """logged：这一轮登记了什么 {"dev": n, "abilities": n}；返回还要追问的那几类"""
    dev, ab = logged.get("dev", 0), logged.get("abilities", 0)
    out = []
    for kind, quote in trig:
        if kind in ("cant", "relay", "ask") and not dev:
            out.append((kind, quote))
        elif kind == "recur" and not ab and not dev:
            out.append((kind, quote))
    texts = logged.get("odo") or []
    titles = logged.get("told_needed") or []
    if titles and texts and not (any(TOLD.search(t or "") for t in texts) and any(TOLD_BACK.search(t or "") for t in texts)):
        out.append(("untold", "；".join(titles)))
    return out


def _short(t, n=80):
    t = re.sub(r"\s+", " ", t or "").strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def build_prompt(name, missing):
    lines = ["【发掘复查】这是代回进程自动问的，不是对方的新消息。照手册「要开发才能解决的」和「能力」两节：", ""]
    for kind, quote in missing:
        if kind == "cant":
            lines.append(f"- 你刚才跟 {name} 说了「{_short(quote)}」，像把能自动化的手工活推回给同事了，这一轮没登记开发需求。"
                         "先核对现有 `odo` 命令（如 `usermail send`、`sheet-write`、`bitable-delete`，还有各系统手册里的命令）是不是其实已经能办；"
                         "真做不了就 `python3 -m odo dev list` 查重，有同一件就 `dev plus`，没有就 `dev add`（why 写他的原话和北京时间，brief 写到 Claude 拿到就能开工，have 写查过哪些现有功能、差哪一段）。"
                         "登记完补一条告诉他：已经交给主人开发，做好了你来告诉他，不急就等一等（手册「要开发才能解决的」第 3 条，说过就不用）。"
                         "要是还不知道他要用它办成什么事，先单聊问他一句（一条、短、不解释系统），等他答了再登记——这一轮就写「复查：等他说清」。")
        elif kind == "ask":
            ask, said = quote
            lines.append(f"- {name} 问你「{_short(ask)}」——他想让你替他做；你回的是「{_short(said)}」，把这步交回给他了，这一轮没登记开发需求。"
                         "先核对现有 `odo` 命令和系统手册是不是其实已经能替他办，能办就直接替他办；"
                         "真做不了就照手册「要开发才能解决的」第二种（对方要你替他做、你现在做不了的操作，哪怕他自己能做也要报）："
                         f"`python3 -m odo dev list` 查重，有就 `dev plus`，没有就 `dev add --title \"让 {botconfig.NAME} 能替用户做 …\"`"
                         "（why 写他的原话和北京时间，`--have` 写查过哪些现有功能、差哪一段，`--for` / `--chat` / `--message` 写他和他问的那条），再照第 3 条发开发进度卡（`dev card`）。")
        elif kind == "untold":
            lines.append(f"- 你这一轮给 {name} 登记了开发需求「{_short(quote)}」，但没跟他说清在开发、做好会告诉他。先 `dev show` 看状态、再看这段对话说过没有；"
                         "没说过就补一条（或 `edit-note` 改刚才那条）：已经交给主人开发，做好了你来告诉他，不急就等一等，急的话先自己怎么做"
                         "（手册「要开发才能解决的」第 3 条）。已经说过，或者已经上线、你正替他办的，不用补。")
        elif kind == "relay":
            lines.append(f"- 你刚才跟 {name} 说了「{_short(quote)}」，涉及让同事去ERP/后台手动点操作。"
                         "判断这步是不是高频重复动作、能不能用确认卡或后台只读接口省掉；值得做就查重后 `dev add` / `dev plus`。")
        else:
            lines.append(f"- {name} 说了「{_short(quote)}」，像是能反复用的要求。现有能力里没有就 `python3 -m odo ability propose`"
                         "（只是他个人的习惯用 `--scope person`），已经有就 `ability improve`；要改系统才能做到的，登记开发需求。")
    lines += ["", "确实不用登记的（只是他不会用、教一下就行，或者一次性的事），写一句为什么。除了上面说的追问和告诉他在开发，别再给他发消息。",
              "最后一行写：复查：已登记 / 已告诉他 / 已提议 / 等他说清 / 不用（原因）"]
    return "\n".join(lines)


def _text(msg_type, content):
    from .pending import _text as t
    return t(msg_type, content)


USER_LOOKBACK = 3 * 3600  # 在办那轮没有「新消息」：往前看他 3 小时里说的话，找他问过的「你能不能替我做」


def check(chat_id, since, from_message=None):
    """服务端上跑：since（秒）以来机器人在这个会话发的话、登记的开发需求和能力动作，加上他 3 小时里说的话。
    from_message：这一轮要回的第一条；从它开始算机器人发的话（他问完、回他那句可能是别的轮次先发的，
    这一轮写「不用回」，只看这一轮就什么都查不到）"""
    from .pending import _said
    c = store.db()
    if from_message:
        r = c.execute("SELECT create_time FROM messages WHERE message_id=?", (from_message,)).fetchone()
        if r and r["create_time"]:
            since = min(since, int(r["create_time"]) // 1000)
    users = c.execute("""SELECT msg_type, content FROM messages WHERE chat_id=? AND sender_type='user' AND create_time>=?
                         AND COALESCE(deleted,0)=0 ORDER BY create_time""", (chat_id, (since - USER_LOOKBACK) * 1000)).fetchall()
    sends = c.execute("""SELECT msg_type, content FROM sends WHERE chat_id=? AND sent_at>=? AND error IS NULL
                         AND message_id IS NOT NULL ORDER BY sent_at""", (chat_id, since)).fetchall()
    dev = ab = 0
    told_needed = []
    try:
        # 别的会话把旧需求标上线、标完成也会改 updated_at，那不算这一轮登记了
        # 只算这个会话的，或者没写会话的（群里替人登记常不带 --chat）：别人那边刚登记的不算这里交代了
        dev = c.execute("""SELECT COUNT(*) FROM dev_requests WHERE (chat_id=? OR COALESCE(chat_id,'')='')
                           AND (created_at>=? OR (updated_at>=? AND status IN ('pending','claimed')))""",
                        (chat_id, since, since)).fetchone()[0]
        # 这个会话这一轮新登记的、还没上线的：该当条告诉他
        told_needed = [r["title"] for r in c.execute(
            "SELECT title FROM dev_requests WHERE chat_id=? AND created_at>=? AND status IN ('pending','claimed')",
            (chat_id, since)).fetchall()]
    except Exception:
        pass
    try:
        ab = c.execute("""SELECT COUNT(*) FROM ability_logs WHERE at>=? AND kind IN ('propose','improve','hint','add','edit')""",
                       (since,)).fetchone()[0]
    except Exception:
        pass
    return {"odo": [_text(r["msg_type"], r["content"]) for r in sends], "dev": dev, "abilities": ab,
            "told_needed": told_needed, "user": [_said(r["msg_type"], r["content"]) for r in users]}


def main_json(args):
    return json.dumps(check(args.chat, int(args.since), getattr(args, "from_message", None)), ensure_ascii=False, indent=1)
