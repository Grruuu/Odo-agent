"""以 Odo 身份发消息的统一入口。

每次发送都会落库：卡片 / 消息原文、这次 Odo 用的身份（identity）、由哪个流程发的（flow），
并把返回的 chat_id 登记成已知会话，查看页面就能同步到这段会话。

    from odo import send_card
    send_card("oc_xxx", "标题", "正文 markdown", identity="<签名>",
              flow="crm.sample_resend")
"""
import contextlib
import json
import os
import re

from . import emojipick, emotion, store
from .feishu import FeishuError, client, plain_numbers

ID_TYPES = ("chat_id", "open_id", "union_id", "user_id", "email")

# 状态尾标（odo.config.json 的 style.moods，默认不开）。文字消息加在末尾，卡片加在标题末尾。
from . import botconfig as _botconfig
MOODS = _botconfig.MOODS
# 不按词自动加（几乎条条带尾标像签名档，AI 感很重）；infer_mood 只给统计用
_INFER = [
    ("blocked", r"卡住了|处理不了|解决不了|无法继续"),
    ("problem", r"失败|报错|出错|出问题|有问题|没成功|查不到|找不到"),
    ("urgent", r"紧急|马上处理|立刻处理|尽快处理"),
    ("waiting", r"等你确认|请确认|等你回复|等.{1,6}回复|麻烦确认"),
    ("paused", r"先暂停|暂停了|先搁置|先放一放"),
    ("done", r"搞定|办好了|已完成|完成了|已发出|发好了|已处理"),
]
_INFER_RX = [(m, re.compile(p)) for m, p in _INFER]


def infer_mood(text):
    for mood, rx in _INFER_RX:
        if rx.search(text or ""):
            return mood
    return None


MOOD_GAP = _botconfig.MOOD_GAP  # 秒：同一个会话这么久里已经带过尾标，这次就不带（偶尔有情绪才加）


def _ends_with_cloud(text):
    t = _plain(text or "").rstrip()
    return any(t.endswith(e) or t.endswith(e.rstrip("\ufe0f")) for e, _ in MOODS.values())


def ration_mood(to, mood, now=None):
    """显式给的 mood 也限量：MOOD_GAP 内这个会话已经带过一次尾标就不再带，返回 None"""
    if mood and not MOODS:
        return None
    if not mood or not to:
        return mood
    from .userauth import _text
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    rows = store.db().execute(f"""SELECT msg_type, content FROM sends WHERE (receive_id IN ({marks}) OR chat_id IN ({marks}))
                                  AND sent_at >= ? AND error IS NULL AND message_id IS NOT NULL""",
                              (*targets, *targets, int(now or store.now()) - MOOD_GAP)).fetchall()
    if any(_ends_with_cloud(_text(r["msg_type"], r["content"])) for r in rows):
        return None
    return mood


TILDE_RUN = 2   # 最近这么多条都带过「～」，这条就不带（主人 11-25：121 条里 94 条带「～」，成了口头禅）


def drop_tilde(text):
    """去掉「～」：行尾的直接去掉，句中接着话的换成逗号（「收到～长河的报价」→「收到，长河的报价」）"""
    if not isinstance(text, str) or "～" not in text:
        return text
    out = []
    for line in text.split("\n"):
        line = re.sub(r"～+(?=\s*(</font>|\*\*)?\s*$)", "", line)          # 行尾
        line = re.sub(r"～+(?=\s*[，。！？!?、,；;：:）)」”])", "", line)      # 后面本来就有标点
        line = re.sub(r"～+", "，", line)
        out.append(line)
    return "\n".join(out)


def ration_tilde(to, text, now=None):
    """这个会话最近 TILDE_RUN 条（一天内）都带了「～」，这条就去掉；发给主人本人的不管"""
    if not to or not isinstance(text, str) or "～" not in text or _is_owner(_targets(to)):
        return text
    recent = recent_texts(to, limit=TILDE_RUN, days=1, now=now)
    if len(recent) >= TILDE_RUN and all("～" in (t or "") for t in recent):
        return drop_tilde(text)
    return text


LA_RUN = 2   # 最近这么多条都带过「啦」，这条就换成「了」（近两周 49% 带「啦」）
_LA_DONE = re.compile(r"(?P<w>辛苦|发你|寄走|发货|[好到上出完齐收库审效功])啦")   # 只认「办好了」这类，换了意思不变；「谢啦」「是小禾啦」不动
_SOFT = re.compile(r"[～呀呢哦哈]")


def ration_la(to, text, now=None):
    """这个会话最近 LA_RUN 条（一天内）都带了「啦」，这条「签收啦」写成「签收了」；整条只靠「啦」撑着语气的不动，免得变硬。
    发给主人本人的不管"""
    if not to or not isinstance(text, str) or not _LA_DONE.search(text) or not _SOFT.search(text) or _is_owner(_targets(to)):
        return text
    recent = recent_texts(to, limit=LA_RUN, days=1, now=now)
    if len(recent) >= LA_RUN and all("啦" in (t or "") for t in recent):
        return _LA_DONE.sub(r"\g<w>了", text)
    return text


def with_mood(text, mood):
    """在末尾加上 mood 对应的尾标；没配尾标、mood 为空或文字已经以尾标结尾时原样返回。"""
    if not mood or not MOODS or not (text or "").strip():
        return text
    if mood not in MOODS:
        raise ValueError(f"mood 只能是 {list(MOODS)}")
    if any(text.rstrip().endswith(e) or text.rstrip().endswith(e.rstrip("\ufe0f")) for e, _ in MOODS.values()):
        return text
    return text.rstrip() + MOODS[mood][0]


def _has_buttons(elements):
    """卡片里有要对方点的东西（按钮、下拉、表单）"""
    blob = json.dumps(elements, ensure_ascii=False)
    return any(f'"tag": "{t}"' in blob for t in ("button", "select_static", "form", "input", "multi_select_static")) \
        or '"behaviors"' in blob


def build_card(title, body, identity, template="blue", header=None):
    """Odo 的标准卡片：彩色标题 + 正文 + 分隔线 + 底部灰色身份小字（schema 2.0）。

    body 可以是一段 markdown，也可以是列表：字符串是一段 markdown，"---" 是分隔线，dict 原样放进去。

    标题栏只给要对方点按钮的卡片（授权、确认写入、选一个）：人发消息不会带标题。
    没有按钮的，标题挪成正文第一句（「星环资料：内部找到三份，有 3 点跟你确认」照样是开头那句话）。header=True / False 可强制。
    """
    if isinstance(body, str):
        body = [body]
    title = emotion.swap_banned(title)
    elements = []
    for part in body:
        if isinstance(part, dict):
            elements.append(part)
        elif part.strip() == "---":
            elements.append({"tag": "hr"})
        elif part.strip():
            elements.append({"tag": "markdown", "content": emotion.swap_banned(part)})
    if header is None:
        header = _has_buttons(elements)
    if not header and title:
        elements.insert(0, {"tag": "markdown", "content": title})
    from .identity import foot
    identity = foot(identity)
    if identity:
        elements += [{"tag": "hr"}, {"tag": "markdown", "content": f"<font color='grey'>{identity}</font>"}]
    card = {
        "schema": "2.0",
        "config": {"enable_forward_interaction": False},
        "body": {"elements": elements},
    }
    if header:
        card["header"] = {"title": {"tag": "plain_text", "content": title}, "template": template}
    else:
        card["config"]["summary"] = {"content": note_summary(title)}  # 会话列表预览，不给就只显示「[卡片]」
    return card


def _plain(md):
    """去掉卡片 markdown 里的标签和星号，留下文字。"""
    return re.sub(r"\*\*?", "", re.sub(r"<[^>]+>", "", md or ""))


def note_markdown(md):
    """卡片 markdown 认 **粗**、*斜*、<font color>，不认 <u>：下划线改成加粗，免得把标签原样显示出来。
    系统 emoji 换成飞书表情 `:NAME:`（emotion.to_codes；卡片直接认，普通消息由 build_post 拆成表情元素）。"""
    md = re.sub(r"<u>([\s\S]*?)</u>", r"**\1**", md or "")
    return emotion.to_codes(plain_numbers(re.sub(r"</?u>", "", md)))


def note_summary(md):
    """会话列表里显示的那一行预览：第一段去掉标签和星号，最多 60 字（不给的话飞书只显示「[卡片]」）。"""
    first = re.split(r"\n\s*\n", (md or "").strip())[0]
    plain = re.sub(r"\s+", " ", _plain(first)).strip()
    return plain if len(plain) <= 60 else plain[:59] + "…"


class EmptySend(ValueError):
    """正文是空的，不发"""


def is_empty(text):
    """去掉空白和句末句号就没字了：发出去是个空气泡"""
    return not (drop_final_period(text) or "").strip()


def need_text(text):
    """空正文不发、也不拿它改已发的消息（对方收到一条空消息，Odo 还当已经告诉她了）"""
    if is_empty(text):
        raise EmptySend("没发：正文是空的")
    return text


def drop_final_period(text):
    """每一段、每一行的最后不带句号（换行前那句也一样）。句中的「。」照常。
    「。。」「……。」这种不动，免得改坏省略号或引用的原话"""
    if not isinstance(text, str):
        return text
    lines = text.rstrip().split("\n")
    out = []
    for line in lines:
        t = line.rstrip()
        out.append(t[:-1] if t.endswith("。") and not t.endswith("。。") else line)
    return "\n".join(out)


_FOLD_HEAD = re.compile(r"^\*\*(已理好|已办好|办好了|办完了?|已处理|不用管|其余[^*]{0,4})\*\*[:：]?$")
_HEAD_COUNTED = re.compile(r"[0-9０-９一二两三四五六七八九十几]")   # 小标题里自己写了数的（「其余六项」）
FOLD_MIN = 2
FOLD_LINKS = 5  # 一块全是链接、超过这么多条就收起来，点开才看
_LINK_HEAD = re.compile(r"^\*\*([^*\n]{1,20})\*\*[:：]?$")
_LINK_ITEM = re.compile(r"^\s*(\d{1,2}[.、)）]|[-•·])\s*\[[^\]\n]+\]\(")
_BLOCK_HEAD = re.compile(r"^\*\*([^*\n]{1,8})\*\*[:：]?$")
_BLOCK_ITEM = re.compile(r"^\s*(\d{1,2}[.、)）]|[-•·])\s*\S")
# 小标题按意思自动上色：要对方做的蓝、卡住的红、办完的灰
_HEAD_COLOR = [(re.compile(r"要你|需要你|待你|请你|你定"), "blue"), (re.compile(r"卡住|没办成|有问题|出错|异常"), "red"),
               (re.compile(r"已理好|已办好|办好|办完|已处理|不用管|其余"), "grey")]


def is_blocks(text):
    """分块消息：有加粗小标题行，且一件一行的条目至少两条（style.structured 同一个判断）"""
    lines = (text or "").split("\n")
    return any(_BLOCK_HEAD.match(x.strip()) for x in lines) and sum(1 for x in lines if _BLOCK_ITEM.match(x)) >= 2


def _color_heads(md):
    def one(m):
        for rx, color in _HEAD_COLOR:
            if rx.search(m.group(1)):
                return f"**<font color='{color}'>{m.group(1)}</font>**"
        return m.group(0)
    return re.sub(r"(?m)^\*\*([^*\n<]{1,8})\*\*(?=[:：]?\s*$)", one, md)


def _fold_at(lines, i):
    """第 i 行是要折叠的小标题就返回 (折叠栏标题, 条目行, 条目后面那行的下标)，不是返回 None。两种：
    「已理好」这类办完的（≥FOLD_MIN 条，主人 12-02：要对方做的一眼看到，办完的收起来）；一整块链接（>FOLD_LINKS 条，主人 12-23）"""
    head = lines[i].strip()
    m = _FOLD_HEAD.match(head)
    if m:
        j = i + 1
        while j < len(lines) and _BLOCK_ITEM.match(lines[j]):
            j += 1
        # 自己写了数的不再按行数补「N 件」：一行可能写几项，不然会写成「其余六项 2 件」
        count = "" if _HEAD_COUNTED.search(m.group(1)) else f" {j - i - 1} 件"
        return (f"<font color='grey'>{m.group(1)}{count}</font>", lines[i + 1:j], j) if j - i - 1 >= FOLD_MIN else None
    m = _LINK_HEAD.match(head)
    if not m or any(rx.search(m.group(1)) and color != "grey" for rx, color in _HEAD_COLOR):  # 要他处理的、卡住的不藏
        return None
    j = i + 1
    while j < len(lines) and not lines[j].strip():
        j += 1
    k = j
    while k < len(lines) and _LINK_ITEM.match(lines[k]):
        k += 1
    if k - j <= FOLD_LINKS or (k < len(lines) and lines[k].strip() and not _LINK_HEAD.match(lines[k].strip())):  # 中间夹着别的话就不折，免得拆散
        return None
    return f"**{m.group(1)}**　<font color='grey'>{k - j} 条</font>", lines[j:k], k


def _fold_split(text):
    """按顺序切成 [正文 或 (折叠栏标题, 条目行)]；没有要折叠的返回 None"""
    lines = (text or "").split("\n")
    parts, start, i = [], 0, 0
    while i < len(lines):
        hit = _fold_at(lines, i)
        if not hit:
            i += 1
            continue
        parts += ["\n".join(lines[start:i]).strip(), hit[:2]]
        start = i = hit[2]
    return [p for p in parts + ["\n".join(lines[start:]).strip()] if p] if parts else None


def _fold_panel(title, items):
    return {
        "tag": "collapsible_panel", "expanded": False,
        "header": {"title": {"tag": "markdown", "content": title},
                   "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
                   "icon_position": "right", "icon_expanded_angle": -180},
        "border": {"color": "grey", "corner_radius": "5px"}, "padding": "4px 8px 4px 8px",
        # 条和条之间不空行（两版对比过，不空行的更好看）
        "elements": [{"tag": "markdown", "content": note_markdown("\n".join(x.strip() for x in items))}]}


