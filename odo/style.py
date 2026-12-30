"""发消息前的说话检查（规则见 codex/wording.md）。

只拦能机械认出来的：客服腔、开头预告、公文词 / AI 高频词、「进行 + 动词」、套话收尾，
以及破折号、加粗、表情、篇幅超量。语气好不好还得靠样本和带教，这里只兜底。

    problems = check(text)   # [] 表示没问题
"""
import re

from . import emotion

WORDING = "替对方拟了话术（没人要就不附，只说谁、什么情况；对方开口要的才加 --style-ok）"
RULES = [
    ("客服腔", r"好问题|希望(这|以上)?对你有(所)?帮助|如有(任何)?(疑问|需要|问题)|随时(联系|找)我|很高兴(为你|能)|感谢你的(耐心|理解)"),
    ("开头预告", r"^(下面|以下|接下来)(我)?(来|为你|给你)?(说明|介绍|汇报|总结|看看)|^(以下是|如下[:：])"),
    ("公文词 / AI 高频词", r"核验|核实|现为|沿用|予以|请知悉|烦请|敬请|目前状态为|赋能|至关重要|无缝|闭环|深入(探讨|了解|分析)"),
    ("「进行 + 动词」", r"进行(了)?(提交|处理|核对|确认|查询|沟通|调整|操作|跟进|更新|配货|发货|审批)"),
    ("套话收尾", r"(有(任何)?问题|有需要)(请|可以)?随时|期待(你的|您的)?(回复|反馈)|以上(就是|是)|祝(你)?(工作)?顺利"),
    ("限定词叠在一起", r"也许可能|可能也许|大概应该|应该大概|或许可能"),
    ("用了「您」", r"您"),
    ("感叹号连用", r"[！!]{2,}"),
    ("目的从句（「方便你……」删掉，对方知道为什么）", r"方便(你|您)?(直接)?(跟|和|去|查|看|对|聊|了解|参考)|以便|这样你就(能|可以)"),
    ("在解释自己怎么想的（对方问才说，一句）", r"我(当时|之所以)?想到.{0,15}是因为|我把.{0,20}想到了"),
    # 真人同事会下班、也不会盯着别人几点几分看了消息
    ("说自己不下班（下班后也看不到，说「明早看到就回你」）",
     r"不用(打卡|下班|睡觉|休息)|(24|二十四)\s*小时(都)?(在|在线|待命)|全天(候|在线|待命)|随时(都)?(可以)?(来)?找我|(晚上|半夜|周末)(也)?(都)?(可以|随时)(来)?找我"),
    ("系统日志腔（说成「改好了，看过一遍对得上」「表里自动化顺手把发货时间也改了」）",
     r"读回(一致|不一致|核对|确认)?|回读|^\s*(核对|联动|校验|结果|状态)[:：]|联动(变化|提示)"),
    # 11-26 下午：tone.md 示范句写成「…就好～ 我帮你记下」，Codex 照抄，每条都在「～」「，」后面空一格，看着像机器拼的
    ("中文标点后面多了空格（「～ 我」写成「～我」，或者干脆分成两句）", r"[～，。！？、；：] +(?=[\u4e00-\u9fff「（])"),
    # 提醒同事去跟客户说，不替他拟那句话；他开口要才写
    (WORDING, r"(可以|能)(这样|这么)(说|问|发|回)[:：]|可以(分别|直接)?发(这|下面)(一)?句|直接复制(给|发)"),
    ("报别人几点看了消息（只说「还没回」）",
     r"\d{1,2}[:：]\d{2}\s*(就)?(已读|看过|看了|读了)|已读(未回|不回|没回)|(看|读)(过|了)(消息)?(了)?[，,]?\s*(但|可)?(还)?没回"),
    # 11-30 复盘：只拦明显的 Odo 内部机制词（不拦 CRM / 开发需求，避免运营主动问时误伤）
    ("内部机制词外泄（别对同事提在办编号/随手记/提交复核，换成业务说法）",
     r"在办\s*#\d+|(记进|写进|建(一条)?)在办|随手记|提交(群聊)?复核"),
    # 同事在飞书里打字不用直角引号「」，直接说或者真要引原话用“”
    ("用了直角引号「」（AI 味重，聊天里直接说，真要引原话换中文引号“”）", r"[「」]"),
]
_RULES = [(name, re.compile(p, re.M)) for name, p in RULES]
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
MAX_CHARS = 300
_NUMBERED = re.compile(r"^(\d{1,2}[.、)）]|[①-⑩])\s*")
MAX_PARA = 60  # 一段宽屏上一行放得下（飞书普通消息撑满窗口，一行八十多字；太长看着累，又不能都发卡片，就压段）
MAX_SENT = 60  # 一句（到句号、问号、～、换行）；12-01 主人嫌长句费劲
MAX_PARA_SENT = 3  # 一段几句。一段四句、每句一件事，字数不超也累
MAX_PAREN = 15  # 括号里的字
MAX_CHOICE = 40  # 「A 还是 B？」整句超过这么长就该分行编号
MAX_BOLD = 2  # 12-02 主人：加粗只给要对方动手的那一两个值，办完的不加（此前 4 处）
# 12-02 主人：排名、统计并列 5 项以上可以一项一行，不加符号；每行一个名目跟一个数，短
_STAT_LINE = re.compile(r"^[^·•\-*\s:：][^:：]{0,14}?\s*\d[\d.,，%万千]*\s*\S{0,3}$")
MIN_STAT_LINES = 5
# 三段以上改成分块——
# 一行加粗小标题（要你处理 / 已理好），下面一件一行（要对方做的「1. 2.」，其余「- 」），每行精简
_HEAD = re.compile(r"^\*\*[^*\n]{1,8}\*\*[:：]?$")
_ITEM = re.compile(r"^(\d{1,2}[.、)）]|[-•·])\s*\S")
MAX_PROSE_PARAS = 2
MAX_ITEM = 40  # 分块里一行的字（单号、#编号不算，英文词、数字一个算一个）
_ITEM_SOFT = re.compile(r"麻烦|就行|就可以|啦|哦|呀|一下")
MAX_QUESTIONS = 4 # 只拦 5 个以上连环审讯式发问；同一件事缺 2–4 个关联信息允许一次问清


