"""消息正文里的飞书自带表情（主人 12-01：Odo 发的消息里夹的表情用飞书自己的，不用 😤 这种系统 emoji）。

写法：正文里写 `:SMILE:`、`:DONE:`（名字就是表情回应用的 emoji_type，见 TYPES）。
- 普通消息（富文本 post）：md 段落里写 `:SMILE:` 飞书不认、原样显示，要拆成 {"tag": "emotion"} 元素（send.build_post）。
- 卡片：markdown 里直接认 `:SMILE:`。
常见的系统 emoji（👍🎉😂……）发之前自动换成对应的飞书表情（UNICODE）；对不上的原样留着。
天气云朵（send.MOODS）是 Odo 的状态标记，不换。
"""
import json
import re

# 飞书表情回应文档里的全部 emoji_type（open.feishu.cn …/message-reaction/emojis-introduce，12-01 拉的，185 个）
TYPES = frozenset("""
OK THUMBSUP THANKS MUSCLE FINGERHEART APPLAUSE FISTBUMP JIAYI
DONE SMILE BLUSH LAUGH SMIRK LOL FACEPALM LOVE
WINK PROUD WITTY SMART SCOWL THINKING SOB CRY
ERROR NOSEPICK HAUGHTY SLAP SPITBLOOD TOASTED GLANCE DULL
INNOCENTSMILE JOYFUL WOW TRICK YEAH ENOUGH TEARS EMBARRASSED
KISS SMOOCH DROOL OBSESSED MONEY TEASE SHOWOFF COMFORT
CLAP PRAISE STRIVE XBLUSH SILENT WAVE WHAT FROWN
SHY DIZZY LOOKDOWN CHUCKLE WAIL CRAZY WHIMPER HUG
BLUBBER WRONGED HUSKY SHHH SMUG ANGRY HAMMER SHOCKED
TERROR PETRIFIED SKULL SWEAT SPEECHLESS SLEEP DROWSY YAWN
SICK PUKE BETRAYED HEADSET EatingFood MeMeMe Sigh Typing
Lemon Get LGTM OnIt OneSecond VRHeadset YouAreTheBest SALUTE
SHAKE HIGHFIVE UPPERLEFT ThumbsDown SLIGHT TONGUE EYESCLOSED RoarForYou
CALF BEAR BULL RAINBOWPUKE ROSE HEART PARTY LIPS
BEER CAKE GIFT CUCUMBER Drumstick Pepper CANDIEDHAWS BubbleTea
Coffee Yes No OKR CheckMark CrossMark MinusOne Hundred
AWESOMEN Pin Alarm Loudspeaker Trophy Fire BOMB Music
XmasTree Snowman XmasHat FIREWORKS 2022 REDPACKET FORTUNE LUCK
FIRECRACKER StickyRiceBalls HEARTBROKEN POOP StatusFlashOfInspiration 18X CLEAVER Soccer
Basketball GeneralDoNotDisturb Status_PrivateMessage GeneralInMeetingBusy StatusReading StatusInFlight GeneralBusinessTrip GeneralWorkFromHome
StatusEnjoyLife GeneralTravellingCar StatusBus GeneralSun GeneralMoonRest MoonRabbit Mooncake JubilantRabbit
TV Movie Pumpkin BeamingFace Delighted ColdSweat FullMoonFace Partying
GoGoGo ThanksFace SaluteFace Shrug ClownFace HappyDragon
""".split()) | frozenset(
    # 文档里没列、但同事真点过（msg_reactions 里有），飞书认
    "OKHand DarkThumbsup MediumDarkThumbsup LightFistBump BLACKFACE ThanksHoldingBoard".split())

# 主人 12-13 停用的：手势类，看着老气。Odo 写了、贴了都换成右边这个；
# 正常由 emojipick 在组里先换掉，这里是最后一道（改消息、卡片分段这些不走 emojipick 的也拦得住）。同事发的照认。
BANNED = {"THANKS": "ThanksFace", "SALUTE": "ThanksFace", "FINGERHEART": "LOVE", "APPLAUSE": "PRAISE", "MUSCLE": "GoGoGo",
          "FISTBUMP": "GoGoGo", "OKHand": "Get", "SHAKE": "LOVE", "HIGHFIVE": "YEAH"}
for _tone in ("Light", "MediumLight", "Medium", "MediumDark", "Dark"):   # 各种肤色的也一样
    for _n, _base in (("Thanks", "THANKS"), ("Salute", "SALUTE"), ("FingerHeart", "FINGERHEART"), ("Applaud", "APPLAUSE"),
                      ("FightOn", "MUSCLE"), ("FistBump", "FISTBUMP"), ("OKHand", "OKHand"), ("Shake", "SHAKE"), ("HighFive", "HIGHFIVE")):
        BANNED[_tone + _n] = BANNED[_base]