def build_note(text, footnote=None):
    """Odo 日常来回的消息：不带标题栏的卡片，看着和普通消息一样，但能上色。

    要对方选 / 填的值写 **<font color='blue'>值</font>**，卡住的原因写 <font color='red'>原因</font>；
    footnote 是末尾一行灰色小字（例如「替小禾问」），不给就不加。
    """
    text = (text or "").replace("\r\n", "\n").strip()
    if is_blocks(text):  # 小标题和条目之间的空行去掉（Codex 常写成「**要你处理**」空一行再列），不然折叠认不出、看着也散
        text = re.sub(r"(?m)^(\*\*[^*\n]{1,8}\*\*[:：]?)[ \t]*\n(?:[ \t]*\n)+", r"\1\n", text)
    fold = _fold_split(text)
    if fold:
        elements = [{"tag": "markdown", "content": _color_heads(note_markdown(p))} if isinstance(p, str) else _fold_panel(*p) for p in fold]
        lead = next((p for p in fold if isinstance(p, str)), None) or fold[0][0]
        summary = note_summary(re.sub(r"(?m)^\s*\*\*[^*\n]{1,8}\*\*[:：]?\s*\n", "", lead))
    else:
        elements = [{"tag": "markdown", "content": _color_heads(note_markdown(text)) if is_blocks(text) else note_markdown(text)}]
        summary = note_summary(re.sub(r"(?m)^\s*\*\*[^*\n]{1,8}\*\*[:：]?\s*\n", "", text) if is_blocks(text) else text)
    if footnote:
        elements.append({"tag": "markdown", "content": f"<font color='grey'>{footnote}</font>", "text_size": "notation"})
    return {
        "schema": "2.0",
        "config": {"enable_forward_interaction": False, "summary": {"content": summary}},
        "body": {"elements": elements},
    }


_CARD_ONLY = re.compile(r"<font\b|<at\b|<text_tag\b", re.I)


def note_as_card(text, footnote=None):
    """这条日常消息要不要用卡片发。日常来回发普通消息（富文本，能加粗、列表、链接），
    看着和真人发的一样；只有要上色（<font color>）、带灰色小字（footnote「替小禾问」）或 @ 人的才用卡片。"""
    # 12-02 主人：一两行的照旧普通消息；分块的发卡片——小标题上色，「已理好」两条以上、一整块链接超过 5 条的折叠起来
    return bool(footnote) or bool(_CARD_ONLY.search(text or "")) or is_blocks(text) or bool(_fold_split(text))


_CALL_PUNCT = "，,：:、 \t"


def reply_mention(to, reply_to, text):
    """群里回某人的那条消息，默认 @ 他（主人 12-01：回老周只写了「老周，」、没 @，飞书不提醒他）。

    只在：reply_to 那条就在 to 这个群里、是人发的、正文里还没有 <at。返回 (open_id, 新正文)：
    正文开头的称呼（「老周，」「小禾：」）去掉，免得 @ 完再叫一遍名字；不用 @ 返回 (None, 原文)。"""
    if not reply_to or not to or "<at" in (text or ""):
        return None, text
    c = store.db()
    m = c.execute("SELECT chat_id, sender_type, sender_id FROM messages WHERE message_id=?", (reply_to,)).fetchone()
    if not m or m["chat_id"] != to or m["sender_type"] != "user" or not (m["sender_id"] or "").startswith("ou_"):
        return None, text
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (to,)).fetchone()
    if not ch or ch["chat_mode"] != "group":
        return None, text
    oid = m["sender_id"]
    u = c.execute("SELECT name, en_name FROM users WHERE open_id=?", (oid,)).fetchone()
    names = set()
    for n in ((u["name"], u["en_name"]) if u else ()):
        n = (n or "").strip()
        if n:
            names.add(n)
            names.update(x.strip() for x in re.split(r"[（()）/]", n) if x.strip())
    body = (text or "").lstrip()
    for n in sorted(names, key=len, reverse=True):
        if body.startswith(n) and len(body) > len(n) and body[len(n)] in _CALL_PUNCT:
            body = body[len(n):].lstrip(_CALL_PUNCT)
            break
    else:
        body = text
    return oid, body


def build_post(text, at=None):
    """普通消息（富文本 post，一段 md）：认 **粗**、*斜*、~~删~~、列表、[链接](url)，不认颜色。
    at 给 open_id 就在最前面 @ 他（md 元素独占一行、不能和 at 元素同行，所以写成 md 里的 <at user_id>）"""
    md = note_markdown((text or "").replace("\r\n", "\n").strip())
    if at:
        md = f'<at user_id="{at}"></at> {md}'
    # 空行分段：飞书 md 元素里的「\n\n」只显示成换行、段和段挤在一起（不然一长段分析整条糊成一块）。
    # 每段单独一行元素，段间插一行空文本，飞书才显示出空行
    # 带飞书表情（:SMILE:）的那一行拆成「文字 + 表情」元素（md 里飞书不认表情，又不能和别的元素同行），其余行照旧走 md
    rows = []
    for para in (p.strip() for p in re.split(r"\n\s*\n", md)):
        if para:
            if rows:
                rows.append([{"tag": "text", "text": ""}])
            buf = []
            for line in para.split("\n"):
                if emotion.has(line):
                    if buf:
                        rows.append([{"tag": "md", "text": "\n".join(buf)}])
                        buf = []
                    rows.append(emotion.post_line(line))
                else:
                    buf.append(line)
            if buf:
                rows.append([{"tag": "md", "text": "\n".join(buf)}])
    return {"zh_cn": {"content": rows or [[{"tag": "md", "text": md}]]}}


_AGENT_HEAD = re.compile(r"^[ \t]*((?:<at\b[^>]*></at>[ \t]*)*)(?:#{1,6}[ \t]+([^\n]{1,20}?)|\*\*([^*\n]{1,20})\*\*)[ \t]*[:：]?[ \t]*$")
_ONLY_AT = re.compile(r"^(?:[ \t]*<at\b[^>]*></at>)+[ \t]*$")


def agent_text(text):
    """说给智能体的话写成纯文字：颜色去掉，链接把网址露出来，<at> 换成文字消息认的写法。
    纯文字不认加粗和列表，照原样发就是一行行「- 」、小标题看不出来：
    单独一行的小标题写成【】、前面空一行，条目用「•」；句子里的加粗只去掉星号"""
    text = re.sub(r"\[([^\]]*)\]\(\s*(https?://[^)\s]+)\s*\)", lambda m: m[2] if m[1] == m[2] else f"{m[1]} {m[2]} ", text or "")
    text = re.sub(r"<at\b[^>]*?\b(ou_\w+)[^>]*>(?:</at>)?", r'<at user_id="\1"></at>', text)
    text = re.sub(r"</?(?!at\b)[a-zA-Z][^>]*>", "", text)
    out, head = [], False   # head：上一行有字的是小标题
    for line in plain_numbers(text.replace("\r\n", "\n")).split("\n"):
        m = _AGENT_HEAD.match(line)
        if m:
            if out and out[-1].strip() and not _ONLY_AT.match(out[-1]):
                out.append("")
            out.append(f"{m[1]}【{(m[2] or m[3]).replace('**', '').strip(' :：【】')}】")
            head = True
        elif line.strip() or not head:   # 小标题和条目之间的空行去掉
            out.append(re.sub(r"^([ \t]*)[-*+][ \t]+", r"\1• ", line).replace("**", ""))
            head = False
    return "\n".join(out).strip()


def strip_card_marks(text):
    """原来是普通消息、改的新内容带了颜色：颜色去掉、字留着（普通消息改不成卡片）"""
    text = re.sub(r"<font\b[^>]*>([\s\S]*?)</font>", r"\1", text or "", flags=re.I)
    return re.sub(r"<text_tag\b[^>]*>([\s\S]*?)</text_tag>", r"\1", text, flags=re.I)


def is_question(msg_type, content):
    """消息里有以问号结尾的句子，或者让对方回话（「…改错了？回我「改回」就行」「回我「1000KG+」」），就当作在向对方提问。

    11-25 赵磊：OMS 问她「有意改的还是改错了？回我「1000KG+」或「改回」就行～」，问号后面还跟着半句，没认成提问；
    她第二天回「改回」，前台以为是生客又招呼了一遍。"""
    from .style import qmark
    from .userauth import _text
    for line in qmark(_plain(_text(msg_type, content))).splitlines():
        line = line.strip()
        if re.search(r"[?？][^\w?？]{0,8}$", line) or _ASK_REPLY.search(line):
            return True
    return False


_ASK_REPLY = re.compile(r"？.*(回我|回复我|告诉我|跟我说|说一声|就行|就好)|(回我|回复我)\s*[「“\"]")


# ---- 防重复发送（主人 11-24）----
# 同一个 Claude Code 会话被续成两份，两份都在跑，58 秒内各自给同一个人报了一遍「单建好了」，
# 措辞不同、内容一样。所以这里不比原文，比「去掉标点和格式后的相似度」，并要求新消息里的单号 / SKU 都在旧消息里出现过——
# 同一个人短时间内收到两张不同单的同款通知（单号不同）照常发。
# 只在命令行（python3 -m odo send-*）开：CRM 后端走 /hub/send，被拦会绕过 Odo 直连飞书照发，拦了反而丢记录。
REPEAT_WINDOW = 600      # 秒：多久以内算「刚发过」
REPEAT_RATIO = 0.8       # 相似度门槛：措辞小改（0.9 上下）拦，换了事由（0.5 上下）不拦
REPEAT_MIN_CHARS = 20    # 太短的（「收到」「好的～」）不查，免得误拦对不同请求的同一句回应
# 代回的几轮同时在跑、owner 都是 codex，find_taken 分不开（群会话和主人私聊会话 10 秒内各问了同一个人一遍，
# 相似度只有 0.55）。别的轮刚发的，门槛放低，但数字要全在那条里出现过、至少两个——换了数就是另一件事
OTHER_RUN_RATIO = 0.5
OTHER_RUN_NUMS = 2
_NUM_RX = re.compile(r"\d+(?:\.\d+)?")
_ID_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*\d[A-Za-z0-9-]*")
_guard_repeats = False
_pace = False  # 命令行发的（有会话在打字）才按字数等；CRM 后端走 /hub/send 的通知不等


class RepeatSend(ValueError):
    """刚给同一个会话发过几乎一样的内容，没发"""


# ---- Claude 会话不直接对同事说话（主人 11-25）----
# Odo 对同事说话由 Codex 来（代回、在办、群聊都在它那儿，有上下文和节奏）。Claude 会话（开发、排障）直接 send-*，
# 就像「顶号」：Codex 刚问完同事一件事，别的项目的 Claude 会话两分钟后又以 Odo 推了一条开通通知，
# 两条口径、两种节奏。所以 Claude 会话要对同事说的话，交给 Codex 来发：`python3 -m odo handoff …`（建一件马上到点的在办）。
# 给主人本人发不拦（报进展、测试）。主人 12-09：直接发的例外（--as-claude、在 Odo 文件夹里开的会话、
# 开发暂停）全删，只留转交；长期接管的私聊（odo takeover list）照旧由接管它的 Claude 会话回。
_guard_claude = False


class ClaudeSend(RepeatSend):
    """Claude 会话想直接给同事发消息，没发，改交给 Codex"""


def guard_claude(on=True):
    global _guard_claude
    _guard_claude = on


def _claude_message(to):
    return (f"没发：Odo 对同事说话由代回的 Codex 来（它带着语气规则和这个人的上下文），开发、排障会话不直接发——"
            f"Claude 会话和 Codex 应用里别的对话都一样（主人 11-25 / 11-26，免得顶号、语气两样）。"
            f"把要说的事交给 Codex：python3 -m odo handoff --to {to} --to-name \"<名字>\" --title \"<一句话：要告诉他什么>\" "
            f"--text \"<查到的事实、要点或草稿，以及为什么要说>\" [--message <起因那条 om_…>] [--system <系统>]。"
            f"Codex 几分钟内接手、按它的口径发，发完你在在办列表（odo todo list）能看到。"
            f"转交前先 python3 -m odo todo list --person \"<名字>\" 看别的会话是不是已在转；只交正式环境验证过的结论，中间进度不交；"
            f"做的是他提的开发需求，验证完用 odo dev done <id>（会自动转交）。{_botconfig.OWNER_NAME}让这个会话直接找他也一样走转交，要马上发加 --now。")


def pace(on=True):
    global _pace
    _pace = on


def guard_repeats(on=True):
    global _guard_repeats
    _guard_repeats = on


_replacing = set()   # 正在被新版换掉的那几条（onemessage.update）：查重复、比说法时不拿来比，不然新版会被旧版拦下


@contextlib.contextmanager
def replacing(ids):
    _replacing.update(ids)
    try:
        yield
    finally:
        _replacing.clear()


def _norm(text):
    return re.sub(r"[\W_]+", "", _plain(text))


def _targets(to):
    """同一个人既可能用 chat_id 发、也可能用 open_id 发，两种都算同一个会话"""
    out = {to}
    for r in store.db().execute("SELECT chat_id, peer_open_id FROM chats WHERE chat_id=? OR peer_open_id=?", (to, to)):
        out.update(x for x in (r["chat_id"], r["peer_open_id"]) if x)
    return out


def peer_names(to):
    """单聊对方的叫法（名字、英文名、昵称）；主人本人是主人。群聊返回空：群里点名用 @，不查"""
    from . import style
    names = set()
    targets = _targets(to)
    if _is_owner(targets):
        return {_botconfig.OWNER_NAME, "主人"}
    for t in targets:
        u = store.user(t)
        if u and u.get("name"):
            names |= style.names_of(u["name"])
    return names


def _is_owner(targets):
    ids = {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}
    return bool(ids & set(targets))