def _plain(text):
    """对方看到的字：标签、加粗记号去掉；链接只算看得见的那几个字（给同事发授权链接，
    几百个字符的网址被当成「正文太长」拦下）"""
    t = re.sub(r"<[^>]+>", "", text or "")
    t = re.sub(r"\[([^\]]*)\]\(\s*https?://[^)\s]+\s*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "链接", t)
    # 正文里的飞书表情 :THUMBSUP: 对方看到是一个表情：算一个字、算一个表情（主人 12-01）
    t = emotion._CODE_RX.sub(lambda m: "☺" if m.group(1) in emotion.TYPES else m.group(0), t)
    return re.sub(r"[*_`]", "", t)


# Odo 自己说的话，「能发吗？」「能发嘛？」一律写成「能发不～」，
# 带「了」的写「有消息了没～」（他接着定的）；不是提问的「吗」写「嘛」。发送命令入口统一换（__main__._spoken）。
# 引号、书名号、代码、链接、「>」引用行里的是别人的原话或名字，照原样；替本人发的消息、邮件和要写进表的内容不走这里。
_MA = re.compile(r"“[^”\n]*”|「[^」\n]*」|『[^』\n]*』|《[^》\n]*》|\"[^\"\n]*\"|`[^`\n]*`|https?://[^\s)）]+|^[ \t]*>.*$"
                 r"|(?P<ma>吗(?![啡啉])|嘛)(?P<end>[？?～~]*)", re.M)
_CLAUSE_HEAD = re.compile(r".*[。！？?!～~；;，,：:\n]", re.S)
# 这半句里已经有否定（「还没到嘛？」「能不能寄嘛？」），再接「不」就不通了；「干嘛？」「真的嘛？」也不是在问行不行。这些留着「嘛？」
_NO_BU = re.compile(r"[没不否]|(?<![分特类级区识性个])别|未(?!来)|(?:干|真的)$")
_BU_OK = re.compile(r"(?<!不)(?:可以|行|好|对)$")   # 「先不加固可以嘛？」：问的是后面这个词，接得上
MAX_TILDES = 2


def ma(text):
    """提问的「吗？」「嘛？」换成「不～」，前面是「了」的换成「没～」，其余的「吗」换成「嘛」；引用的原话、名字、链接不动。
    一条里「～」最多两个（主人 11-26），满了的后几问写「不？」「没？」"""
    if not isinstance(text, str):
        return text
    left = MAX_TILDES - len(re.findall(r"[～~]", text))

    def one(m):
        nonlocal left
        if not m["ma"]:
            return m.group(0)
        end, clause = m["end"], _CLAUSE_HEAD.sub("", text[:m.start()])
        asks = "？" in end or "?" in end or (m["ma"] == "吗" and end)   # 「开完会了嘛～」是语气词，不是在问
        if not asks or not clause.strip() or (_NO_BU.search(clause) and not _BU_OK.search(clause)):
            return "嘛" + end
        left += len(re.findall(r"[～~]", end))
        word = "没" if clause.rstrip().endswith("了") else "不"
        if left <= 0:
            return word + "？"
        left -= 1
        return word + "～"
    return _MA.sub(one, text)


_BU_ASK = re.compile(r"((?<=[^，,。！!？?～~；;：:\n要才偏可并也不])不|(?<=了) ?没)[～~]+")


def qmark(text):
    """「能发不～」「到了没～」也是在问：换成「能发不？」「到了没？」，后面照问号认"""
    return _BU_ASK.sub(r"\1？", text or "")


def ma_card(x, key=None):
    """整张卡片 / 富文本里给人看的字（content、text、title）照 ma 换；按钮的 value 等回传数据不动"""
    if isinstance(x, dict):
        return {k: v if k == "value" else ma_card(v, k) for k, v in x.items()}
    if isinstance(x, list):
        return [ma_card(v, key) for v in x]
    return ma(x) if key in ("content", "text", "title") else x


def structured(text):
    """写成了分块：有加粗小标题行，且一件一行的条目至少两条"""
    lines = [x.strip() for x in (text or "").split("\n")]
    return any(_HEAD.match(x) for x in lines) and sum(1 for x in lines if _ITEM.match(x)) >= 2


_CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def _n(s):
    """一段话算多少「字」。中文照字数；整段没有中文的（说英文的同事，主人 12-04）按词算，一个词顶一个半字（英文一句话翻成中文大约这个比例），
    不然一句 20 个词的英文就被当成 100 多字拦下"""
    if _CJK_RE.search(s):
        return len(re.sub(r"\s", "", s))
    return round(1.5 * len(re.findall(r"[^\s]+", s)))


# 给运营看的外语稿（「我打算这样回，你看行吗？」后面空一行，Hi Nolan, ……）不是跟她说的话，
# 不算段数、段长、字数（草稿三段不该被判成「写了 3 段要分块」）。
# 只认：前面有中文、空一行、后面整段没有中文，并且满足一样：
#   稿子以英文称呼开头；或者前面说了这是稿子（「越南语写好啦」「麻烦你复制到 IG 私信里发」），后面是成句的外语。
# 后一样是主人 12-22 加的：给外国客户的稿子不以 Hi 开头，三款产品一列就被判成太长、列成清单。
# 成句看小写开头的词够不够多，一串型号、单号、链接不算稿子，照旧按清单查
_DRAFT = re.compile(r"\n\s*\n(?=[ \t]*(?:Hi|Hey|Hello|Dear)\b[^\n]{0,40}[,，!]?[ \t]*\n)")
_DRAFT_INTRO = re.compile(r"复制|草稿|稿子|回信|[英德法俄泰]文|(?:越南|印尼|马来|西班牙|葡萄牙|意大利|阿拉伯|土耳其|波兰|荷兰|[英德法俄泰])语")
MIN_DRAFT_WORDS = 8


def _foreign_words(s):
    """不是大写开头的纯字母词有几个（先去掉链接）：外语句子里多；型号、单号、「x2」这种件数不算"""
    return sum(1 for w in re.findall(r"(?<![\w.@/-])[^\W\d_]{2,}(?![\w@/-])", re.sub(r"https?://\S+", " ", s)) if not w[0].isupper())


def outside_draft(plain):
    """去掉末尾附上的外语稿，剩下对方要读的那几句"""
    plain = plain or ""
    m = _DRAFT.search(plain)
    if m and _CJK_RE.search(plain[:m.start()]) and not _CJK_RE.search(plain[m.end():]):
        return plain[:m.start()]
    for m in re.finditer(r"\n\s*\n", plain):
        intro, tail = plain[:m.start()], plain[m.end():]
        if not _CJK_RE.search(tail):
            if _DRAFT_INTRO.search(intro) and _foreign_words(tail) >= MIN_DRAFT_WORDS:
                return intro
            break
    return plain


def _check_blocks(text, plain):
    out = []
    for i, line in enumerate(x.strip() for x in plain.split("\n")):
        if not _ITEM.match(line):
            continue
        body = _ITEM.sub("", line, count=1)
        # 单号、#编号不算；英文词、数字一个算一个字（「Stream Deck」不该比「推流台」长三倍）
        n = len(re.sub(r"\s", "", re.sub(r"[A-Za-z0-9.%]+", "w", re.sub(r"#\d+[、，,]?|[A-Z]{2,}\d{4,}", "", body))))
        if n > MAX_ITEM:
            out.append(f"分块第 {i + 1} 行 {n} 字（一行只写一件，写成「对象：结果 / 要做的事」，超过 {MAX_ITEM} 字就压短）")
            break
    soft = sorted({m.group(0) for line in plain.split("\n") if _ITEM.match(line.strip())
                   for m in _ITEM_SOFT.finditer(line)})
    if soft:
        out.append(f"分块条目里有软化词：{'、'.join(soft)}（分块要精简，直接写「回客户」「点已完成」）")
    return out


_RANGE = re.compile(r"\d{1,2}[:：]\d{2}\s*[-–~～至到]\s*\d{1,2}[:：]\d{2}")
MAX_DECIDE_RANGES = 2  # 主人 12-08：要对方定建不建，两场各几点到几点得都写出来，不然他得自己去后台查


def check(text, intent=None):
    text = text or ""
    plain = outside_draft(_plain(text))
    # 让对方做决定时，最多两个时间段是他做判断要看的，不算报时间，段长按一个时间算
    decide = intent == "ask_decision" and len(_RANGE.findall(plain)) <= MAX_DECIDE_RANGES
    out = []
    blocks = structured(text)
    for name, rx in _RULES:
        hits = sorted({m.group(0) for m in rx.finditer(plain)})
        if hits:
            out.append(f"{name}：{'、'.join(hits)}")
    # 一行一个「名目：值」、最后一行「下一步：」是汇报模板，人在飞书里说整句话
    labels = re.findall(r"(?m)^\s*[-•*]?\s*([\u4e00-\u9fffA-Za-z]{1,6})[:：]\s*\S", plain)
    labels = [x for x in labels if not re.fullmatch(r"https?|[A-Za-z]{1,3}", x)]
    if not blocks and (re.search(r"(?m)^\s*下一步[:：]", plain) or len(labels) >= 2):
        shown = "、".join(f"{x}：" for x in labels[:4]) or "下一步："
        out.append(f"汇报模板（{shown}一行一个；单号、状态放进句子里说，最后一句直接说接下来谁做什么）")
    # 一条里报好几个几点几分像系统日志；「9:00–18:30」这种区间算一个
    # 12-01：让对方选排期时，编号选项里的几点几分就是选项本身，不算报时间
    no_opts = "\n".join(x for x in plain.split("\n") if not _NUMBERED.match(x.strip()))
    times = re.findall(r"(?<![\d:：])\d{1,2}[:：]\d{2}(?![\d:：])", _RANGE.sub("" if decide else "9:00", no_opts))
    if len(times) >= 2:
        out.append(f"几点几分报了 {len(times)} 个（{'、'.join(times[:4])}）：说大概（「下午四点多」「刚才」），要对方掐点的只留那一个")
    # 主人 11-25：冒号后面一行一行列像断开的诗（「格式看着怪怪的」），加了「·」又「很 AI」。
    # 同事打字不列清单：几样东西各用整句、一样一段；只有让对方回序号的选项写「1. 2.」，
    # 和 5 项以上的排名、统计（「补发 125」一项一行，12-02）
    bullets = re.findall(r"(?m)^\s*[·•\-*]\s*\S", plain)
    listy = False
    for block in re.split(r"\n\s*\n", plain):
        lines = [x.strip() for x in block.split("\n") if x.strip()]
        stats = [x for x in lines[1:] if _STAT_LINE.match(x)]
        if len(stats) >= MIN_STAT_LINES and len(stats) == len(lines) - 1:
            continue  # 排名、统计：一项一行比挤成一句好读
        bare = [x for x in lines[1:] if not _NUMBERED.match(x)]
        after_colon = any(re.search(r"[:：]$", a) and len(lines) >= i + 3 and all(not _NUMBERED.match(b) for b in lines[i + 1:i + 3])
                          for i, a in enumerate(lines))
        listy = listy or after_colon or len(bare) >= 3
    if blocks:
        out += _check_blocks(text, plain)
    elif bullets or listy:
        out.append("列成了清单（不用「·」「-」，也别冒号后一行一行列；几样东西各用一句整话说、一样一段，段间空一行；"
                   "只有让对方回序号的选项写「1. 2.」，5 项以上的排名、统计才一项一行「补发 125」）")
    # 不叫名字后直接「看下……」开头像下命令；「～」每句都带像套模板
    m = re.match(r"\s*(看下|看一下|请)(?![求假])", plain)
    if m:
        out.append(f"开头是光秃秃的「{m.group(1)}」（像下命令；先说事，比如「刚才那张表又补了……」，最后再说要他做什么）")
    tildes = plain.count("～") + plain.count("~")
    if tildes > MAX_TILDES:
        out.append(f"「～」用了 {tildes} 个（一条最多两个，挑最想放软的那句加）")
    dash = plain.count("——") + plain.count(" — ")
    if dash >= 2:
        out.append(f"破折号用了 {dash} 个（吊胃口，改成直接说）")
    bold = len(re.findall(r"\*\*[^*]+\*\*", text)) - sum(1 for x in text.split("\n") if _HEAD.match(x.strip()))
    if bold > MAX_BOLD:
        out.append(f"加粗 {bold} 处（只给要对方动手的那一两个单号或动作，办完的、顺带提的不加，最多 {MAX_BOLD} 处）")
    emoji = len(_EMOJI.findall(plain))
    if emoji > 1:
        out.append(f"表情 {emoji} 个（一条最多 1 个）")
    asked = qmark(plain)
    qs = len(re.findall(r"[?？]+", asked))
    if qs > MAX_QUESTIONS:
        out.append(f"问句太多（{qs} 个问号）：拆开问，别把好几件事混成连环追问")
    # 段不长、全文不超，可一句话用逗号串了四五件事、
    # 括号里再塞一串时间，读起来要来回找。一句只说一件事；括号只放一两个词；让对方选的选项分行编号
    sent_src = "\n".join(x for x in plain.split("\n") if not (blocks and _ITEM.match(x.strip())))  # 分块条目另查
    for s in (x for x in re.split("[。！？?!；;\n～~\U0001F300-\U0001FAFF]+|(?<=[A-Za-z0-9)])\\.(?=\\s)", sent_src) if x.strip()):
        n_s = _n(s)
        if n_s > MAX_SENT and not re.search(r"https?://|链接|[A-Z]{2,}\d{6,}", s):
            out.append(f"一句话 {n_s} 字（「{s.strip()[:12]}……」用逗号串了好几件事：一句只说一件，拆成两三句，"
                       f"超过 {MAX_SENT} 字就拆）")
            break
    for inner in re.findall(r"[（(]([^）)]*)[）)]", plain):
        n_p = _n(inner)
        if n_p > MAX_PAREN:
            out.append(f"括号里塞了 {n_p} 字（「{inner.strip()[:10]}……」：括号只放一两个词，长的单独说一句，是选项就分行编号）")
            break
    # 从上一句断开起算（「我还没建。你看这场照样建，还是不建呀？」以前整段被量成一句）
    for s in re.split(r"(?<=[?？。！!；;])|\n", asked):
        if ("还是" in s and re.search(r"[?？]", s) and len(re.sub(r"\s", "", s)) > MAX_CHOICE
                and not re.search(r"[A-Z]{2,}\d{6,}", s)):  # 「BX-… 是 0068 还是 0069」这种对单号的短问不算
            out.append("让对方二选一写成了一长句（先一句问「……你定一下？」，选项各占一行写「1. 2.」，让他回序号）")
            break
    for i, para in enumerate(p for p in re.split(r"\n+", plain) if p.strip()):
        m = _n(_RANGE.sub("0:00", para) if decide else para)
        if m > MAX_PARA and not re.search(r"https?://|[A-Z]{2,}\d{6,}", para):  # 带链接、整段单号清单的不算
            out.append(f"第 {i + 1} 段 {m} 字（一段两三句就够，超过 {MAX_PARA} 字就拆开或删掉对方用不上的）")
        elif not (blocks and (_ITEM.match(para.strip()) or _HEAD.match(para.strip()))):
            k = len([x for x in re.split("[。！？?!；;]+|(?<=[A-Za-z0-9)])\\.(?=\\s)", qmark(para)) if x.strip()])
            if k > MAX_PARA_SENT:
                out.append(f"第 {i + 1} 段 {k} 句（一段最多 {MAX_PARA_SENT} 句：对方能自己推出来的、"
                           "你怎么核实的都删掉，只留他要知道的那一两件）")
    paras = [b for b in re.split(r"\n\s*\n", plain) if b.strip()]
    if not blocks and len(paras) > MAX_PROSE_PARAS:
        out.append(f"写了 {len(paras)} 段（超过两段改成分块：一行加粗小标题如 **要你处理** / **已理好**，"
                   "下面一件一行，要对方做的写「1. 2.」放最前，其余写「- 」，每行精简）")
    n = _n(plain)
    if n > MAX_CHARS:
        out.append(f"正文 {n} 字（超过 {MAX_CHARS}，拆成两条或删掉对方用不上的）")
    return out


def _walk(x):
    """卡片里所有节点（含嵌套）"""
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)