BANNED["MediumdarkOKHand"] = BANNED["MediumlightOKHand"] = BANNED["OKHand"]   # 飞书这两个名字大小写不一样
for _n in ("THUMBSUP", "LightThumbsup", "MediumLightThumbsup", "MediumThumbsup"):   # 黄色、浅色的赞
    BANNED[_n] = "DarkThumbsup"

# 系统 emoji → 飞书表情。只收意思对得上的，对不上的不硬换
UNICODE = {
    "🙂": "SMILE", "☺": "SMILE", "😊": "SMILE",
    "😀": "LAUGH", "😃": "LAUGH", "😄": "LAUGH", "😆": "LAUGH", "😁": "BLUSH",
    "😂": "LOL", "🤣": "LOL",
    "😉": "WINK", "😏": "SMIRK", "😤": "PROUD", "😎": "AWESOMEN", "😇": "INNOCENTSMILE",
    "🤦": "FACEPALM", "😍": "LOVE", "🥰": "LOVE", "😘": "KISS", "🤤": "DROOL", "🤑": "MONEY",
    "🤔": "THINKING", "😭": "SOB", "😢": "CRY", "🥺": "WRONGED",
    "😮": "WOW", "😲": "WOW", "😱": "TERROR", "😨": "TERROR",
    "😅": "SWEAT", "😓": "SWEAT", "😰": "ColdSweat",
    "😴": "SLEEP", "😪": "DROWSY", "🥱": "YAWN", "🤒": "SICK", "🤮": "PUKE", "🤫": "SHHH",
    "😠": "ANGRY", "😡": "ANGRY", "💀": "SKULL", "😶": "SILENT", "😑": "DULL",
    "🤗": "HUG", "😛": "TONGUE", "😜": "TONGUE", "🤪": "CRAZY", "😵": "DIZZY",
    "🤷": "Shrug", "🤡": "ClownFace", "🥳": "Partying",
    "👍": "DarkThumbsup", "👎": "ThumbsDown", "👌": "OK", "🙏": "ThanksFace", "💪": "GoGoGo",
    "👏": "PRAISE", "🤝": "LOVE", "👋": "WAVE", "🫰": "LOVE", "✌": "YEAH",
    "👊": "GoGoGo", "🤜": "GoGoGo", "🫡": "SaluteFace",
    "✅": "CheckMark", "✔": "CheckMark", "❌": "CrossMark", "✖": "CrossMark",
    "❤": "HEART", "♥": "HEART", "💔": "HEARTBROKEN", "🌹": "ROSE",
    "🎉": "PARTY", "🎊": "PARTY", "🎂": "CAKE", "🍰": "CAKE", "🎁": "GIFT",
    "🍺": "BEER", "🍻": "BEER", "☕": "Coffee", "🧋": "BubbleTea", "🍋": "Lemon",
    "🔥": "Fire", "💯": "Hundred", "🏆": "Trophy", "📌": "Pin", "⏰": "Alarm",
    "📢": "Loudspeaker", "📣": "Loudspeaker", "💣": "BOMB", "🎵": "Music", "🎶": "Music",
    "💩": "POOP", "🧧": "REDPACKET", "🎆": "FIREWORKS", "🎄": "XmasTree", "⛄": "Snowman", "☃": "Snowman",
}

# 变体选择符、肤色、零宽连接的性别符号（🤦‍♀️）跟着一起吃掉
_TAIL = "(?:️|[\U0001F3FB-\U0001F3FF]|‍[♀♂]️?)*"
_UNI_RX = re.compile("(" + "|".join(re.escape(k) for k in sorted(UNICODE, key=len, reverse=True)) + ")" + _TAIL)
_CODE_RX = re.compile(r":([A-Za-z0-9_]+):")


_NAMES = None


def names():
    """emoji_type -> 中文名（飞书表情面板上的名字，来自 static/feishu-emoji.js）。"""
    global _NAMES
    if _NAMES is None:
        import os
        try:
            with open(os.path.join(os.path.dirname(__file__), "static", "feishu-emoji.js"), encoding="utf-8") as f:
                js = f.read()
            _NAMES = dict(re.findall(r'"([^"]+)": \["[^"]+", "([^"]+)"\]', js))
        except OSError:
            _NAMES = {}
    return _NAMES


_LARK_RX = re.compile(r"Lark_Emoji_([A-Za-z]+?)_\d+")