TAKEOVER_CLAUDE = "claude"   # odo takeover set 默认的 owner：这个会话长期归 Claude 会话回（主人 11-27）


def _claude_keeps(targets):
    """这个会话是不是长期接管给 Claude 的（odo takeover list）：接管它的 Claude 会话照常能发，别的会话不行"""
    from . import owner, pending
    return owner.is_claude() and any(pending.takeover_owner(t) == TAKEOVER_CLAUDE for t in targets)


# ---- 少一点 AI 感（主人 11-24）----
FOOTNOTE_GAP = 7 * 86400  # 秒：「替小禾问」这类小字，一周内给同一个人带过就不再带


def _sent_rows(to, since=0):
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    return store.db().execute(f"""SELECT msg_type, content, sent_at FROM sends WHERE (receive_id IN ({marks}) OR chat_id IN ({marks}))
                                  AND sent_at >= ? AND error IS NULL AND message_id IS NOT NULL ORDER BY id DESC""",
                              (*targets, *targets, since)).fetchall()


def first_contact(to):
    """Odo 从没成功给这个人 / 会话发过东西：卡片底部「<签名>」只在这时显示，人不会每条都签名"""
    return not to or not _sent_rows(to)


def footnote_due(to, footnote, now=None):
    """这句小字 FOOTNOTE_GAP 内还没给这个人带过"""
    since = int(now or store.now()) - FOOTNOTE_GAP
    return not any(footnote in (r["content"] or "") for r in _sent_rows(to, since))


TYPING_CPS = 8      # 字 / 秒：人打字的速度（含想一下），一大段不可能几秒就发出去
TYPING_MAX = 90     # 秒：一条最多算这么久的打字时间
TYPING_WAIT_MAX = 180  # 秒：排在别的会话后面时，最多等这么久
TYPIST_KEY = "typist_until"  # meta：Odo 这双手什么时候空下来（上一条排到几点发）


def _chars(msg_type, content):
    from .userauth import _text
    content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return len(re.sub(r"\s", "", _plain(_text(msg_type, content_str) or "")))


def _their_last(to):
    """对方在这个会话里最近一条消息的时间（秒）"""
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    r = store.db().execute(f"SELECT MAX(create_time) FROM messages WHERE chat_id IN ({marks}) AND sender_type='user'",
                           targets).fetchone()
    return int(r[0] / 1000) if r and r[0] else 0


def _busy_until(c):
    """Odo 上一条（发给任何人，除了主人本人）什么时候发出 / 排到什么时候发"""
    r = c.execute("SELECT value FROM meta WHERE key=?", (TYPIST_KEY,)).fetchone()
    until = json.loads(r[0]) if r else 0
    owner = sorted({os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}) or [""]
    marks = ",".join("?" * len(owner))
    r = c.execute(f"""SELECT MAX(sent_at) FROM sends WHERE error IS NULL AND message_id IS NOT NULL
                      AND COALESCE(chat_id,'') NOT IN ({marks}) AND COALESCE(receive_id,'') NOT IN ({marks})""",
                  (*owner, *owner)).fetchone()
    return max(int(until or 0), int(r[0] or 0) if r else 0)


def typing_wait(to, msg_type, content, now=None, reserve=False):
    """该等几秒再发。Odo 当成只有一双手的人：

    - 打这条要「字数 ÷ TYPING_CPS」秒（最多 TYPING_MAX）；
    - 最早从对方这条消息到了才开始打（以前只从 Odo 上一条算，对方问完第一条回复 10 秒就来 1000 字）；
    - 手上还在打给别人的（上一条发给任何人的、或排着的），等那条打完再开始（以前 30 秒内两个会话各来一大段）。
    算出来「打完」的时间减现在，就是要等的秒数，最多 TYPING_WAIT_MAX。给主人本人的不等。
    reserve=True 把这条打完的时间记下来，后面别的会话要排在它后面（send_message 发之前用）。"""
    try:
        cps = float(os.environ.get("ODO_TYPING_CPS") or TYPING_CPS)
    except ValueError:
        cps = TYPING_CPS
    if cps <= 0 or not to or _is_owner(_targets(to)):
        return 0
    need = min(TYPING_MAX, _chars(msg_type, content) / cps)
    t = int(now or store.now())
    their = _their_last(to)
    with store.tx() as c:
        start = max(their, _busy_until(c))
        wait = int(min(TYPING_WAIT_MAX, max(0, start + need - t)))
        if reserve:
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", (TYPIST_KEY, json.dumps(t + wait)))
    return wait


def recent_texts(to, limit=5, days=7, now=None):
    """Odo 最近发给这个会话的文字（新的在前），给说话检查比「是不是又是同一句」"""
    from .userauth import _text
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    since = int(now or store.now()) - days * 86400
    rows = store.db().execute(f"""
        SELECT s.message_id, s.msg_type, s.content FROM sends s LEFT JOIN messages m ON m.message_id = s.message_id
        WHERE (s.receive_id IN ({marks}) OR s.chat_id IN ({marks})) AND s.sent_at >= ? AND s.error IS NULL
          AND s.message_id IS NOT NULL AND COALESCE(m.deleted, 0) = 0
        ORDER BY s.id DESC LIMIT ?""", (*targets, *targets, since, limit + len(_replacing))).fetchall()
    return [_text(r["msg_type"], r["content"]) for r in rows if r["message_id"] not in _replacing][:limit]


def recent_texts_all(limit=12, days=2, now=None):
    """Odo 最近发的文字（不分会话，新的在前），给说话检查看口头禅是不是用太多了"""
    from .userauth import _text
    since = int(now or store.now()) - days * 86400
    rows = store.db().execute("""SELECT msg_type, content FROM sends WHERE sent_at >= ? AND error IS NULL AND message_id IS NOT NULL
                                 AND msg_type IN ('post', 'text') AND COALESCE(flow, '') NOT LIKE '%.edit'
                                 ORDER BY id DESC LIMIT ?""", (since, limit)).fetchall()
    return [_text(r["msg_type"], r["content"]) for r in rows]


def _last_said(find, words, limit, days, now=None):
    """Odo 最近发的（不分会话，新的在前）里带这些字的，逐条过 find，拿到前 limit 个不空的结果"""
    from .userauth import _text
    since = int(now or store.now()) - days * 86400
    likes = " OR ".join("content LIKE ?" for _ in words)
    out = []
    for r in store.db().execute(f"""SELECT msg_type, content FROM sends WHERE sent_at >= ? AND error IS NULL AND message_id IS NOT NULL
                                    AND msg_type IN ('post', 'text') AND COALESCE(flow, '') NOT LIKE '%.edit' AND ({likes})
                                    ORDER BY id DESC LIMIT 200""", (since, *(f"%{w}%" for w in words))):
        got = find(_text(r["msg_type"], r["content"]))
        if got:
            out.append(got)
            if len(out) >= limit:
                break
    return out


def last_laughs(limit=3, days=14, now=None):
    """Odo 最近几次是怎么笑的（不分会话，新的在前），给说话检查看长短是不是老一样（主人 12-28）"""
    from . import style
    return [x[0] for x in _last_said(style.laughs, ("哈哈", "嘿嘿", "嘻嘻", "hhh"), limit, days, now)]


def last_praise(limit=3, days=14, now=None):
    """Odo 最近几次接夸用了什么梗（不分会话，新的在前），给说话检查看是不是又撞了（主人 12-28）"""
    from . import style
    return _last_said(style.praise_lines, ("飘高", "飘得", "飘上", "飘起", "往上飘", "飘到", "起飞", "夸", "积雨云", "低调", "存着", "充电", "充满电", "功劳"), limit, days, now)


def find_repeat(to, msg_type, content, now=None):
    """REPEAT_WINDOW 内给同一个会话发过、没撤回、内容几乎一样的那条；没有返回 None"""
    from .userauth import _text
    content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    text = _text(msg_type, content_str)
    norm = _norm(text)
    if len(norm) < REPEAT_MIN_CHARS:
        return None
    ids = set(_ID_RX.findall(_plain(text)))
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    since = int(now or store.now()) - REPEAT_WINDOW
    rows = store.db().execute(f"""
        SELECT s.message_id, s.msg_type, s.content, s.sent_at, s.run_id FROM sends s
        LEFT JOIN messages m ON m.message_id = s.message_id
        WHERE (s.receive_id IN ({marks}) OR s.chat_id IN ({marks})) AND s.sent_at >= ?
          AND s.error IS NULL AND s.message_id IS NOT NULL AND s.msg_type IN ('text', 'interactive', 'post')
          AND COALESCE(m.deleted, 0) = 0
        ORDER BY s.id DESC""", (*targets, *targets, since)).fetchall()
    # 对方在那条之后回过话，再问就是接着聊、不算重复（他答了一句，
    # 在办那轮 1 分钟前刚问过，代回这轮的追问被判 61% 相似拦下，就没人回他了）
    last = store.db().execute(f"""SELECT MAX(create_time) t FROM messages WHERE chat_id IN ({marks})
                                  AND sender_type='user' AND COALESCE(deleted, 0)=0""", targets).fetchone()
    user_at = int((last["t"] or 0) / 1000) if last else 0
    import difflib
    run, nums = store.current_run(), set(_NUM_RX.findall(_plain(text)))
    for r in rows:
        if int(r["sent_at"] or 0) < user_at or r["message_id"] in _replacing:
            continue
        old = _text(r["msg_type"], r["content"])
        if not ids <= set(_ID_RX.findall(_plain(old))):
            continue
        ratio = difflib.SequenceMatcher(None, norm, _norm(old)).ratio()
        other_run = (run and r["run_id"] and r["run_id"] != run and len(nums) >= OTHER_RUN_NUMS
                     and nums <= set(_NUM_RX.findall(_plain(old))))
        if ratio >= (OTHER_RUN_RATIO if other_run else REPEAT_RATIO):
            return {"message_id": r["message_id"], "sent_at": r["sent_at"], "ratio": round(ratio, 2), "text": old}
    return None


# ---- 一件事只归一个会话回（主人 11-24：两个会话重复回同一个人）----
# 同一段对话被分成几个会话同时跑，都在盯同一个人：前后一分钟两条措辞不同、意思一样，上面的相似度拦不住。
# 所以再按「谁在回」拦：对方最后一条消息之后，别的会话已经回过、或正挂着 Typing 在回，就不发。
# 同一个会话连着发几条照常；分不清是谁（owner 为空：人在终端里手动跑、CRM 后端）的不算。
TAKEN_WINDOW = 1800      # 秒：别的会话多久以内回过算「这件事归它」


class TakenSend(RepeatSend):
    """对方最后一条消息另一个会话已经在回 / 回过了，没发"""


def find_taken(to, reply_to=None, me=None, now=None):
    """对方最后一条（或 reply_to 那条）之后，别的会话回过 / 正在回的记录；没有返回 None"""
    from . import owner
    me = me if me is not None else owner.current()
    if not me:
        return None
    t = int(now or store.now())
    targets = sorted(_targets(to))
    if _is_owner(targets):  # 给主人本人发通知 / 测试不参与「一件事只归一个会话回」：几个会话都会给他报事，互相拦就丢消息（11-24 丢过一条）
        return None
    marks = ",".join("?" * len(targets))
    c = store.db()
    if reply_to:
        last = c.execute("SELECT message_id, chat_id, create_time FROM messages WHERE message_id=?", (reply_to,)).fetchone()
    else:
        last = c.execute(f"""SELECT message_id, chat_id, create_time FROM messages
                             WHERE chat_id IN ({marks}) AND sender_type='user' AND COALESCE(deleted, 0)=0
                             ORDER BY create_time DESC LIMIT 1""", targets).fetchone()
    if not last:
        return None
    since = max(int((last["create_time"] or 0) / 1000), t - TAKEN_WINDOW)
    user_at = int((last["create_time"] or 0) / 1000)
    rows = c.execute(f"""
        SELECT s.message_id, s.owner, s.sent_at, s.msg_type, s.content, s.reply_to, s.flow, s.run_id FROM sends s
        LEFT JOIN messages m ON m.message_id = s.message_id
        WHERE (s.receive_id IN ({marks}) OR s.chat_id IN ({marks})) AND s.sent_at >= ?
          AND s.error IS NULL AND s.message_id IS NOT NULL AND s.owner IS NOT NULL AND s.owner != ?
          AND COALESCE(m.deleted, 0) = 0 AND s.flow NOT LIKE '%.edit'
        ORDER BY s.id DESC LIMIT 20""", (*targets, *targets, since, me)).fetchall()
    # 别的会话没看到这条就发的（它发的东西会盖掉对方的新要求）不算它回过，见 store.aware_of
    r = next((x for x in rows if store.aware_of(x["sent_at"], x["owner"], x["reply_to"], x["flow"], last["message_id"], user_at, x["run_id"], last["chat_id"])), None)
    if r:
        from .userauth import _text
        return {"kind": "replied", "user_message_id": last["message_id"], "user_at": int((last["create_time"] or 0) / 1000),
                "message_id": r["message_id"], "owner": r["owner"], "at": r["sent_at"], "text": _text(r["msg_type"], r["content"])}
    ty = c.execute("""SELECT owner, started_at FROM typing WHERE message_id=? AND stopped_at IS NULL
                      AND owner IS NOT NULL AND owner != ? AND expires_at > ?""", (last["message_id"], me, t)).fetchone()
    if ty:
        return {"kind": "typing", "user_message_id": last["message_id"], "user_at": int((last["create_time"] or 0) / 1000),
                "owner": ty["owner"], "at": ty["started_at"]}
    return None