def check_card(card):
    """自己拼的整张卡片（send-raw / edit-note --card-file）只查两样，不套正文那套篇幅、清单规则：
    附了话术；没按钮还带标题栏（主人 11-30：没按钮却带橙色标题栏的卡片「格式怪怪的」）"""
    nodes = list(_walk(card))
    text = "\n".join(v for n in nodes for k in ("content", "text") for v in [n.get(k)] if isinstance(v, str))
    rx = dict(_RULES)[WORDING]
    hits = sorted({m.group(0) for m in rx.finditer(_plain(text))})
    out = [f"{WORDING}：{'、'.join(hits)}"] if hits else []
    interactive = {"button", "input", "form", "select_static", "multi_select_static", "overflow", "date_picker", "checker"}
    if isinstance(card, dict) and card.get("header") and not any(n.get("tag") in interactive for n in nodes):
        out.append("没按钮的卡片带了标题栏（去掉 header，结论写成正文第一句）")
    return out


# ---- 选择卡----
# 翻了 11-23 到 12-23 Odo 自己写的 71 张选择卡：正文塞进度、标题看不出要定什么、按钮要回头对正文才懂的，四成没人点。
# 对方只看标题和按钮就该能选：标题问那一件事，正文只留非知道不可的一句，选了会怎样跟选项写在一行。
CHOICE_TITLE = 32
CHOICE_BODY = 60     # 正文整话的字数，要核对的清单（「- 」「1. 」、加粗小标题、表格）不算
CHOICE_LABEL = 16
CHOICE_NOTE = 30
CHOICE_MAX = 4
_CHOICE_LIST = re.compile(r"^\s*([-•·]|\d{1,2}[.、)）]|\||\*\*[^*]+\*\*\s*$)")
_CHOICE_LOG = re.compile(r"开发\s*#\d+|记到开发|接着跟|加急后|(等了|已经|问了|催了)[^。\n]{0,12}(分钟|小时)|(没回|还没回)[^。\n]{0,4}(分钟|小时)")
_CHOICE_VAGUE = re.compile(r"(确认|确定|取消|是|否|是的|不是|对|不对|好|好的|可以|不可以|行|不行|同意|不同意)")
# 系统仓库的工具按固定模板拼的卡，内容由那边管，不在这里查：把它们的 flow（或前缀）登记到这里，例如 ("crm.order_delete.",)
CHOICE_FIXED = ()