def bracketed(text):
    """消息里的表情统一写成「[中文名]」：富文本里的 `:FACEPALM:`、飞书内部名 `:Lark_Emoji_Facepalm_0:` 都换掉，
    好让情绪规则只认一种写法（同事普通文字消息里本来就是「[捂脸]」）。"""
    if not text or ":" not in text:
        return text or ""
    n = names()
    upper = {k.upper(): k for k in n}

    def sub(m):
        name = m.group(1)
        lark = _LARK_RX.fullmatch(name)
        key = upper.get(lark.group(1).upper()) if lark else (name if name in n else None)
        return f"[{n[key]}]" if key else m.group(0)
    return re.sub(r":([A-Za-z0-9_]+):", sub, text)


def allowed(etype):
    """停用的表情换成顶替它的，其余原样。"""
    return BANNED.get(etype, etype)


def swap_banned(text):
    """正文里停用的 `:NAME:` 换成顶替它的。"""
    return _CODE_RX.sub(lambda m: f":{allowed(m.group(1))}:", text or "")


def to_codes(text):
    """系统 emoji 换成 `:NAME:`（对不上的留着），停用的换掉。发出去的正文都过这里。"""
    return swap_banned(_UNI_RX.sub(lambda m: f":{UNICODE[m.group(1)]}:", text or ""))


def has(text):
    """正文里有没有能认的飞书表情 `:NAME:`。"""
    return any(m.group(1) in TYPES for m in _CODE_RX.finditer(text or ""))


def usable(etype):
    """Odo 能不能在正文里写 `:etype:`（同事用的 Lark_Emoji_* 这类内部名不在里面）。"""
    return etype in TYPES


_ELEM_RX = re.compile(r'"emoji_type"\s*:\s*"([^"]+)"')


def codes_in(content):
    """一条发送内容（post / 卡片 JSON 字符串）里用到的表情：emotion 元素和卡片 markdown 里的 `:NAME:`。"""
    s = content if isinstance(content, str) else json.dumps(content or {}, ensure_ascii=False)
    found = _ELEM_RX.findall(s)
    found += [m.group(1) for m in _CODE_RX.finditer(s) if m.group(1) in TYPES]
    return found


def split(text):
    """按 `:NAME:` 拆开：[("text", "…"), ("emotion", "SMILE"), …]；不认识的名字当文字。"""
    out, pos = [], 0
    for m in _CODE_RX.finditer(text or ""):
        if m.group(1) not in TYPES:
            continue
        if m.start() > pos:
            out.append(("text", text[pos:m.start()]))
        out.append(("emotion", m.group(1)))
        pos = m.end()
    if pos < len(text or ""):
        out.append(("text", text[pos:]))
    return out


# 带表情的那一行不能用 md 元素（飞书：md 独占段落，不能和别的元素同行），自己认几样常用写法
_INLINE_RX = re.compile(
    r'<at user_id="(?P<at>[^"]+)">[^<]*</at>'
    r"|\[(?P<lt>[^\]]+)\]\((?P<lu>https?://[^)\s]+)\)"
    r"|\*\*(?P<b>.+?)\*\*"
    r"|~~(?P<s>.+?)~~"
    r"|(?P<url>https?://[^\s，。；！？、）)」』\"'<>]+)")


def post_line(line):
    """一行 md（带 `:NAME:`）→ 富文本一行的元素：文字 / 粗体 / 删除线 / 链接 / @ / 表情。
    行首「- 」换成「• 」（不走 md 就没有列表样式）；其余 md 记号原样当文字。"""
    line = re.sub(r"^(\s*)[-*] ", r"\1• ", to_codes(line))
    row = []

    def put(text, style=None):
        for kind, v in split(text):
            if kind == "emotion":
                row.append({"tag": "emotion", "emoji_type": v})
            elif v:
                row.append({"tag": "text", "text": v, **({"style": style} if style else {})})

    pos = 0
    for m in _INLINE_RX.finditer(line):
        put(line[pos:m.start()])
        if m.group("at"):
            row.append({"tag": "at", "user_id": m.group("at")})
        elif m.group("lu"):
            row.append({"tag": "a", "text": m.group("lt"), "href": m.group("lu")})
        elif m.group("b") is not None:
            put(m.group("b"), ["bold"])
        elif m.group("s") is not None:
            put(m.group("s"), ["lineThrough"])
        else:
            row.append({"tag": "a", "text": m.group("url"), "href": m.group("url")})
        pos = m.end()
    put(line[pos:])
    return row or [{"tag": "text", "text": ""}]