def _taken_message(hit):
    import datetime
    bj = datetime.timezone(datetime.timedelta(hours=8))
    today = datetime.datetime.now(bj).date()

    def fmt(ts):  # 不是今天的带上日期，免得把昨天的消息看成今天的
        d = datetime.datetime.fromtimestamp(ts or 0, bj)
        return d.strftime("%H:%M:%S") if d.date() == today else d.strftime("%m-%d %H:%M:%S")
    if hit["kind"] == "typing":
        what = f"另一个会话（{hit['owner']}）北京时间 {fmt(hit['at'])} 起已经挂着 Typing 在回"
    else:
        preview = re.sub(r"\s+", " ", _plain(hit["text"])).strip()
        preview = preview if len(preview) <= 80 else preview[:79] + "…"
        what = f"另一个会话（{hit['owner']}）北京时间 {fmt(hit['at'])} 已经回过了（{hit['message_id']}）：「{preview}」"
    return (f"没发：对方 {fmt(hit['user_at'])} 那条（{hit['user_message_id']}）之后，{what}。这件事归那个会话，你这边别再回；"
            f"要补充的话发给那个会话，让它来回。确实要你来发（对方明确找你、那个会话已经停了），加 --repeat。")


# ---- 这一轮开跑后对方又说了话：先看了再发（主人 12-03）----
# 对方先说了一句，一分钟后又补了关键数字；为第一条开的那轮在补充之后才开跑，
# 开场只带第一条，照第一条回了他、还去问了别人，下一轮才把补充的转过去——一件事拆成两段说。
# 手册写了「正要发时再拉一次他最新的消息」，Codex 没拉。改成发送时把关：代回的一轮（单聊）发东西时，那个私聊里
# 在它接的那条之后对方又说了、这一轮还没看过的，先拦一次、把原话给它，合成一条重写再发；第二次就放行，
# 那几条也算这一轮看过了（认领记在 typing，store.aware_of 按它算接住了，不会再另开一轮重复回）。
FRESH_KEY = "fresh_shown:"  # meta：这一轮已经给它看过的新消息


class ConsentSend(RepeatSend):
    """替她去找别人，她还没点头（consent.py），没发"""


class FreshSend(RepeatSend):
    """这一轮开跑后对方又说了话，先给它看，没发"""


def find_fresh(run_id=None):
    """代回这一轮（单聊）接的那条之后，对方又发的、还没给这一轮看过的消息；没有返回 []"""
    run_id = run_id or store.current_run()
    r = store._run_row(run_id)
    if not r or not r["chat_id"] or not r["message_id"]:
        return []
    c = store.db()
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (r["chat_id"],)).fetchone()
    if not ch or ch["chat_mode"] != "p2p":
        return []  # 群里有自己的「等说完」（grouppending），别人一直说话不该拦住这一轮
    trig = c.execute("SELECT create_time FROM messages WHERE message_id=?", (r["message_id"],)).fetchone()
    if not trig:
        return []
    shown = set(store.get_meta(FRESH_KEY + run_id) or [])
    # 前一轮拦下时已经给看过的也算：被拦后补发那轮（resend_blocked）续的是同一条对话、接的是同一条消息，
    # 只认本轮看过的话，补发的第一条又被同几条拦一次（12-10 补发 8 次 8 次都先被拦，每次多耗一两步）
    shown |= {x[0] for x in c.execute("SELECT message_id FROM typing WHERE chat_id=? AND flow='odo.fresh' AND stop_reason='seen'",
                                      (r["chat_id"],))}
    rows = c.execute("""SELECT message_id, msg_type, content, create_time FROM messages WHERE chat_id=? AND sender_type='user'
                        AND COALESCE(deleted,0)=0 AND create_time > ? AND message_id<>? ORDER BY create_time""",
                     (r["chat_id"], trig["create_time"], r["message_id"])).fetchall()
    return [dict(x, chat_id=r["chat_id"]) for x in rows if x["message_id"] not in shown]


# 对方改了原消息（主人 12-20）：这一轮开跑半分钟后他把那条改成了另一个问题，
# 还照旧内容回，他新问的没人答。编辑不推事件，靠定时同步才进库，
# 所以发之前把这一轮接的那条现拉一次；开跑之后改过的，跟新消息一样先拦一次、把新旧内容给它看。
# 飞书给带链接、带 @ 的消息也标「已编辑」（发出几百毫秒内），不能认 updated，只认 message_edits 里真换过字的。
EDIT_KEY = "edit_shown:"  # meta：这一轮已经给它看过的改动（message_edits.id）


def _letters(msg_type, content):
    from .userauth import _text
    return re.sub(r"[\W_]+", "", _plain(_text(msg_type, content) or ""))


def pull_trigger(run_id):
    """发之前把这一轮（单聊）接的那条从飞书现拉一次，改过的写进库。拉不到就按库里的算，不耽误发"""
    r = store._run_row(run_id)
    ch = r and r["message_id"] and store.db().execute("SELECT chat_mode FROM chats WHERE chat_id=?", (r["chat_id"],)).fetchone()
    if not ch or ch["chat_mode"] != "p2p":
        return
    try:
        item = client().get_message(r["message_id"])
        if item.get("message_id") == r["message_id"] and item.get("updated") and not item.get("deleted"):
            store.upsert_message(item)
            store.db().commit()
    except Exception as e:
        print(f"发送前拉原消息失败 {r['message_id']}：{e}", flush=True)


def find_edited(run_id=None):
    """这一轮（单聊）开跑之后 Odo 才看到对方改过的、还没给这一轮看过的消息；没有返回 []。
    按 Odo 看到的时间（saved_at）算：开跑前几秒改的，同步还没赶上，这一轮手上一样是旧内容。"""
    run_id = run_id or store.current_run()
    r = store._run_row(run_id)
    if not r or not r["chat_id"] or not r["message_id"] or not r["started_at"]:
        return []
    c = store.db()
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (r["chat_id"],)).fetchone()
    if not ch or ch["chat_mode"] != "p2p":
        return []
    shown = set(store.get_meta(EDIT_KEY + run_id) or [])
    out = {}
    for x in c.execute("""SELECT e.id AS edit_id, e.content AS before, m.message_id, m.chat_id, m.msg_type, m.content, m.create_time, m.update_time
                          FROM message_edits e JOIN messages m ON m.message_id=e.message_id
                          WHERE m.chat_id=? AND m.sender_type='user' AND COALESCE(m.deleted,0)=0 AND e.saved_at >= ?
                          ORDER BY e.id""", (r["chat_id"], int(r["started_at"]))).fetchall():
        if x["edit_id"] in shown:
            continue
        # 连改几次的合成一条：旧内容取最早那版，编号都记上
        first = out.setdefault(x["message_id"], dict(x, edit_ids=[]))
        first["edit_ids"].append(x["edit_id"])
    return [x for x in out.values() if _letters(x["msg_type"], x["before"]) != _letters(x["msg_type"], x["content"])]


def mark_edit_shown(run_id, rows):
    store.set_meta(EDIT_KEY + run_id, sorted(set(store.get_meta(EDIT_KEY + run_id) or []) | {i for x in rows for i in x["edit_ids"]}))


def _edited_message(rows):
    from .userauth import _text
    def show(t, content):
        return re.sub(r"\s+", " ", _plain(_text(t, content) or f"[{t}]")).strip()[:300]
    lines = [f"  {x['message_id']}\n    原来「{show(x['msg_type'], x['before'])}」\n    现在「{show(x['msg_type'], x['content'])}」" for x in rows]
    return ("没发：这一轮开跑后，对方改了他的消息，你手上的是旧内容：\n" + "\n".join(lines) + "\n"
            "照现在这版重新想他要什么，草稿、在办、刚记的规则按旧内容写的一起改；不用提他改过消息。"
            "看过之后再发一次就放行，这一轮里就发出去，别留给下一轮。")


def check_fresh(run_id, to):
    """改已发的消息之前也看一眼：这一轮开跑后对方又说了、改了话，先给它看（发新消息的在 send_message 里查）"""
    if not run_id or _is_owner(_targets(to)):
        return
    pull_trigger(run_id)
    fresh = find_fresh(run_id)
    if fresh:
        mark_fresh_shown(run_id, fresh)
        raise FreshSend(_fresh_message(fresh))
    edited = find_edited(run_id)
    if edited:
        mark_edit_shown(run_id, edited)
        raise FreshSend(_edited_message(edited))


def mark_fresh_shown(run_id, rows):
    """给这一轮看过了：下次放行，并记成这一轮认领过（store.aware_of），待回不再为它另开一轮"""
    from . import owner
    store.set_meta(FRESH_KEY + run_id, sorted(set(store.get_meta(FRESH_KEY + run_id) or []) | {x["message_id"] for x in rows}))
    t = store.now()
    for x in rows:
        store.db().execute("""INSERT OR IGNORE INTO typing(message_id, chat_id, flow, started_at, expires_at, stopped_at, stop_reason, owner, run_id)
                              VALUES(?,?,?,?,?,?,?,?,?)""", (x["message_id"], x["chat_id"], "odo.fresh", t, t, t, "seen", owner.current(), run_id))
    store.db().commit()


def _fresh_message(rows):
    import datetime
    from .userauth import _text
    bj = datetime.timezone(datetime.timedelta(hours=8))
    lines = []
    for x in rows:
        at = datetime.datetime.fromtimestamp(int(x["create_time"] or 0) / 1000, bj).strftime("%H:%M:%S")
        text = re.sub(r"\s+", " ", _plain(_text(x["msg_type"], x["content"]) or f"[{x['msg_type']}]")).strip()
        lines.append(f"  {at}（{x['message_id']}）「{text[:300]}」")
    return ("没发：这一轮开跑后对方又说了，你还没看过：\n" + "\n".join(lines) + "\n"
            "先把这几条跟你在办的事合起来想：要改口径的改了（给别人的话也一样，比如替人问到的结果直接带上），"
            "合成一条再发；他还发了图片、文件就先下下来看。看过之后同样的命令再发一次就放行，这几条算这一轮接住了，不会另开一轮重复回。"
            "这条没发出去，别就这样收尾、留给下一轮：这一轮里发出去（新消息另一件事也一起回），真不用发了再写明为什么。")


# ---- 同一条还 @ 了别的智能体，它先办了：先给它看----
# 同事一条 @ 了 Odo 和另一个智能体，让转告第三个人一件事。那个智能体先在群里说已经私聊过了，
# 群聊那轮同一秒开跑、开场没带上这句，一分钟后又私聊说了一遍。群里的新话不拦（find_fresh 只管单聊），
# 只看这一种：这一包里同时 @ 了 Odo 和别的智能体的那几条，被 @ 的智能体在这一轮开跑后说了话。先拦一次、给它看；再发一次就放行。
# 记成 peer 不记成 fresh：看完不发才是多半该做的，不能让 runs.unsent 当成漏发去补。
PEER_KEY = "peer_shown:"
PEER_MARGIN = 30          # 开场那份群消息比开跑早几秒到十几秒取的，往前多看一点
PEER_PACK = 24 * 3600     # 这一包最早看到哪（下班后来的留到早上一起办）


class PeerSend(RepeatSend):
    """同一条还 @ 了别的智能体，它在这一轮开跑后说了话，先给它看，没发"""


def find_peer(run_id=None):
    """群聊这一轮接的、同时 @ 了别的智能体的消息，被 @ 的那个在开跑后说的、这一轮还没看过的话；没有返回 []"""
    from . import agentdir, groups
    from .grouppending import _bot_id, _mention_ids, said_of
    run_id = run_id or store.current_run()
    r = store._run_row(run_id)
    bot = _bot_id()
    if not r or not bot or not r["chat_id"] or not r["message_id"] or not r["started_at"]:
        return []
    c, cid = store.db(), r["chat_id"]
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (cid,)).fetchone()
    trig = c.execute("SELECT create_time FROM messages WHERE message_id=?", (r["message_id"],)).fetchone()
    if not ch or ch["chat_mode"] == "p2p" or not trig:
        return []
    # 前一轮接过的不算这一包
    prev = c.execute("""SELECT MAX(m.create_time) FROM agent_runs a JOIN messages m ON m.message_id=a.message_id
                        WHERE a.chat_id=? AND a.id<>? AND a.message_id<>? AND a.started_at<?""",
                     (cid, run_id, r["message_id"], r["started_at"])).fetchone()[0]
    since = max(int(prev or 0), int(trig["create_time"]) - PEER_PACK * 1000)
    names, asked, peers = store.bot_names(), {}, set()
    for m in c.execute("""SELECT * FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted,0)=0
                          AND create_time>? AND create_time<=?""", (cid, since, trig["create_time"])):
        ids = _mention_ids(m)
        others = {names[i] for i in ids if i != bot and i in names}   # 同一个机器人事件里是 ou_…、补拉的是 cli_…，按名字对
        if bot in ids and others:
            asked[m["message_id"]] = int(m["create_time"])
            peers |= others
    if not asked:
        return []
    shown = set(store.get_meta(PEER_KEY + run_id) or [])
    after = max(min(asked.values()), (int(r["started_at"]) - PEER_MARGIN) * 1000)
    return [dict(m, name=names.get(m["sender_id"])) for m in c.execute(
                """SELECT * FROM messages WHERE chat_id=? AND sender_type IN ('app','bot') AND COALESCE(deleted,0)=0
                   AND create_time>=? ORDER BY create_time""", (cid, after)).fetchall()
            if not store.is_odo(m) and m["message_id"] not in shown and (names.get(m["sender_id"]) in peers or m["parent_id"] in asked)
            and not agentdir.busy(groups.plain(said_of(m)))]


def _peer_message(rows):
    import datetime
    from .grouppending import shown_of
    bj = datetime.timezone(datetime.timedelta(hours=8))
    lines = []
    for x in rows:
        at = datetime.datetime.fromtimestamp(int(x["create_time"]) / 1000, bj).strftime("%H:%M:%S")
        text = re.sub(r"\s+", " ", _plain(shown_of(x))).strip()
        lines.append(f"  {at} {x['name'] or '别的智能体'}（{x['message_id']}）「{text[:300]}」")
    return ("没发：这一包里有一条同时 @ 了别的智能体，它在你开跑后已经说了：\n" + "\n".join(lines) + "\n"
            "同一件事只办一遍：它已经办了、或说了它来办的，你别再办，也别再跟同一个人说，在原消息上 ack 收尾。"
            "你要发的是它没办的、或者是另一件事，同样的命令再发一次就放行。")