def check_choice(title, body, options, recommend=None):
    """选择卡发之前查一遍。options 是 choices.parse_options 的结果"""
    title, body = (title or "").strip(), body or ""
    text = _plain(body)
    out = []
    if not re.search(r"[？?]$", qmark(title)):
        out.append("标题不是问句：标题就写要他定的那一件事，以「？」「不～」或「了没～」结尾，只看标题就知道在问什么")
    if _n(title) > CHOICE_TITLE:
        out.append(f"标题 {_n(title)} 字（{CHOICE_TITLE} 字以内）：只留对象和要定的事")
    prose = "\n".join(_plain(x) for x in body.split("\n") if x.strip() and not _CHOICE_LIST.match(x))
    if _n(prose) > CHOICE_BODY:
        out.append(f"正文 {_n(prose)} 字（{CHOICE_BODY} 字以内）：只留不知道就没法选的那一句；选了会怎样写到选项里"
                   "（--option \"按钮 :: 选了会怎样\"），别的进展删掉或另发一条")
    if re.search(r"[？?]", qmark(text)):
        out.append("正文里又问了一句：一张卡只定一件事，问题放标题；第二件等他选完再问")
    log = _CHOICE_LOG.search(text)
    if log:
        out.append(f"正文写了办事过程（{log.group(0)}）：跟怎么选没关系，删掉")
    if recommend is None and "建议" in text:
        out.append("正文里写了建议：用 --recommend 标在那个选项上，理由写进它的后果里")
    if len(options) < 2:
        out.append("只有一个选项：没得选就不用发选择卡，直接办或发一句话")
    if len(options) > CHOICE_MAX:
        out.append(f"{len(options)} 个选项（最多 {CHOICE_MAX} 个）：先替他筛掉明显不合适的，或者直接问一句")
    for o in options:
        if _n(o["label"]) > CHOICE_LABEL:
            out.append(f"按钮「{o['label']}」太长（{CHOICE_LABEL} 字以内）：只写动作，细节放「::」后面")
        if _CHOICE_VAGUE.fullmatch(o["label"]):
            out.append(f"按钮「{o['label']}」单看不知道会做什么：写成动作，比如「剩下的也打九折」")
        if _n(o.get("note") or "") > CHOICE_NOTE:
            out.append(f"「{o['label']}」的后果 {_n(o['note'])} 字（{CHOICE_NOTE} 字以内）：只写他最在意的那个数或结果")
    noted = [o for o in options if o.get("note")]
    if noted and len(noted) < len(options):
        out.append("有的选项写了后果、有的没写：要写就每个都写，他才好比")
    words = "\n".join([title, text, *(f"{o['label']}\n{o.get('note') or ''}" for o in options)])
    for name, rx in _RULES:
        hits = sorted({m.group(0) for m in rx.finditer(words)})
        if hits:
            out.append(f"{name}：{'、'.join(hits)}")
    return out


def choice_message(problems):
    return ("没发：这张选择卡他要读半天才选得出来（写法见 codex/tone.md「选择卡」）——\n- " + "\n- ".join(problems)
            + "\n改了再发；确实要这么写，加 --style-ok。")


def message(problems):
    return ("没发：这条读起来不像同事在飞书里打的字（规则见 codex/wording.md）——\n- " + "\n- ".join(problems)
            + "\n改了再发；确实要这么写（比如引用报错原话），加 --style-ok。")


# ---- 和最近几条说法太像----
# 例：群里两次「收到～甲公司 11 月 24 日的新报价我这就更新进系统」「收到～乙公司的新报价我这就更新进系统」。
# 去掉 @、人名单号这类字母数字、标点后比句式，像到 SAMEY_RATIO 就打回让它换个说法。
SAMEY_RATIO = 0.7      # 真实例子：同一句式换了公司名 0.72；正常不同的回复 0.4 上下
SAMEY_MIN_CHARS = 8    # 「谢谢小禾」这种短句不查
SAMEY_LOOKBACK = 5     # 跟这个会话最近几条比


def skeleton(text):
    t = re.sub(r"<at[^>]*>.*?</at>|@\S+", "", text or "")
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"[A-Za-z0-9][A-Za-z0-9_.-]*", "", t)
    return re.sub(r"[\W_]+", "", t)


def samey(text, recent):
    """recent：这个会话最近发过的文字（新的在前）。像就返回问题说明，否则 None"""
    import difflib
    new = skeleton(text)
    if len(new) < SAMEY_MIN_CHARS:
        return None
    for old in recent[:SAMEY_LOOKBACK]:
        o = skeleton(old)
        if len(o) >= SAMEY_MIN_CHARS and difflib.SequenceMatcher(None, new, o).ratio() >= SAMEY_RATIO:
            short = re.sub(r"\s+", " ", _plain(old)).strip()
            return f"和最近发过的一条句式差不多：「{short[:40]}」——换个开头和说法，别像复读"
    return None