# ---- 群里别的轮刚 @ 过同一个人、他还没回：先给它看（主人 12-07）----
# 群里：一位同事的私聊代回和一件在办 11 秒内各 @ 同一个人问了一遍同一件事，
# 措辞不同（相似度 0.49），find_repeat 拦不住；两轮 owner 都是 codex，find_taken 也分不开。
# 改按「做的事」拦：群里 SAME_ASK_WINDOW 内别的轮 @ 过同一个人、那人之后还没在群里说话，先拦一次、把那条给它看；
# 看过之后同样的命令再发一次就放行（真是另一件事）。手动发的（没有 run）不管。
SAME_ASK_WINDOW = 600
SAME_ASK_KEY = "same_ask_shown:"
_AT_RX = re.compile(r'user_id(?:=\\?"|\\?"\s*:\s*\\?")(ou_[A-Za-z0-9]+)')  # 文本的 <at user_id="…">、富文本 / 卡片的 "user_id": "…"


class SilentSend(RepeatSend):
    """默认不说话的群（silentgroup.py）：不是回主人 @Odo、引用 Odo 的，也没有他对这条的同意，没发"""


class SameAskSend(RepeatSend):
    """群里别的轮刚 @ 过同一个人、他还没回，先给它看，没发"""


def find_same_ask(to, content, run_id=None, now=None):
    """群里 SAME_ASK_WINDOW 内别的轮 @ 过这条也要 @ 的人、那人之后没说话、这一轮还没看过的那条；没有返回 None"""
    run_id = run_id if run_id is not None else store.current_run()
    if not run_id or not to:
        return None
    content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    ats = set(_AT_RX.findall(content_str)) - {"all"}
    if not ats:
        return None
    c = store.db()
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    ch = c.execute(f"SELECT chat_id, chat_mode FROM chats WHERE chat_id IN ({marks})", targets).fetchone()
    if not ch or ch["chat_mode"] != "group":
        return None
    shown = set(store.get_meta(SAME_ASK_KEY + run_id) or [])
    since = int(now or store.now()) - SAME_ASK_WINDOW
    rows = c.execute(f"""
        SELECT s.message_id, s.msg_type, s.content, s.sent_at, s.run_id FROM sends s
        LEFT JOIN messages m ON m.message_id = s.message_id
        WHERE (s.receive_id IN ({marks}) OR s.chat_id IN ({marks})) AND s.sent_at >= ?
          AND s.error IS NULL AND s.message_id IS NOT NULL AND s.run_id IS NOT NULL AND s.run_id != ?
          AND COALESCE(m.deleted, 0) = 0 AND COALESCE(s.flow, '') NOT LIKE '%.edit'
        ORDER BY s.id DESC""", (*targets, *targets, since, run_id)).fetchall()
    for r in rows:
        if r["message_id"] in shown:
            continue
        both = ats & set(_AT_RX.findall(r["content"] or ""))
        if not both:
            continue
        from . import atnames
        who = sorted(atnames.same_ids(both))   # 智能体答过了也算（12-28 起跟智能体说话一律 @，不算进来它每答一次就误拦一次）
        pm = ",".join("?" * len(who))
        spoke = c.execute(f"""SELECT 1 FROM messages WHERE chat_id IN ({marks}) AND sender_type IN ('user','bot','app') AND sender_id IN ({pm})
                              AND COALESCE(deleted,0)=0 AND create_time >= ? LIMIT 1""",
                          (*targets, *who, int(r["sent_at"]) * 1000)).fetchone()
        if spoke:
            continue
        from .userauth import _text
        return {"message_id": r["message_id"], "sent_at": r["sent_at"], "run_id": r["run_id"],
                "text": _text(r["msg_type"], r["content"])}
    return None


# ---- 群里一题两答----
# 同事在群里 @Odo 问了一句：群聊那轮和一个 Claude 会话转交的那轮（owner 都是 codex）
# 两分钟后各回了一条，谁都没看到对方。发到群里、--reply-to 同一条时，SAME_REPLY_WINDOW 内别的轮已经回过它、这一轮还没看过，
# 先拦一次、把那条给它看；同样的命令再发一次就放行（真有要补的新东西）。
# 12-16 私聊也一样：一件在办和回他的那轮 13 秒里各回了他同一条一遍，
# 说法几乎一样。在办只占住提的人的会话、两轮都是 codex，find_taken 和会话锁都拦不住。
# 私聊没带 --reply-to 的，按对方最后一条之后别的轮发过的算；给主人本人发的不拦（几个会话都会给他报事）。
# 后来又漏回过一条：答案都找好了，别的轮说别的事的两条各拦一次，
# 提示说「再发一次就放行」，再发又换另一条拦，Codex 当成别人回过了停手。近 8 天私聊拦了 278 次，64 次拿来拦的那条
# 引用的是更早的别的消息，没有一次是真重复。改成：引用着别的事的不拿来拦；要给它看的一次列全，看过一次就放行。
SAME_REPLY_WINDOW = 1800
SAME_REPLY_KEY = "same_reply_shown:"


class SameReplySend(RepeatSend):
    """别的轮刚回过同一条，先给它看，没发"""


def find_same_reply(to, reply_to, run_id=None, now=None):
    """SAME_REPLY_WINDOW 内别的轮回过 reply_to 这条（私聊没带 reply_to 的：对方最后一条之后别的轮发过的）、
    这一轮还没看过的那几条，新的在前；没有返回 []"""
    run_id = run_id if run_id is not None else store.current_run()
    if not run_id or not to:
        return []
    c = store.db()
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    ch = c.execute(f"SELECT chat_id, chat_mode FROM chats WHERE chat_id IN ({marks})", targets).fetchone()
    if not ch or ch["chat_mode"] not in ("group", "p2p"):
        return []
    if ch["chat_mode"] == "p2p" and _is_owner(targets):
        return []
    since = int(now or store.now()) - SAME_REPLY_WINDOW
    target = None  # 私聊：这次在回哪条（没引用就是他最后一条）；别的轮引用的是另一件事（两条中间 Odo 说过话）就不算
    if ch["chat_mode"] == "p2p":
        # 私聊：回的是同一条，或者对方最后一条之后别的轮发过，都算。只认 reply_to 会漏掉「一轮带了 --reply-to、
        # 另一轮没带」和「两轮各引用他连发的相邻两条」（Antigravity 12-16 复核 2a572dc 指出）
        last = c.execute("""SELECT message_id, create_time FROM messages WHERE chat_id=? AND sender_type='user' AND COALESCE(deleted, 0)=0
                            ORDER BY create_time DESC LIMIT 1""", (ch["chat_id"],)).fetchone()
        last_at = int((last["create_time"] or 0) / 1000) if last else None
        target = reply_to or (last and last["message_id"])
        if reply_to and last_at is not None:
            cond, args = "(s.reply_to=? OR s.sent_at >= ?)", [reply_to, last_at]
        elif reply_to:
            cond, args = "s.reply_to=?", [reply_to]
        elif last_at is not None:
            since = max(since, last_at)
            cond, args = "1=1", []
        else:
            return []
    elif reply_to:
        cond, args = "s.reply_to=?", [reply_to]
    else:
        return []
    from .userauth import _text
    out = []
    shown = set(store.get_meta(SAME_REPLY_KEY + run_id) or [])
    for r in c.execute(f"""
        SELECT s.message_id, s.msg_type, s.content, s.sent_at, s.run_id, s.reply_to FROM sends s
        LEFT JOIN messages m ON m.message_id = s.message_id
        WHERE (s.chat_id=? OR s.receive_id IN ({marks})) AND {cond} AND s.sent_at >= ?
          AND s.error IS NULL AND s.message_id IS NOT NULL AND s.run_id IS NOT NULL AND s.run_id != ?
          AND COALESCE(m.deleted, 0) = 0 AND COALESCE(s.flow, '') NOT LIKE '%.edit' AND COALESCE(s.msg_type, '') <> 'recall'
        ORDER BY s.id DESC""", (ch["chat_id"], *targets, *args, since, run_id)).fetchall():
        if r["message_id"] in shown or r["message_id"] in _replacing:
            continue
        if target and (store.quotes_elsewhere(ch["chat_id"], r["reply_to"], target) or store.quotes_elsewhere(ch["chat_id"], target, r["reply_to"])):
            continue
        out.append({"message_id": r["message_id"], "sent_at": r["sent_at"], "run_id": r["run_id"],
                    "text": _text(r["msg_type"], r["content"])})
    return out


# 群里回同事一个问题，同一轮先发口径说明、再发开发进度卡、
# 又发「明细拆好啦」和 Excel，4 条都引用她那条，进度卡夹在两段结论中间。
# 群里同一轮对同一条只回一条文字：后面要补的合进第一条（edit-note），文件、进度卡照常另发。
OWN_REPLY_TYPES = ("text", "post")


class OwnReplySend(RepeatSend):
    """这一轮在群里已经用文字回过同一条，没发"""


def find_own_reply(to, reply_to, run_id=None, msg_type="text"):
    """群里这一轮已经用文字回过 reply_to 那条（没撤回）就返回那条；私聊、不带 reply_to、不是文字的不管"""
    run_id = run_id if run_id is not None else store.current_run()
    if not run_id or not to or not reply_to or msg_type not in OWN_REPLY_TYPES:
        return None
    c = store.db()
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    ch = c.execute(f"SELECT chat_id, chat_mode FROM chats WHERE chat_id IN ({marks})", targets).fetchone()
    if not ch or ch["chat_mode"] != "group":
        return None
    r = c.execute(f"""
        SELECT s.message_id, s.msg_type, s.content, s.sent_at FROM sends s
        LEFT JOIN messages m ON m.message_id = s.message_id
        WHERE (s.chat_id=? OR s.receive_id IN ({marks})) AND s.reply_to=? AND s.run_id=?
          AND s.error IS NULL AND s.message_id IS NOT NULL AND s.msg_type IN ({",".join("?" * len(OWN_REPLY_TYPES))})
          AND COALESCE(m.deleted, 0) = 0 AND COALESCE(s.flow, '') NOT LIKE '%.edit'
        ORDER BY s.id LIMIT 1""", (ch["chat_id"], *targets, reply_to, run_id, *OWN_REPLY_TYPES)).fetchone()
    if not r:
        return None
    from .userauth import _text
    return {"message_id": r["message_id"], "sent_at": r["sent_at"], "text": _text(r["msg_type"], r["content"])}


def _own_reply_message(hit):
    preview = re.sub(r"\s+", " ", _plain(hit["text"])).strip()
    preview = preview if len(preview) <= 200 else preview[:199] + "…"
    return (f"没发：这一轮已经在群里回过这条（{hit['message_id']}）：「{preview}」。同一个问题群里只回一条文字，"
            f"要补的合进那条、整条重写：python3 -m odo edit-note {hit['message_id']} --flow <同一个 flow> --text \"…\"。"
            "文件照常 send-file，开发进度卡照常 dev card。")


def _same_reply_message(hits, reply_to):
    import datetime
    bj = datetime.timezone(datetime.timedelta(hours=8))
    lines = []
    for h in hits[:5]:
        preview = re.sub(r"\s+", " ", _plain(h["text"])).strip()
        preview = preview if len(preview) <= 200 else preview[:199] + "…"
        lines.append(f"- {datetime.datetime.fromtimestamp(h['sent_at'], bj).strftime('%H:%M:%S')}「{preview}」")
    if len(hits) > 5:
        lines.append(f"- 更早还有 {len(hits) - 5} 条")
    what = f"回过这条（{reply_to}）或在它之后发过" if reply_to else "在对方最后一条之后发过"
    return (f"没发：另一轮已经在这个会话里{what}（北京时间）：\n" + "\n".join(lines) + "\n"
            "先看这几句是不是在答对方这条：已经答了就别再回，在办里记一笔；"
            "说的是别的事，就是还没人回他，这条仍归你，别停手：同样的命令原样再发一次就放行。"
            "答了一部分、你有它没说到的新东西，只写新的那句再发，别重复它说过的。")


def mark_same_ask_shown(run_id, hit):
    store.set_meta(SAME_ASK_KEY + run_id, sorted(set(store.get_meta(SAME_ASK_KEY + run_id) or []) | {hit["message_id"]}))