# ---- 同一个人一再听「哪天前要」----
# 给同一个人说同一票货，连着 6 条都带「1 月 11 日前送到」；另一票 6 条都带「12 月底前送到」。
# 期限第一回说清就够了：最近 DEADLINE_DAYS 天里跟这个会话说过同一个期限，就打回去掉（他问起、或确实是另一票，加 --style-ok）。
DEADLINE_DAYS = 2
_DL_WORDS = r"\s*(?:就|得|要|才|必须)?\s*(?:之?前|离开|走|送到|到货|收到|要到|截止|寄到)"
_DEADLINE_RX = [
    (re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]" + _DL_WORDS), lambda m: f"{int(m[1])} 月 {int(m[2])} 日"),
    (re.compile(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])" + _DL_WORDS), lambda m: f"{int(m[1])} 月 {int(m[2])} 日"),
    (re.compile(r"(\d{1,2})\s*月\s*(?:底|中|初|内|份)?(?!\s*\d)" + _DL_WORDS), lambda m: f"{int(m[1])} 月"),
    (re.compile(r"(\d{1,2})\s*月底"), lambda m: f"{int(m[1])} 月"),
]


def deadlines(text):
    """一条消息里说到的「哪天前要」，归成「1 月 11 日」「12 月」这样的键"""
    t = _plain(text or "")
    out = set()
    for rx, key in _DEADLINE_RX:
        out |= {key(m) for m in rx.finditer(t)}
    return out


def deadline_repeat(text, recent):
    """recent：Odo 最近 DEADLINE_DAYS 天发给这个会话的文字。又说了同一个期限返回问题说明，否则 None"""
    mine = deadlines(text)
    if not mine:
        return None
    for old in recent:
        hit = mine & deadlines(old)
        if hit:
            short = re.sub(r"\s+", " ", _plain(old)).strip()
            return (f"「{sorted(hit)[0]}」这个期限前面跟他说过了（「{short[:30]}」）：同一件事接着说，多急、哪天要不再重报，"
                    "只说新出的和要他做的；他问起、或确实是另一票，加 --style-ok")
    return None


# ---- 同一个人几小时里一再听「急」（主人 12-16 查重复后让加）----
# 给同一个人 6 小时 4 条都在说今天急着要（「有点急」「加急处理」「今天急着核」「今天急着确认」），
# 另一位一天 3 条「今天要齐」「这票急用」「这件急」。说一次他就知道了，后面只说新出的和要他做的。
# 只认对他说「这事急」的话；「我已加急问 X」「点了加急」是报自己做了什么，不算。带了前面没出现过的单号，算另一票，照发。
URGENCY_DAYS = 0.25   # 6 小时
_URGENT_RX = re.compile(r"(?<![不别没])(?:有点急|比较急|挺急|很急|特别急|这[票件单批]急|急件|急着|急用|急单|赶时间|麻烦你?加急|帮忙加急)")
_URGENT_SELF = re.compile(r"(?:已|我|在|点了?|给他点了?|飞书|应用内)加急|加急(?:问|催|找|请)|按急件|"
                          r"(?:要是|如果)?急(?:着|用)?[^，,。\n]{0,8}的话")   # 报自己怎么办的、「急着看的话可以先…」都不是在跟他说急
_ID_RX2 = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]{1,5}-?\d{2,}[A-Z0-9_-]*|\d{10,})(?![A-Za-z0-9])")   # 单号、运单号、货号（BX-1024、A00B1234）


def urgent_said(text):
    """这条有没有对读的人说「这事急」（报自己加急了的不算）"""
    t = _URGENT_SELF.sub("", _plain(text or ""))
    return bool(_URGENT_RX.search(t))


def urgency_repeat(text, recent):
    """recent：Odo 最近 URGENCY_DAYS 天发给这个会话的文字。又说急返回问题说明，否则 None"""
    if not urgent_said(text):
        return None
    said = [old for old in recent if urgent_said(old)]
    if not said:
        return None
    old_ids = {i for old in said for i in _ID_RX2.findall(_plain(old))}
    if set(_ID_RX2.findall(_plain(text))) - old_ids:
        return None   # 带了新单号、新 SKU：另一票
    if deadlines(text) - {k for old in said for k in deadlines(old)}:
        return None   # 新的期限：另一件事
    short = re.sub(r"\s+", " ", _plain(said[0])).strip()
    return (f"这几个小时里已经跟他说过急了（「{short[:30]}」）：再说一遍「急」他也不会更快，去掉这句，"
            "只说新出的和要他做的；确实是另一件事、或他问起，加 --style-ok")


# ---- 口头禅换着说----
# 12-10 统计最近 30 天：「好嘞」开头 40 次、「好嘞，收到」原句 10 次、「记下啦」12 次、「谢谢你指路」「久等啦，刚在跟进手上的事」反复出现。
# 同事接活多说「好的 / 行 / OK / 可以 / 嗯嗯 / 好滴」，主人「可以 / ok / 好嘞收到」，道谢「好的谢谢 / 辛苦了 / 感恩」。
# 这类口头禅：这个会话最近 STOCK_CHAT 条里用过的、或者 Odo 最近 STOCK_ALL 条（不分会话）里已经用了 STOCK_ALL_MAX 次的，打回换一个。
STOCK_CHAT, STOCK_ALL, STOCK_ALL_MAX = 3, 12, 3
STOCK = [  # (场景, 认哪些说法, 可以换成)
    ("接活", r"好嘞|好的|好呀|好滴|好哒|收到|收到啦|收到收到|行|ok|okk|没问题|可以|好好", "好～ / 行 / 可以 / 没问题 / 收到 / OK / 好滴，或者不垫这句、直接说事"),
    ("明白", r"明白啦|明白了|明白|记下啦|记下了|记住啦|记住了|懂啦|懂了|了解|了解啦|知道啦|知道了|get", "懂啦 / 了解 / 记下了 / 知道啦 / 原来是这样，或者直接说你接下来做什么（别把他刚说的再念一遍）"),
    ("肯定回答", r"可以呀|可以的|对呀|对的|有呀|有的|是的|是呀|没错", "可以 / 对 / 有 / 是的，或者直接给答案"),
    ("久等", r"久等啦|久等了|让你久等了|让你久等啦|刚在跟进手上的事|刚才在跟进手上的事", "来啦 / 回晚了 / 刚看到，或者不提、直接说结果"),
    ("抱歉", r"不好意思呀|不好意思哈|不好意思|抱歉|对不起", "直接说改成了什么、接着办什么，不用再认一遍错"),
    ("道谢", r"谢谢你?(指路|帮忙确认|提醒|帮忙)?|谢谢啦|谢啦|多谢|多谢啦|辛苦啦|辛苦了|辛苦你啦|辛苦辛苦|感谢|感恩|多亏你|多亏你啦|帮大忙了|帮大忙啦", "谢啦 / 感谢 / 辛苦啦 / 多亏你 / 帮大忙了 / 感恩，名字放后面也行（「谢谢小禾」→「小禾辛苦啦」）"),
]
_STOCK_RX = [(scene, re.compile(rf"(?:{pat})", re.I), alt) for scene, pat, alt in STOCK]
_CLAUSE_SPLIT = re.compile(r"[，,。！!～~？?\n、；;：:（）()]+")