def _same_ask_message(hit):
    import datetime
    at = datetime.datetime.fromtimestamp(hit["sent_at"], datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M:%S")
    preview = re.sub(r"\s+", " ", _plain(hit["text"])).strip()
    preview = preview if len(preview) <= 200 else preview[:199] + "…"
    return (f"没发：北京时间 {at} 另一轮已经在这个群里 @ 过同一个人（{hit['message_id']}），他还没回：「{preview}」。"
            f"是同一件事就别再问，等他回（在办的改下次时间、把这条记进去）；确实是另一件事，同样的命令再发一次就放行。")


# ---- 撤回过的话又发一遍----
# 在办请一位同事改一样东西、还加急过，后来提的人改找别人，那条被撤了；
# 再后来又指回他，在办当新事从头问了他一遍，话几乎一样。别的拦截都不看撤回的消息，所以没拦住。
# 他那边是：一条请求、一次加急、一条「撤回了一条消息」、又一条一样的请求。
# 改成：RECALLED_WINDOW 内别的轮在这个会话撤过一条说同一件事的（有同一个型号 / 单号、相似度够，或者整段很像），
# 先拦一次、把撤回的那条给它看；同样的命令再发一次就放行。这一轮自己撤、自己改了重发的不拦（它知道自己干了什么）。
RECALLED_WINDOW = 86400
RECALLED_RATIO = 0.35        # 有同一个型号 / 单号时的门槛（真实例子两版各 0.46、0.40）
RECALLED_RATIO_NO_ID = 0.6   # 没有共同的型号 / 单号，整段要很像才算
RECALLED_KEY = "recalled_same_shown:"
MERGED_REASON = "合成一条新版"   # onemessage.update 撤旧版时写的理由
_CODE_RX = re.compile(r"[A-Za-z][A-Za-z0-9-]*\d[A-Za-z0-9-]*|\d[A-Za-z0-9-]*[A-Za-z][A-Za-z0-9-]*")  # 带字母的型号、单号；纯数字不算


class RecalledSameSend(RepeatSend):
    """别的轮撤回过一条说同一件事的，又要当新事发一遍，先给它看，没发"""


def _codes(text):
    return {x.upper() for x in _CODE_RX.findall(_plain(text))}


def find_recalled_same(to, msg_type, content, run_id=None, now=None):
    """RECALLED_WINDOW 内别的轮在这个会话撤回过、说的是同一件事、这一轮还没看过的那条；没有返回 None。
    返回 {message_id, sent_at, recalled_at, reason, urgent, text}"""
    from .userauth import _text
    run_id = run_id if run_id is not None else store.current_run()
    if not run_id or not to:
        return None
    targets = sorted(_targets(to))
    if _is_owner(targets):
        return None
    content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    text = _text(msg_type, content_str)
    norm = _norm(text)
    if len(norm) < REPEAT_MIN_CHARS:
        return None
    codes = _codes(text)
    c = store.db()
    marks = ",".join("?" * len(targets))
    shown = set(store.get_meta(RECALLED_KEY + run_id) or [])
    since = int(now or store.now()) - RECALLED_WINDOW
    import difflib
    for rc in c.execute(f"""SELECT message_id, sent_at, content FROM sends
                            WHERE msg_type='recall' AND error IS NULL AND sent_at >= ?
                              AND (receive_id IN ({marks}) OR chat_id IN ({marks}))
                              AND COALESCE(run_id, '') != ?
                            ORDER BY id DESC""", (since, *targets, *targets, run_id)).fetchall():
        om = rc["message_id"]
        if not om or om in shown:
            continue
        if MERGED_REASON in (rc["content"] or ""):   # 换成了写全的新版（onemessage.update），不是撤了不找他
            continue
        # 原话和后来改过的几版都比，取最像的那版
        best, best_text = 0.0, None
        for r in c.execute("""SELECT msg_type, content FROM sends WHERE message_id=? AND error IS NULL
                              AND msg_type IN ('text', 'interactive', 'post') ORDER BY id""", (om,)):
            old = _text(r["msg_type"], r["content"])
            same_code = bool(codes & _codes(old))
            ratio = difflib.SequenceMatcher(None, norm, _norm(old)).ratio()
            if ratio >= (RECALLED_RATIO if same_code else RECALLED_RATIO_NO_ID) and ratio > best:
                best, best_text = ratio, old
        if best_text is None:
            continue
        try:
            reason = (json.loads(rc["content"] or "{}") or {}).get("reason")
        except ValueError:
            reason = None
        urgent = c.execute("SELECT 1 FROM sends WHERE message_id=? AND msg_type='urgent' AND error IS NULL LIMIT 1",
                           (om,)).fetchone() is not None
        first = c.execute("SELECT MIN(sent_at) FROM sends WHERE message_id=? AND error IS NULL", (om,)).fetchone()[0]
        return {"message_id": om, "sent_at": first or rc["sent_at"], "recalled_at": rc["sent_at"],
                "reason": reason, "urgent": urgent, "text": best_text}
    return None


def mark_recalled_same_shown(run_id, hit):
    store.set_meta(RECALLED_KEY + run_id, sorted(set(store.get_meta(RECALLED_KEY + run_id) or []) | {hit["message_id"]}))


def _recalled_same_message(hit):
    import datetime
    tz = datetime.timezone(datetime.timedelta(hours=8))
    sent = datetime.datetime.fromtimestamp(hit["sent_at"], tz).strftime("%H:%M")
    gone = datetime.datetime.fromtimestamp(hit["recalled_at"], tz).strftime("%H:%M")
    preview = re.sub(r"\s+", " ", _plain(hit["text"])).strip()
    preview = preview if len(preview) <= 200 else preview[:199] + "…"
    why = f"（撤回时写的理由：{hit['reason']}）" if hit.get("reason") else ""
    seen = "他收到过加急，也看到过一条「撤回了一条消息」" if hit.get("urgent") else "他那边看到过一条「撤回了一条消息」"
    return (f"没发：北京时间 {sent} 已经跟他说过同一件事（{hit['message_id']}），{gone} 被另一轮撤回了{why}：「{preview}」。"
            f"{seen}，这条再当新事从头说一遍，他看到的就是同样的话来了两回。"
            "先想撤回时的理由还在不在：还在就别找他。确实还得找他，就接着撤回那条说："
            "开头一句交代为什么又来找他（例如「刚才撤回的那条，查下来还是得麻烦你…」），只写这回跟上回不一样的地方，别把原话再抄一遍。"
            "改好了同样的命令再发一次就放行。")


def _repeat_message(hit):
    import datetime
    at = datetime.datetime.fromtimestamp(hit["sent_at"], datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M:%S")
    preview = re.sub(r"\s+", " ", _plain(hit["text"])).strip()
    preview = preview if len(preview) <= 80 else preview[:79] + "…"
    return (f"没发：北京时间 {at} 已经给这个会话发过几乎一样的内容（{hit['message_id']}，相似度 {int(hit['ratio'] * 100)}%）："
            f"「{preview}」。多半是另一个会话已经报过了，先去查看页确认；确实要再发一遍就加 --repeat。")


def quote_target(to, reply_to):
    """带 --reply-to 发的，要不要在飞书里显示成引用回复（主人 12-01 点头）：返回要引用的 message_id 或 None。
    群里一律引用；单聊只在回的不是对方最后一条时引用（回最后一条还挂引用显得啰嗦）。
    单聊话题里的一律引用：飞书默认回进同一个话题，不引用就落到外面的主聊天里了（主人 12-24）。
    那条不在这个会话里、库里查不到的不引用，照常发新消息。"""
    if not reply_to or not to:
        return None
    c = store.db()
    m = c.execute("SELECT chat_id, create_time, thread_id, root_id FROM messages WHERE message_id=?", (reply_to,)).fetchone()
    if not m or m["chat_id"] not in _targets(to):
        return None
    if m["thread_id"] and m["root_id"]:
        return reply_to
    ch = c.execute("SELECT chat_mode FROM chats WHERE chat_id=?", (m["chat_id"],)).fetchone()
    if ch and ch["chat_mode"] == "group":
        return reply_to
    later = c.execute("""SELECT 1 FROM messages WHERE chat_id=? AND sender_type='user' AND message_id<>?
                         AND create_time > ? LIMIT 1""", (m["chat_id"], reply_to, m["create_time"])).fetchone()
    return reply_to if later else None


class ThreadSend(ValueError):
    """--in-thread 要回在话题里，回不进去：不发，也不退回去发群新消息"""


def thread_target(to, reply_to):
    """--in-thread 要回的那条：得是这个会话里的、没撤回的。不合适抛 ThreadSend（只看库，不联网）。
    单聊也能开话题（12-24 实测）"""
    if not reply_to:
        raise ThreadSend("没发：--in-thread 要带 --reply-to，写明回在哪条消息的话题里")
    c = store.db()
    m = c.execute("SELECT chat_id, deleted FROM messages WHERE message_id=?", (reply_to,)).fetchone()
    if not m or m["chat_id"] not in _targets(to):
        raise ThreadSend(f"没发：{reply_to} 不在这个群里或库里查不到，没法回在它的话题里，也没有改发到群里")
    if m["deleted"]:
        raise ThreadSend(f"没发：{reply_to} 已经撤回了，没法回在它的话题里，也没有改发到群里")
    return reply_to


def _live_thread(reply_to):
    """发之前去飞书看那条现在属于哪个话题（还不是话题返回 None）。读不到、已撤回就不发"""
    try:
        m = client().get_message(reply_to)
    except FeishuError as e:
        raise ThreadSend(f"没发：去飞书读 {reply_to} 没读到（{e}），没法回在它的话题里，也没有改发到群里") from e
    if not m or m.get("deleted"):
        raise ThreadSend(f"没发：{reply_to} 已经撤回了，没法回在它的话题里，也没有改发到群里")
    return m.get("thread_id")


def _thread_of(message_id):
    """已经发出去的消息在哪个话题；读不到当不知道，不能因为核对失败说成没发"""
    try:
        return (client().get_message(message_id) or {}).get("thread_id") if message_id else None
    except Exception:
        return None


def _check_thread(data, want):
    """发完核对落在哪个话题。对不上只报出来，不自动撤回"""
    got = data.get("thread_id") or _thread_of(data.get("message_id"))
    if got and (not want or got == want):
        return {**data, "thread_id": got}
    where = f"落在另一个话题 {got}" if got else "飞书没返回话题号，可能落在了群里"
    return {**data, "thread_id": got, "thread_warning":
            f"已经发出去了，别重发：{data.get('message_id')} {where}（要回的话题是 {want or '新开的'}）。先核对它落在哪，再定要不要撤回"}


def send_message(to, msg_type, content, identity=None, flow=None, to_type="chat_id", uuid=None, reply_to=None,
                 mood=None, asks=None, in_thread=False):
    """in_thread：只回在 reply_to 那条的话题里，回不进去抛 ThreadSend，不退回去发群新消息"""
    if in_thread:
        thread_target(to, reply_to)
    from . import grouppending
    if grouppending.blocked_group(store.current_run()) in _targets(to):
        raise TakenSend("没发：这是从群里看到、替人在私聊办的事，那个群里不说话。要说的发到本人私聊")
    from . import consent
    consent.guard(to, to_type, msg_type, content, flow)
    if _guard_claude:
        from . import owner
        targets = _targets(to)
        if owner.is_side() and not _is_owner(targets) and not _claude_keeps(targets):
            content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error="claude: 交给 Codex 发")
            raise ClaudeSend(_claude_message(to))
    if _pace and msg_type in ("text", "interactive", "post"):
        wait = typing_wait(to, msg_type, content, reserve=True)
        if wait > 0:
            import time
            time.sleep(wait)
    if not _guard_repeats:
        return _send_message(to, msg_type, content, identity, flow, to_type, uuid, reply_to, mood, asks, in_thread=in_thread)
    import fcntl
    import os
    from .config import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    # 两个会话几乎同时发时，先查后发要串起来，不然两边都查到「没发过」
    run_id = store.current_run()
    if run_id and not _is_owner(_targets(to)):
        pull_trigger(run_id)  # 要联网，放在排队的锁外面
    with open(os.path.join(DATA_DIR, "send.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        from . import sendattempts
        done = sendattempts.settle(to, msg_type, content_str)
        if done:
            return _check_thread(done, _thread_of(reply_to)) if in_thread else done  # 就是刚才发到一半断了的那条，飞书已经收下了
        taken = find_taken(to, reply_to)
        if taken:
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error=f"taken: {taken['owner']} {taken.get('message_id') or 'typing'}")
            raise TakenSend(_taken_message(taken))
        fresh = find_fresh(run_id) if run_id and not _is_owner(_targets(to)) else []
        if fresh:
            mark_fresh_shown(run_id, fresh)
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error="fresh: " + ",".join(x["message_id"] for x in fresh))
            raise FreshSend(_fresh_message(fresh))
        edited = find_edited(run_id) if run_id and not _is_owner(_targets(to)) else []
        if edited:
            mark_edit_shown(run_id, edited)
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error="fresh: edit " + ",".join(x["message_id"] for x in edited))
            raise FreshSend(_edited_message(edited))
        peer = find_peer(run_id) if run_id and not _is_owner(_targets(to)) else []
        if peer:
            store.set_meta(PEER_KEY + run_id, sorted(set(store.get_meta(PEER_KEY + run_id) or []) | {x["message_id"] for x in peer}))
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error="peer: " + ",".join(x["message_id"] for x in peer))
            raise PeerSend(_peer_message(peer))
        hit = find_repeat(to, msg_type, content)  # 云朵会被 _norm 去掉，不用先加
        if hit:
            msg = _repeat_message(hit)
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error=f"repeat: {hit['message_id']}")
            raise RepeatSend(msg)
        mine = find_own_reply(to, reply_to, run_id, msg_type)
        if mine:
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error=f"own_reply: {mine['message_id']}")
            raise OwnReplySend(_own_reply_message(mine))
        twins = find_same_reply(to, reply_to, run_id)
        if twins:
            store.set_meta(SAME_REPLY_KEY + run_id, sorted(set(store.get_meta(SAME_REPLY_KEY + run_id) or []) | {x["message_id"] for x in twins}))
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error="same_reply: " + ",".join(x["message_id"] for x in twins))
            raise SameReplySend(_same_reply_message(twins, reply_to))
        same = find_same_ask(to, content_str, run_id)
        if same:
            mark_same_ask_shown(run_id, same)
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error=f"same_ask: {same['message_id']}")
            raise SameAskSend(_same_ask_message(same))
        gone = find_recalled_same(to, msg_type, content, run_id)
        if gone:
            mark_recalled_same_shown(run_id, gone)
            store.log_send(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
                           identity=identity, flow=flow, asks=0, error=f"recalled_same: {gone['message_id']}")
            raise RecalledSameSend(_recalled_same_message(gone))
        return _send_message(to, msg_type, content, identity, flow, to_type, uuid, reply_to, mood, asks, track=True,
                             in_thread=in_thread)


def auto_uuid(to, msg_type, content_str):
    """防重号：给谁 + 内容 + 这条已经记下发成过几次。飞书 1 小时内同号只发一条、第二次返回原来那条（12-01 实测）。
    发出去了但没记下来（发版重启掐断，对方收到两条）→ 次数没变、同号，重发不会多一条；
    记下来了又特意再发（--repeat、撤回后重发）→ 次数变了、换号，照常发。"""
    import hashlib
    n = store.db().execute("""SELECT COUNT(*) FROM sends WHERE receive_id=? AND msg_type=? AND content=? AND error IS NULL
                              AND message_id IS NOT NULL""", (to, msg_type, content_str)).fetchone()[0]
    # 没记下来的那条被撤了，次数不会变：这个会话一小时内撤过几条也算进号里，不然重发会被飞书当成撤掉的那条
    targets = sorted(_targets(to))
    marks = ",".join("?" * len(targets))
    n += store.db().execute(f"""SELECT COUNT(*) FROM sends WHERE msg_type='recall' AND error IS NULL AND sent_at >= ?
                                AND (receive_id IN ({marks}) OR chat_id IN ({marks}))""",
                            (store.now() - 3600, *targets, *targets)).fetchone()[0]
    return "odo-" + hashlib.sha1("\0".join((to, msg_type, content_str, str(n))).encode()).hexdigest()


def _send_message(to, msg_type, content, identity=None, flow=None, to_type="chat_id", uuid=None, reply_to=None,
                  mood=None, asks=None, track=False, in_thread=False):
    """发任意类型消息并落库，返回飞书返回的消息对象（含 message_id、chat_id）。

    发送成功后撤掉这个会话里挂着的 Typing；reply_to 是在回复哪条消息（那条上的 Typing 一定撤）。
    asks：这条是不是在向对方提问（对方回答时才挂 Typing）；不传按有没有以问号结尾的句子判断。
    mood：Odo 现在的状态（见 MOODS），文字消息加在末尾；不传就不加（11-24 起不再自动推断）。
    """
    if to_type not in ID_TYPES:
        raise ValueError(f"to_type 只能是 {ID_TYPES}")
    from . import silentgroup
    silentgroup.gate_send(to, reply_to)
    if msg_type == "text" and mood:
        c = json.loads(content) if isinstance(content, str) else dict(content)
        c["text"] = with_mood(c.get("text", ""), mood)
        content = c
    content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    if asks is None:
        asks = is_question(msg_type, content_str)
    log = dict(receive_id=to, receive_id_type=to_type, msg_type=msg_type, content=content_str,
               identity=identity, flow=flow, asks=1 if asks else 0, reply_to=reply_to)
    thread = _live_thread(reply_to) if in_thread else None
    from . import drain, sendattempts
    with drain.hold():   # 停机要等发送和发送记录都做完（drain.py）
        attempt = sendattempts.begin(log) if track else None
        try:
            uid = uuid or auto_uuid(to, msg_type, content_str)
            quote = reply_to if in_thread else quote_target(to, reply_to)
            data = None
            if quote:
                try:
                    data = client().reply_message(quote, msg_type, content_str, uuid=uid, **({"in_thread": True} if in_thread else {}))
                except FeishuError as e:
                    if sendattempts.unsure(e):
                        raise   # 引用回复可能已经发到了，别再补发一条新的
                    if in_thread:
                        raise ThreadSend(f"没发：飞书没让回在 {quote} 的话题里（{e}），也没有改发到群里") from e
                    data = None   # 那条被撤回了之类：退回发新消息
            if data is None:
                data = client().send_message(to, msg_type, content_str, receive_id_type=to_type, uuid=uid)
        except Exception as e:
            store.log_send(error=str(e), **log)
            sendattempts.failed(attempt, e.__cause__ if isinstance(e, ThreadSend) else e)
            raise
        chat_id = data.get("chat_id")
        store.log_send(message_id=data.get("message_id"), chat_id=chat_id, **log)
        sendattempts.end(attempt)
    if chat_id:
        store.register_chat(chat_id, "send", peer_open_id=to if to_type == "open_id" else None)
        item = dict(data)
        item["body"] = {"content": content_str}  # 卡片按原始 JSON 存，和同步时一致
        store.upsert_message(item)
    from . import reactions
    reactions.after_send(chat_id, reply_to)
    return _check_thread(data, thread) if in_thread else data


def send_card(to, title, body, identity, flow, template="blue", to_type="chat_id", uuid=None, reply_to=None,
              mood=None, asks=None):
    """发 Odo 标准卡片。identity 记进发送记录；卡片底部灰字只在第一次找这个人时显示（first_contact）。"""
    if not identity:
        raise ValueError("卡片必须写明这次 Odo 的身份（identity）")
    from .identity import foot
    identity = foot(identity)
    mood = ration_mood(to, mood)
    from . import atnames
    chat = to if to_type == "chat_id" else None
    bot = atnames.agent(chat, reply_to, json.dumps(body, ensure_ascii=False))
    if bot:
        body = f"<at id={bot}></at>\n{body}" if isinstance(body, str) else [f"<at id={bot}></at>", *(body or [])]
    if isinstance(body, list) and body and body[-1] != "---":
        body = [*body[:-1], drop_final_period(body[-1])]
    elif isinstance(body, str):
        body = drop_final_period(body)
    from . import silentgroup
    if silentgroup.approving(to):
        pass   # 主人点过「发」的那张照他看到的发，不再换字
    elif isinstance(body, str):
        body = ration_tilde(to, emojipick.vary_text(body, to))
    elif isinstance(body, list) and any(isinstance(b, str) and "～" in b for b in body):
        joined = "\n".join(b for b in body if isinstance(b, str))
        if ration_tilde(to, joined) != joined:
            body = [drop_tilde(b) if isinstance(b, str) else b for b in body]
    title = ration_tilde(to, title)
    return send_message(to, "interactive", build_card(with_mood(title, mood), body, identity if first_contact(to) else None, template),
                        identity=identity, flow=flow, to_type=to_type, uuid=uuid, reply_to=reply_to, asks=asks)


def send_note(to, text, flow, footnote=None, identity=None, to_type="chat_id", uuid=None, reply_to=None, mood=None,
              asks=None, at="auto", in_thread=False):
    """发日常消息：默认普通消息（富文本，见 build_post）；要上色、带 footnote 的才用不带标题栏的卡片（build_note，见 note_as_card）。mood 加在正文末尾，不传就不加、给了也限量（ration_mood）。
    footnote（「替小禾问」）同一句 FOOTNOTE_GAP 内给这个人带过就不再带。
    at：默认 "auto"＝群里回某人那条就 @ 他（reply_mention）；给 open_id 就 @ 那个人；None / False 不 @。
    跟别的智能体直接说话的一律 @ 它；正文里叫了名字、没 @ 的换成真的 @（None / False 时不换）。见 atnames。
    in_thread：回在 reply_to 那条的话题里（见 send_message）。"""
    from .identity import foot
    need_text(text)
    from . import atnames
    chat, call = to if to_type == "chat_id" else None, at is not None and at is not False
    bot = atnames.agent(chat, reply_to, text) if at == "auto" or not call else None
    if bot:   # 跟智能体说话一律 @，--no-at 也不例外（主人 12-28）
        at, text = bot, atnames.drop_name(text, bot)
    elif at == "auto":
        at, text = reply_mention(chat, reply_to, text)
        if at and quote_target(to, reply_to):
            at = None   # 群里已经引用他那条了，飞书会提醒他，不用再 @
    if call:
        text = atnames.fill(chat, reply_to, text, at)
    identity, footnote = foot(identity), foot(footnote)
    from . import silentgroup
    text = drop_final_period(text)
    if not silentgroup.approving(to):   # 主人点过「发」的那条照他看到的发，不再换字
        text = emojipick.vary_text(text, to)   # 表情在同组里换着用、学同事的（主人 12-10）
        text = ration_la(to, ration_tilde(to, text))   # 先匀「～」：去掉后只剩「啦」的，「啦」就留着
    text = with_mood(text, ration_mood(to, mood))
    if footnote and not footnote_due(to, footnote):
        footnote = None
    if bot or atnames.first(text):   # 有的智能体只读得到纯文字，卡片、富文本 @ 它没反应（12-27 实测）
        text = agent_text(f'<at user_id="{at}"></at> {text}' if bot else text)
        return send_message(to, "text", {"text": text}, identity=identity, flow=flow, to_type=to_type,
                            uuid=uuid, reply_to=reply_to, asks=asks, in_thread=in_thread)
    if note_as_card(text, footnote):
        if at:  # 分块的 @ 单独一行，小标题才认得出、上得了色
            text = f"<at id={at}></at>{chr(10) if is_blocks(text) else ' '}{text}"
        return send_message(to, "interactive", build_note(text, footnote), identity=identity, flow=flow, to_type=to_type,
                            uuid=uuid, reply_to=reply_to, asks=asks, in_thread=in_thread)
    return send_message(to, "post", build_post(text, at), identity=identity, flow=flow, to_type=to_type,
                        uuid=uuid, reply_to=reply_to, asks=asks, in_thread=in_thread)


def edit_note(message_id, text, flow, footnote=None, identity=None, mood=None):
    """把 Odo 已经发出的一条日常消息改成新内容（主人 11-24：先回了「收到，弄好跟你说」的，办完改那条，不再多发一条）。

    卡片（14 天内）用改卡片接口；普通消息（send_note 11-25 起默认发的）用编辑消息接口，飞书限 24 小时内、最多改 20 次。改动记进 sends（flow 后缀 .edit），
    库里那条消息的旧内容存进 message_edits。注意：编辑不会给对方新提醒，对方要马上知道的事还是另发。
    """
    from . import silentgroup
    need_text(text)
    silentgroup.gate_edit(message_id)
    text = drop_final_period(text)
    text = with_mood(text, mood)
    # 改消息不重挑表情（改个错字表情不该跟着变），停用的由 note_markdown / build_post 换掉（emotion.to_codes）
    row = store.db().execute("SELECT chat_id, receive_id, receive_id_type, msg_type, reply_to FROM sends WHERE message_id=? ORDER BY id LIMIT 1",
                             (message_id,)).fetchone()
    if row:   # 原来那条系统补过 @ 的，改完还在
        from . import atnames
        chat, reply_to = row["chat_id"], dict(row).get("reply_to")
        bot = atnames.agent(chat, reply_to, text)
        if bot:
            text = f'<at user_id="{bot}"></at>{chr(10) if is_blocks(text) else " "}{atnames.drop_name(text, bot)}'
        text = atnames.fill(chat, reply_to, text)
    kind = (dict(row).get("msg_type") if row else None) or "interactive"
    if kind in ("post", "text"):  # 普通消息只能改成普通消息（11-25 起日常消息默认普通消息）
        if footnote:
            text = f"{text}\n{footnote}"
        content_str = json.dumps(build_post(strip_card_marks(text)), ensure_ascii=False)
        kind = "post"
    else:
        content_str = json.dumps(build_note(text, footnote), ensure_ascii=False)
    log = dict(receive_id=row["receive_id"] if row else None, receive_id_type=row["receive_id_type"] if row else None,
               msg_type=kind, content=content_str, identity=identity, flow=f"{flow}.edit", asks=0)
    try:
        if kind == "post":
            client().edit_message(message_id, "post", content_str)
        else:
            client().update_card(message_id, content_str)
    except Exception as e:
        store.log_send(message_id=message_id, chat_id=row["chat_id"] if row else None, error=str(e), **log)
        raise
    store.log_send(message_id=message_id, chat_id=row["chat_id"] if row else None, **log)
    item = client().get_message(message_id)  # 拉回飞书上的新版本，和同步时的写法一致
    if not item:
        item = {"message_id": message_id, "chat_id": row["chat_id"] if row else None, "body": {"content": content_str}}
    elif kind != "post" and store._card_fallback((item.get("body") or {}).get("content")):
        # 卡片刚改完，飞书多半只回「请升级至最新版本客户端」降级版，库里就一直是旧文字（主人 12-16）：存刚发上去的这张
        item = {**item, "body": {**(item.get("body") or {}), "content": content_str}}
    if item.get("chat_id"):
        store.record_own_edit(item)
    return {"message_id": message_id, "chat_id": item.get("chat_id")}


# ---- 改完的话跟上面还在的那条一样----
# 对方读过前一天的要求没回，第二天早上回在下面短催了一句、他没读；提的人让再提醒，Codex 照拦截提示
# 去改那句短催，怕他只看到新版，把前一天的要求整段抄了进去，他打开就是一样的话来两遍。新发的有 find_repeat / samey 管，改消息没人管。
# 线上回放（截至 12-22）：110 次改文字消息只命中这一次（0.74），没有误拦。
ECHO_DAYS = 3
ECHO_RATIO = 0.6


def find_echo(message_id, text, now=None):
    """把 message_id 改成 text 之后，会不会跟这段对话里 ECHO_DAYS 天内另一条还在的文字消息几乎一样：返回那条，没有返回 None。
    新内容里的单号 / SKU 要都在那条里出现过（换了单号是另一件事）；卡片多是系统模板，不比；那条改过的比最新一版。"""
    import difflib
    from .userauth import _text
    c = store.db()
    row = c.execute("SELECT chat_id, msg_type FROM sends WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1", (message_id,)).fetchone()
    norm = _norm(text)
    if not row or not row["chat_id"] or row["msg_type"] not in ("post", "text") or len(norm) < REPEAT_MIN_CHARS:
        return None
    ids = set(_ID_RX.findall(_plain(text)))
    seen = set()
    for r in c.execute("""SELECT s.message_id, s.msg_type, s.content, s.sent_at FROM sends s
                          LEFT JOIN messages m ON m.message_id = s.message_id
                          WHERE s.chat_id=? AND s.message_id IS NOT NULL AND s.message_id<>? AND s.sent_at >= ?
                            AND s.error IS NULL AND s.msg_type IN ('post', 'text') AND COALESCE(m.deleted, 0) = 0
                            AND NOT EXISTS (SELECT 1 FROM sends x WHERE x.message_id = s.message_id
                                            AND x.msg_type = 'recall' AND x.error IS NULL)
                          ORDER BY s.id DESC""", (row["chat_id"], message_id, int(now or store.now()) - ECHO_DAYS * 86400)):
        if r["message_id"] in seen:
            continue
        seen.add(r["message_id"])
        old = _text(r["msg_type"], r["content"])
        if ids <= set(_ID_RX.findall(_plain(old))) and difflib.SequenceMatcher(None, norm, _norm(old)).ratio() >= ECHO_RATIO:
            return {"message_id": r["message_id"], "text": old}
    return None