def stock_clauses(text):
    """一条消息里的口头禅短句（逐个短句整句对上才算，「好嘞，收到」算两个），返回 [(短句, 场景, 可以换成)]"""
    t = re.sub(r"<at[^>]*>.*?</at>|@\S+|:[A-Za-z0-9_]+:|[\U0001F300-\U0001FAFF\u2600-\u27BF\ufe0f]", "", _plain(text or ""))
    out = []
    for cl in _CLAUSE_SPLIT.split(t):
        cl = re.sub(r"\s+", "", cl)
        if not 2 <= len(cl) <= 9:
            continue
        for scene, rx, alt in _STOCK_RX:
            if rx.fullmatch(cl):
                out.append((cl.lower(), scene, alt))
                break
    return out


def stock_repeat(text, recent_chat, recent_all):
    """recent_chat：这个会话最近发过的（新的在前）；recent_all：Odo 最近发的全部（不分会话）。重复了返回问题说明，否则 None"""
    mine = stock_clauses(text)
    if not mine:
        return None
    chat = {c for old in recent_chat[:STOCK_CHAT] for c, _, _ in stock_clauses(old)}
    counts = {}
    for old in recent_all[:STOCK_ALL]:
        for c in {c for c, _, _ in stock_clauses(old)}:
            counts[c] = counts.get(c, 0) + 1
    for c, scene, alt in mine:
        if c in chat:
            return f"「{c}」这段对话刚说过（{scene}），换一个：{alt}"
        if counts.get(c, 0) >= STOCK_ALL_MAX:
            return f"「{c}」最近几条里已经说了 {counts[c]} 次（{scene}），换一个：{alt}"
    return None


# ---- 笑声老是一个长度----
# 近 40 天 Odo 笑了 30 次，27 次是两个字的「哈哈」「嘿嘿」；同事最常打三个、五个，主人五到七个。
# 笑可以笑，只是跟这段对话最近 LAUGH_CHAT 条、或 Odo 最近 LAUGH_LAST 次笑（不分会话）一模一样时，打回换个长短。
LAUGH_CHAT, LAUGH_DAYS = 8, 3
LAUGH_LAST, LAUGH_LAST_DAYS = 3, 14
_LAUGH = re.compile(r"哈{2,}|嘿{2,}|嘻{2,}|(?<![a-z0-9-])h{3,}(?![a-z0-9-])", re.I)


def laughs(text):
    """一条消息里的笑声，照原样长短，按先后"""
    return [m.lower() for m in _LAUGH.findall(outside_draft(_plain(text or "")))]


def laugh_repeat(text, recent_chat, last_laughs):
    """recent_chat：这个会话最近发过的；last_laughs：Odo 最近几次怎么笑的（都是新的在前）。笑得一模一样返回问题说明，否则 None"""
    mine = laughs(text)
    used = [x for old in recent_chat[:LAUGH_CHAT] for x in laughs(old)] + list(last_laughs[:LAUGH_LAST])
    same = next((x for x in mine if x in used), None)
    if not same:
        return None
    return (f"又是「{same}」（最近几次笑的是：{'、'.join(dict.fromkeys(used))}）：照笑，换个长短，看有多好笑——"
            "顺口接一句两三个字，逗到了四五个，笑疯了六七个；对方笑一长串你也跟着多笑几声，放句尾也行")


# ---- 接夸老是一个梗（主人 12-28 收新说法时定）----
# 12-21 到 12-25 被夸 7 次，次次「小云飘高了两米」。对着不同的人说的，跟这个会话比看不出来，所以跟 Odo 最近 PRAISE_LAST 次接夸比（不分会话）。
PRAISE_LAST, PRAISE_DAYS = 3, 14
PRAISE = [("飘高了", r"飘(?:得)?(?:高|上天|起来)|往上飘|飘到(?:天花板|天上|房顶|屋顶)|原地起飞"), ("谢谢夸奖", r"谢谢你?的?夸"), ("积雨云", r"积雨云"),
          ("低调低调", r"低调低调"), ("先存着", r"这句(?:话)?我?先存着"), ("充电完成", r"今天充电完成|(?:小云|Odo) ?(?:今天)?充满电"), ("一半功劳", r"一半功劳")]
_PRAISE_RX = [(name, re.compile(rx)) for name, rx in PRAISE]


def praise_lines(text):
    """这条接夸用了哪几个梗"""
    t = _plain(text or "")
    return [name for name, rx in _PRAISE_RX if rx.search(t)]


def praise_repeat(text, last):
    """last：Odo 最近几次接夸用的梗（新的在前，每次一组）。撞了返回问题说明，否则 None"""
    used = [x for names in last[:PRAISE_LAST] for x in names]
    same = next((x for x in praise_lines(text) if x in used), None)
    return same and (f"被夸又是「{same}」（最近几次用过：{'、'.join(dict.fromkeys(used))}）：换一句，先接他夸的那件具体的事；"
                     "没说哪件事，就顺着他的话逗一句")