def read_by_anyone(message_id):
    """这条有没有人读过：库里记过已读就算，否则现查飞书（查的结果顺手存进库）。查不了按读过算，不误拦。"""
    if store.db().execute("SELECT 1 FROM msg_reads WHERE message_id=? LIMIT 1", (message_id,)).fetchone():
        return True
    try:
        items = client().read_users(message_id)
    except Exception:
        return True
    store.replace_reads(message_id, [(i.get("user_id"), i.get("timestamp")) for i in items])
    return bool(items)


EDIT_WINDOW = {"post": 86400, "text": 86400, "interactive": 14 * 86400}   # 秒：飞书能改多久（普通消息 24 小时，卡片 14 天）
EDIT_MAX = 20   # 普通消息最多改 20 次


def self_correction(to, reply_to, window=None, now=None):
    """要发的这条是在回 Odo 自己发的、对方还没读也没回的那条（主人 12-16：同事 6 分钟收到三条。
    对方每条几秒内就读了的，按下面的放行条件不会拦；拦的是对方还没读时的叠消息）：返回那条的情况，该放行返回 None。
    window（秒）给了就只看这么久以内发的那条。
    放行的：回的不是 Odo 发的；那条已撤回；超过能改的期限或改满次数；对方在那之后说过话；已经有人读了；查不了已读。"""
    if not to or not reply_to:
        return None
    c = store.db()
    first = c.execute("""SELECT msg_type, sent_at FROM sends WHERE message_id=? AND error IS NULL
                         AND COALESCE(flow, '') NOT LIKE '%.edit' AND COALESCE(msg_type, '') <> 'recall' ORDER BY id LIMIT 1""",
                      (reply_to,)).fetchone()
    if not first:
        return None
    kind = first["msg_type"] or "interactive"
    age = int(now or store.now()) - int(first["sent_at"] or 0)
    if kind not in EDIT_WINDOW or age > EDIT_WINDOW[kind] - 600 or (window is not None and age > window):
        return None
    if c.execute("SELECT 1 FROM sends WHERE message_id=? AND msg_type='recall' AND error IS NULL", (reply_to,)).fetchone() \
            or c.execute("SELECT 1 FROM messages WHERE message_id=? AND deleted=1", (reply_to,)).fetchone():
        return None
    edits = c.execute("SELECT COUNT(*) FROM sends WHERE message_id=? AND flow LIKE '%.edit' AND error IS NULL",
                      (reply_to,)).fetchone()[0]
    if kind != "interactive" and edits >= EDIT_MAX:
        return None
    if _their_last(to) >= int(first["sent_at"]):
        return None
    if read_by_anyone(reply_to):
        return None
    return {"message_id": reply_to, "sent_at": first["sent_at"], "edited": edits}


def _self_correction_message(hit):
    import datetime
    at = datetime.datetime.fromtimestamp(hit["sent_at"], datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M")
    om = hit["message_id"]
    done = "那条已经改过了，" if hit["edited"] else ""
    return (f"没发：你回的是自己北京时间 {at} 发的那条（{om}），对方还没读、也没回。{done}别另发一条更正或收回。\n"
            f"- 说法要改：`edit-note {om} --text …`，对方读到的只有新版，写现在的事，不提「刚才」「认错了」「更正」；"
            "再往上你说过的要求还在，不用抄进来，只写这回要他做的\n"
            f"- 整件事不用问了：`recall {om} --flow …`；这段对话里你后面发的、同一件事对方也没读的几条一起撤\n"
            "对方读了没回、要改说法的，撤回重发；已经回了的，在他那条下面回一句（手册「改内容先看他读没读」）。")


def edit_card(message_id, card_json, flow, clicked=False):
    """把 Odo 发过的一张卡片整张换成 card_json（14 天内）。给带表格等 edit_note 拼不出来的卡片用（主人 11-26：
    答案漏查了一部分，补上后改原卡片，不另发一条）。编辑不会给对方新提醒。
    clicked：卡片被点了、把结果写回去（choices.update_progress），不算 Odo 主动改话。"""
    if not clicked:
        from . import silentgroup
        silentgroup.gate_edit(message_id)
    card = json.loads(card_json) if isinstance(card_json, str) else card_json
    content_str = json.dumps(card, ensure_ascii=False)
    row = store.db().execute("SELECT chat_id, receive_id, receive_id_type, msg_type FROM sends WHERE message_id=? ORDER BY id LIMIT 1",
                             (message_id,)).fetchone()
    if row and (row["msg_type"] or "interactive") != "interactive":
        raise SystemExit("这条不是卡片，改普通消息用 edit-note --text")
    log = dict(receive_id=row["receive_id"] if row else None, receive_id_type=row["receive_id_type"] if row else None,
               msg_type="interactive", content=content_str, flow=f"{flow}.edit", asks=0)
    try:
        client().update_card(message_id, content_str)
    except Exception as e:
        store.log_send(message_id=message_id, chat_id=row["chat_id"] if row else None, error=str(e), **log)
        raise
    store.log_send(message_id=message_id, chat_id=row["chat_id"] if row else None, **log)
    item = client().get_message(message_id)
    if not item:
        item = {"message_id": message_id, "chat_id": row["chat_id"] if row else None, "body": {"content": content_str}}
    elif store._card_fallback((item.get("body") or {}).get("content")):   # 飞书只回降级版：存刚发上去的这张
        item = {**item, "body": {**(item.get("body") or {}), "content": content_str}}
    if item.get("chat_id"):
        store.record_own_edit(item)
    return {"message_id": message_id, "chat_id": item.get("chat_id")}


class RecallHeld(RepeatSend):
    """别的轮刚把它那条撤了，再撤这条对方就一条都看不到了，没撤"""


def find_recall_clash(message_id, now=None):
    """另一轮刚在同一个会话撤过消息、撤完这条就没有说同一件事的消息留着了：返回另一轮撤的那条；没有返回 None。
    两轮都问了同一个人，又各自把自己那条当重复撤了，她一条都没看到，在办却记着「已问过」。
    只管代回的轮次（主人、开发会话手动撤的不拦）。"""
    from .userauth import _text
    run = store.current_run()
    c = store.db()
    me = c.execute("""SELECT chat_id, msg_type, content, sent_at FROM sends WHERE message_id=? AND error IS NULL
                      ORDER BY id LIMIT 1""", (message_id,)).fetchone()
    since = int(now or store.now()) - REPEAT_WINDOW
    if not run or not me or not me["chat_id"] or (me["sent_at"] or 0) < since:
        return None
    other = c.execute("""SELECT message_id, sent_at FROM sends WHERE chat_id=? AND msg_type='recall' AND error IS NULL
                         AND message_id != ? AND sent_at >= ? AND run_id IS NOT ? ORDER BY id DESC LIMIT 1""",
                      (me["chat_id"], message_id, since, run)).fetchone()
    if not other:
        return None
    import difflib
    norm = _norm(_text(me["msg_type"], me["content"]))
    for r in c.execute("""SELECT s.msg_type, s.content FROM sends s LEFT JOIN messages m ON m.message_id = s.message_id
                          WHERE s.chat_id=? AND s.message_id IS NOT NULL AND s.message_id != ? AND s.sent_at >= ?
                          AND s.error IS NULL AND s.msg_type IN ('text', 'interactive', 'post')
                          AND COALESCE(m.deleted, 0) = 0""", (me["chat_id"], message_id, since)):
        if difflib.SequenceMatcher(None, norm, _norm(_text(r["msg_type"], r["content"]))).ratio() >= OTHER_RUN_RATIO:
            return None
    return other


AUTH_CARD_MARK = '"element_id": "odo_auth"'   # userauth._send_auth_card_now 的「授权」按钮


def is_auth_card(message_id):
    """这条是不是授权卡（发送记录里带「授权」按钮）"""
    row = store.db().execute("""SELECT 1 FROM sends WHERE message_id=? AND msg_type='interactive' AND error IS NULL
                                AND instr(content, ?)>0 LIMIT 1""", (message_id, AUTH_CARD_MARK)).fetchone()
    return bool(row)


def replace_old_file(message_id, name, flow, keep=False, now=None):
    """同一个会话里发了同名文件的新版：记下文件名，24 小时内的旧版撤回，只留新版（一晚上补了 4 版表格，
    群里四个同名文件，分不清哪份是对的）。返回 {"recalled_old": [...]}，撤不成的记在 recall_failed"""
    if not message_id or not name:
        return {}
    c = store.db()
    row = c.execute("SELECT chat_id, content FROM sends WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1", (message_id,)).fetchone()
    if not row or not row["chat_id"]:
        return {}
    try:
        content = {**json.loads(row["content"] or "{}"), "name": name}
    except ValueError:
        content = {"name": name}
    c.execute("UPDATE sends SET content=? WHERE message_id=?", (json.dumps(content, ensure_ascii=False), message_id))
    c.commit()
    if keep:
        return {}
    now = now or store.now()
    old = [r["message_id"] for r in c.execute(
        """SELECT DISTINCT message_id FROM sends WHERE chat_id=? AND msg_type='file' AND error IS NULL AND message_id<>?
           AND sent_at>? AND json_extract(content, '$.name')=?
           AND message_id NOT IN (SELECT message_id FROM sends WHERE msg_type='recall' AND error IS NULL)""",
        (row["chat_id"], message_id, now - 86400, name))]
    out, failed = [], []
    for om in old:
        try:
            recall(om, flow, reason=f"同名文件发了新版 {message_id}")
            out.append(om)
        except Exception as e:
            failed.append(f"{om}：{e}")
    return {**({"recalled_old": out} if out else {}), **({"recall_failed": failed} if failed else {})}


def recall(message_id, flow, reason=None, force=False):
    """撤回 Odo 自己发的一条消息；两轮互相撤的先拦（find_recall_clash，force 放行）。
    代回的轮次不能撤授权卡（--force 也不行）：查表、查邮件时命令自动给同事发了授权卡，
    Codex 觉得用不着又撤，她飞书里连着三条「Odo 撤回了一条消息」。主人、开发会话手动撤不拦。
    查和撤串在发送锁里，两轮同时撤也只有一轮能撤成。"""
    if store.current_run() and is_auth_card(message_id):
        raise RecallHeld(f"没撤：{message_id} 是授权卡，发出去就留着，撤了对方只看到一条「已撤回」。"
                         "这次用不着他授权就别再提，在办里记一笔卡片已发；用得着就跟他说一句为什么要授权、点一下那张卡。")
    import fcntl
    import os
    from .config import DATA_DIR
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "send.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # 加急过的不撤（主人 12-16：加急、撤回、又问一遍）：他已经被叫过一次，
        # 撤了只多一条「撤回了一条消息」；用不着他了就改原消息说一声
        if not force and store.current_run() and store.db().execute(
                "SELECT 1 FROM sends WHERE message_id=? AND msg_type='urgent' AND error IS NULL LIMIT 1",
                (message_id,)).fetchone():
            raise RecallHeld(f"没撤：{message_id} 已经给他加急过，他多半看到了，撤了只多一条「撤回了一条消息」，"
                             "回头要再找他还得从头说一遍。用不着他了就 edit-note 改原消息，一句话说清不用他弄了、为什么；"
                             "只是多找了一个人帮忙、最后还得他动手的，原消息留着、改成新的说法。确实整条都不该留（发错人、内容错），加 --force。")
        clash = None if force else find_recall_clash(message_id)
        if clash:
            raise RecallHeld(f"没撤：另一轮刚把它发的那条（{clash['message_id']}）撤了，再撤这条，对方就一条都看不到了。"
                             f"这条（{message_id}）留着，在办里记它。确实整件事都不该问，加 --force。")
        return _recall(message_id, flow, reason)


def _recall(message_id, flow, reason=None):
    """撤回 Odo 自己发的一条消息。本地库原文保留、只标撤回（查看页显示「已撤回」）；撤回动作记进 sends（flow 后缀 .recall）。"""
    row = store.db().execute("SELECT chat_id, receive_id, receive_id_type FROM sends WHERE message_id=? ORDER BY id LIMIT 1",
                             (message_id,)).fetchone()
    chat = row or store.db().execute("SELECT chat_id FROM messages WHERE message_id=?", (message_id,)).fetchone()  # 没记账的那条也知道在哪个会话
    log = dict(message_id=message_id, chat_id=chat["chat_id"] if chat else None,
               receive_id=row["receive_id"] if row else None, receive_id_type=row["receive_id_type"] if row else None,
               msg_type="recall", content=json.dumps({"reason": reason}, ensure_ascii=False) if reason else None,
               flow=f"{flow}.recall", asks=0)
    try:
        client().recall_message(message_id)
    except Exception as e:
        store.log_send(error=str(e), **log)
        raise
    store.log_send(**log)
    store.mark_recalled(message_id)
    store.db().commit()
    return {"message_id": message_id, "recalled": True}


def send_text(to, text, flow, identity=None, to_type="chat_id", uuid=None, reply_to=None, mood=None, asks=None):
    from . import atnames
    chat, text = to if to_type == "chat_id" else None, need_text(text)
    bot = atnames.agent(chat, reply_to, text)
    if bot:
        text = f'<at user_id="{bot}"></at> {atnames.drop_name(text, bot)}'
    text = drop_final_period(atnames.fill(chat, reply_to, text))
    return send_message(to, "text", {"text": text}, identity=identity, flow=flow, to_type=to_type, uuid=uuid,
                        reply_to=reply_to, mood=ration_mood(to, mood), asks=asks)