# ---- 连着认错（主人 12-20）----
# 一个多小时里先回「刚才是我问偏了」又回「是我多问了」。口头禅检查只认整句「不好意思」「抱歉」，
# 还建议换成「怪我 / 是我没弄清楚」，换着花样认错都放行。改成按意思认：这段对话最近 STOCK_CHAT 条里认过一次，再认就打回。
# 「不好意思，能帮我……」是客气开口，不算认错。
_SORRY = re.compile(
    r"多问(?:了|你|的)|问多了|问偏|(?<!没)问错|重复问(?:了|你)|怪我|我的锅|我认错|对不起"
    r"|(?:不好意思|抱歉)(?![^。！？!?\n]{0,14}(?:麻烦|能不能|能帮|可以帮|想问|请你|请问|打扰))"
    r"|(?:是我|我刚才|刚才我|刚才)[^，,。！？!?\n]{0,8}(?:弄错|搞错|说错|认错|看错|找错|催错|发错|理解错|理解偏|想岔|会错意|说绕|没弄清|没说清)")


def sorry(text):
    """这条里认错的那几个字，没认错返回 None"""
    m = _SORRY.search(outside_draft(_plain(text or "")))
    return m.group(0) if m else None


def sorry_repeat(text, recent_chat):
    """recent_chat：这个会话最近发过的（新的在前）。刚认过错又认一次返回问题说明，否则 None"""
    now_said = sorry(text)
    if not now_said:
        return None
    for old in recent_chat[:STOCK_CHAT]:
        before = sorry(old)
        if before:
            return (f"又认了一次错（这条「{now_said}」，这段对话刚说过「{before}」）：第一句直接答他要的、说接着办什么，"
                    "不换个说法再认一遍；前面问的不用他回了，最后带半句「…那句不用回」就够")
    return None


# ---- 一问一答像做问卷----
# 问同事一套业务规则：15 分钟连着 6 条都以问句收尾，条条「呀？」「嘛？」，每条单看都合格。
# 连着第三条还在问就打回，让它把清楚的摆出来、缺的一次问全；写成分块的（先摆再问）放行。连着两条「呀？」收尾也打回。
ASK_GAP_DAYS = 2 / 24   # 2 小时内算同一段对话
ASK_STREAK = 3
_ENDS_ASK = re.compile(r"[?？][^\w?？]{0,8}$")
_ENDS_YA = re.compile(r"呀\s*[?？][^\w?？]{0,8}$")


def ask_streak(text, recent_chat):
    """recent_chat：这个会话 ASK_GAP_DAYS 内发过的（新的在前）。又是一条问句收尾的返回问题说明，否则 None"""
    mine = qmark(outside_draft(_plain(text or ""))).strip()
    if structured(text) or not _ENDS_ASK.search(mine):
        return None
    before = [qmark(_plain(x or "")).strip() for x in recent_chat[:ASK_STREAK - 1]]
    if len(before) == ASK_STREAK - 1 and all(_ENDS_ASK.search(x) for x in before):
        return (f"连着第 {ASK_STREAK} 条都在问，像做问卷：查得到、猜得到的别问，不影响怎么做的删掉；够用了就说接下来做什么，不带问号。"
                "真还缺的，写成分块一次问完（**我查到的** 一行一条，**想问你** 一两条，见 codex/tone.md「跟提需求的人对规则」）。"
                "正在一步步排查、缺这句办不下去的，加 --style-ok")
    if before and _ENDS_YA.search(mine) and _ENDS_YA.search(before[0]):
        return "上一条也是「呀？」收尾：这条换成平常的问法（「现在是谁在做？」），别条条都「呀」"
    return None


# ---- 每条都叫名字----
# 同事一下午连收四条「小禾，……」：tone.md 的示范句都以名字开头，Codex 照着每条都带。
# 真人在飞书里聊着天不会每句先喊一声名字：隔了半天第一次找他、或者群里要指明是谁，才叫一次。
NAME_GAP_DAYS = 0.25   # 6 小时内 Odo 在这个会话说过话，就算正聊着


def names_of(display):
    """「周木子（Hazel/禾禾）」→ {周木子, Hazel, 禾禾}；三个字的中文名再加名（周木子 → 木子）"""
    out = set()
    for i, tok in enumerate(re.split(r"[（）()/、,，\s]+", (display or "").strip())):
        tok = tok.strip()
        if len(tok) < 2:
            continue
        out.add(tok)
        if i == 0 and re.fullmatch(r"[一-鿿]{3}", tok):  # 只有本名取名字，昵称不拆
            out.add(tok[1:])
    return out


def name_opening(text, names):
    """开头（第一个短句里）叫了对方名字就返回那个名字，否则 None"""
    if not names:
        return None
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    m = re.match(rf"\s*(?:[^，,。！？!?\n]{{0,4}}[，,]\s*)?({alt})\s*[，,～~！!]", _plain(text))
    return m.group(1) if m else None


# 主人 12-11：编辑的原消息对方还没读，改完他是第一次看到这条，开头却写「这票改分箱啦」，他不知道改了什么。
# 只看第一句：对着旧版说的话（改成…了、更正、刚才那条……）。问句（改成 X 了吗）不算。
_EDIT_RELATIVE = [
    # 「这票改分箱啦」是事情本身变了；「改好啦」「帮你把地址改成悉尼了」是替他办完的结果，不拦
    re.compile(r"^(?:(?!把)[^，,。！？!?\n])*?((?:改|换|变)(?!好|完|过)(?:成|为|到)?[^，,。！？!?\n]{1,10}?(?:啦|了))(?=$|[，,。！!～~\s])"),
    re.compile(r"更正|纠正一下|补充一下|更新一下|说错了"),
    re.compile(r"(?:刚才|上面|前面|之前|原来)(?:那条|那句|说的|问的|发的|写的)"),
]


def edit_relative(text):
    """edit-note 的新内容第一句是对着旧版说的（「改分箱啦」「更正一下」）就返回命中的词，否则 None。
    只在对方还没读原消息时拦（__main__._style_gate 去查已读）。"""
    said = qmark(_plain(text)).strip()
    first = re.split(r"[。！？!?\n]", said, maxsplit=1)[0]
    rest = said[len(first):len(first) + 1]
    if rest in ("？", "?") or first.rstrip().endswith(("吗", "嘛")):
        return None
    for rx in _EDIT_RELATIVE:
        m = rx.search(first)
        if m:
            return (m.group(1) if m.re.groups else m.group(0)).strip()
    return None
