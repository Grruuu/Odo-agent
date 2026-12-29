"""发消息前的说话检查：只拦机械认得出来的毛病，语气好不好还得靠规则、样本和人看。

零依赖，Python 3.9+，单个文件，拷走就能用。

代码里用：
    from tone_lint import review, message
    problems = review(text, intent="result", recent=["上一条", "上上条"], names=["小禾"])
    if problems:
        把 message(problems) 还给模型，让它改一稿；[] 才真的发

命令行用（退出码 0 = 可以发，5 = 要改）：
    echo "消息正文" | python3 tone_lint.py --intent blocked --recent recent.json

recent 是这段对话里你最近发过的消息，新的在前。

规则 1–16 的一部分取自 Humanizer-zh 和「说人话」两个开源项目（MIT）里适合聊天的部分，其余是真实沟通里一条条攒的。
"""
import argparse
import difflib
import json
import re
import sys

# ---- 阈值：按飞书桌面端的宽度定的，换平台自己调（set_limits 或 --config）----
LIMITS = {
    "chars": 300,        # 全文
    "para": 60,          # 一段几个字：再长，宽屏上就铺满一整行
    "sentence": 60,      # 一句几个字
    "para_sentences": 3,  # 一段几句
    "paren": 15,         # 括号里几个字
    "choice": 40,        # 「A 还是 B」写成一句，超过这么长就该分行编号
    "prose_paras": 2,    # 超过几段就改成分块
    "item": 40,          # 分块里一行几个字
    "bold": 2,
    "emoji": 1,
    "tildes": 2,
    "questions": 4,
}

# 每条：(毛病, 正则)。确实要这么写（引用报错原话）时，调用方自己放行
RULES = [
    ("客服腔", r"好问题|希望(这|以上)?对你有(所)?帮助|如有(任何)?(疑问|需要|问题)|随时(联系|找)我|很高兴(为你|能)|感谢你的(耐心|理解)"),
    ("开头预告（直接说）", r"^(下面|以下|接下来)(我)?(来|为你|给你)?(说明|介绍|汇报|总结|看看)|^(以下是|如下[:：])"),
    ("公文词、AI 高频词", r"核验|核实|现为|沿用|予以|请知悉|烦请|敬请|目前状态为|赋能|至关重要|无缝|闭环|深入(探讨|了解|分析)"),
    ("「进行」加动词（直接写动词）", r"进行(了)?(提交|处理|核对|确认|查询|沟通|调整|操作|跟进|更新|审批)"),
    ("套话收尾", r"(有(任何)?问题|有需要)(请|可以)?随时|期待(你的|您的)?(回复|反馈)|以上(就是|是)|祝(你)?(工作)?顺利"),
    ("限定词叠在一起", r"也许可能|可能也许|大概应该|应该大概|或许可能"),
    ("用了「您」", r"您"),
    ("感叹号连用", r"[！!]{2,}"),
    ("目的从句（删掉，对方知道为什么）", r"方便(你|您)(直接)?(跟|和|去|查|看|对|聊|了解|参考)|以便|这样你就(能|可以)"),
    ("在解释自己怎么想的（对方问才说）", r"我(当时|之所以)?想到.{0,15}是因为|我把.{0,20}想到了"),
    ("系统日志腔", r"读回(一致|不一致|核对|确认)?|回读|^\s*(核对|联动|校验|结果|状态)[:：]"),
    ("中文标点后面多了空格", r"[～，。！？、；：] +(?=[\u4e00-\u9fff（])"),
    ("附了没人要的话术（对方开口要才写）", r"(可以|能)(这样|这么)(说|问|发|回)[:：]|可以(分别|直接)?发(这|下面)(一)?句"),
    ("说自己不下班", r"(24|二十四)\s*小时(都)?(在|在线|待命)|全天(候|在线|待命)"),
    ("盯着别人几点看了消息（只说「还没回」）", r"\d{1,2}[:：]\d{2}\s*(就)?(已读|看过|看了|读了)|已读(未回|不回|没回)"),
    ("用了直角引号（直接说，真要引原话用“”）", r"[「」]"),
]
_RULES = [(name, re.compile(p, re.M)) for name, p in RULES]

INTENTS = {
    "result": "报结果", "progress": "报进度", "chat": "打招呼、道谢、问身份", "decline": "办不了",
    "ask_decision": "请他拍板", "ask_info": "缺信息要问", "delegate": "替人找第三个人",
    "blocked": "卡住、出错", "correction": "改口、认错", "group_action": "群里办事",
}
CALM = {"blocked", "correction"}   # 这两种不用感叹号

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_NUMBERED = re.compile(r"^\d{1,2}[.、)）]\s*")
_HEAD = re.compile(r"^\*\*[^*\n]{1,8}\*\*[:：]?$")
_ITEM = re.compile(r"^(\d{1,2}[.、)）]|[-•·])\s*\S")
_STAT = re.compile(r"^[^·•\-*\s:：][^:：]{0,14}?\s*\d[\d.,，%万千]*\s*\S{0,3}$")   # 排名、统计：「补发 125」
_SOFT_IN_ITEM = re.compile(r"麻烦|就行|就可以|啦|哦|呀|一下")
_ID = r"[A-Z]{2,}[-_]?\d{4,}"
_RANGE = re.compile(r"\d{1,2}[:：]\d{2}\s*[-–~～至到]\s*\d{1,2}[:：]\d{2}")
_ENDS_SENT = "[。！？?!；;]+"


def set_limits(**kw):
    unknown = set(kw) - set(LIMITS)
    if unknown:
        raise ValueError("没有这些阈值：" + "、".join(sorted(unknown)))
    LIMITS.update(kw)


def plain(text):
    """对方看到的字：标签、加粗记号去掉，链接只算看得见的那几个字"""
    t = re.sub(r"<[^>]+>", "", text or "")
    t = re.sub(r"\[([^\]]*)\]\(\s*https?://[^)\s]+\s*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "链接", t)
    return re.sub(r"[*_`]", "", t)


def qmark(text):
    """「能发不～」「到了没～」也是在问：后面照问号认"""
    return re.sub(r"((?<=[^，,。！!？?～~；;：:\n要才偏可并也不])不|(?<=了) ?没)[～~]+", r"\1？", text or "")


def length(s):
    """中文照字数；整段没有中文的按词算，一个词顶一个半字"""
    if _CJK.search(s):
        return len(re.sub(r"\s", "", s))
    return round(1.5 * len(re.findall(r"\S+", s)))


def structured(text):
    """写成了分块：有加粗小标题行，下面一件一行至少两条"""
    lines = [x.strip() for x in (text or "").split("\n")]
    return any(_HEAD.match(x) for x in lines) and sum(1 for x in lines if _ITEM.match(x)) >= 2


def tidy(text):
    """每一段、每一行最后的句号去掉。这种不用打回，发之前直接改掉"""
    return re.sub(r"(?m)(?<!。)。[ \t]*$", "", text or "")


def _blocks(body):
    out = []
    for i, line in enumerate(x.strip() for x in body.split("\n")):
        if not _ITEM.match(line):
            continue
        s = _ITEM.sub("", line, count=1)
        n = len(re.sub(r"\s", "", re.sub(r"[A-Za-z0-9.%]+", "w", re.sub(_ID, "", s))))
        if n > LIMITS["item"]:
            out.append(f"分块第 {i + 1} 行 {n} 字：一行只写一件，写成「对象：结果或要做的事」，{LIMITS['item']} 字以内")
            break
    soft = sorted({m.group(0) for line in body.split("\n") if _ITEM.match(line.strip()) for m in _SOFT_IN_ITEM.finditer(line)})
    if soft:
        out.append(f"分块条目里有软化词：{'、'.join(soft)}（分块要精简）")
    return out


def check(text, intent=None):
    """只看这一条本身。返回问题列表，[] 就是没问题"""
    if intent and intent not in INTENTS:
        raise ValueError("intent 只能是：" + " / ".join(INTENTS))
    body, out, blocks = plain(text), [], structured(text)
    for name, rx in _RULES:
        hits = sorted({m.group(0).strip() for m in rx.finditer(body)})
        if hits:
            out.append(f"{name}：{'、'.join(hits)}")
    if intent in CALM and re.search(r"[！!]", body):
        out.append(f"{INTENTS[intent]}不用感叹号，语气放稳")

    # 汇报模板：一行一个「名目：值」、最后一行「下一步：」
    labels = [x for x in re.findall(r"(?m)^\s*[-•*]?\s*([\u4e00-\u9fffA-Za-z]{1,6})[:：]\s*\S", body) if not re.fullmatch(r"https?|[A-Za-z]{1,3}", x)]
    if not blocks and (re.search(r"(?m)^\s*下一步[:：]", body) or len(labels) >= 2):
        out.append("汇报模板：一行一个「名目：值」。状态放进句子里说，最后一句直接说接下来谁做什么")

    times = re.findall(r"(?<![\d:：])\d{1,2}[:：]\d{2}(?![\d:：])",
                       _RANGE.sub("9:00", "\n".join(x for x in body.split("\n") if not _NUMBERED.match(x.strip()))))
    if len(times) >= 2:
        out.append(f"几点几分报了 {len(times)} 个：说大概（「下午四点多」「刚才」），要对方掐点的只留一个")

    # 清单：两段以内说整句话；让对方回序号的选项、5 项以上的统计不算
    listy = False
    for block in re.split(r"\n\s*\n", body):
        lines = [x.strip() for x in block.split("\n") if x.strip()]
        stats = [x for x in lines[1:] if _STAT.match(x)]
        if len(stats) >= 5 and len(stats) == len(lines) - 1:
            continue
        listy = listy or len([x for x in lines[1:] if not _NUMBERED.match(x)]) >= 3
    if blocks:
        out += _blocks(body)
    elif listy or re.search(r"(?m)^\s*[·•\-*]\s*\S", body):
        out.append("列成了清单：几样东西用整句话说；事情多就改成分块，每块一行加粗小标题")

    m = re.match(r"\s*(看下|看一下|请)(?![求假])", body)
    if m:
        out.append(f"开头是光秃秃的「{m.group(1)}」，像下命令：先说事，再说要他做什么")

    bold = len(re.findall(r"\*\*[^*]+\*\*", text or "")) - sum(1 for x in (text or "").split("\n") if _HEAD.match(x.strip()))
    for n, key, why in ((len(re.findall("[～~]", body)), "tildes", "「～」{} 个，挑最想放软的那句加"),
                        (bold, "bold", "加粗 {} 处，只给要对方动手的单号或动作"),
                        (len(_EMOJI.findall(body)), "emoji", "表情 {} 个"),
                        (len(re.findall(r"[?？]+", qmark(body))), "questions", "问号 {} 个，拆开问，别连环追问")):
        if n > LIMITS[key]:
            out.append(why.format(n) + f"（最多 {LIMITS[key]}）")
    if body.count("——") >= 2:
        out.append("破折号用了好几个：直接说")

    prose = "\n".join(x for x in body.split("\n") if not (blocks and _ITEM.match(x.strip())))
    for s in re.split(_ENDS_SENT + r"|[\n～~]+", prose):
        if length(s) > LIMITS["sentence"] and not re.search(_ID + "|链接", s):
            out.append(f"一句话 {length(s)} 字（“{s.strip()[:12]}……”）：一句只说一件事，拆成两三句")
            break
    for inner in re.findall(r"[（(]([^）)]*)[）)]", body):
        if length(inner) > LIMITS["paren"]:
            out.append(f"括号里塞了 {length(inner)} 字：长的单独说一句")
            break
    for s in re.split(r"(?<=[?？。！!；;])|\n", qmark(body)):
        if "还是" in s and re.search(r"[?？]", s) and length(s) > LIMITS["choice"]:
            out.append("二选一写成了一长句：先一句问清楚，选项各占一行写「1. 2.」")
            break
    for i, para in enumerate(p for p in re.split(r"\n+", body) if p.strip()):
        if blocks and (_ITEM.match(para.strip()) or _HEAD.match(para.strip())):
            continue
        n, k = length(para), len([x for x in re.split(_ENDS_SENT, qmark(para)) if x.strip()])
        if n > LIMITS["para"] and not re.search(_ID + "|链接", para):
            out.append(f"第 {i + 1} 段 {n} 字（一段最多 {LIMITS['para']}）：删掉对方用不上的，或者拆开")
        elif k > LIMITS["para_sentences"]:
            out.append(f"第 {i + 1} 段 {k} 句（一段最多 {LIMITS['para_sentences']} 句）：他能自己推出来的、你怎么核实的都删掉")
    paras = [b for b in re.split(r"\n\s*\n", body) if b.strip()]
    if not blocks and len(paras) > LIMITS["prose_paras"]:
        out.append(f"写了 {len(paras)} 段：超过 {LIMITS['prose_paras']} 段改成分块，要他做的放最前")
    if length(body) > LIMITS["chars"]:
        out.append(f"全文 {length(body)} 字（最多 {LIMITS['chars']}）：拆成两条，或删掉他用不上的")
    return out


# ---- 跟最近说过的比：单看每条都合格，连着看才像复读机 ----
STOCK = [   # (场景, 哪些说法, 可以换成)
    ("接活", r"好嘞|好的|好呀|好滴|收到|收到啦|收到收到|行|没问题|可以|ok", "好～ / 行 / 可以 / 没问题，或者不垫、直接说事"),
    ("明白", r"明白啦|明白了|明白|记下啦|记下了|懂啦|懂了|了解|知道啦|知道了", "懂啦 / 了解 / 原来是这样，或者直接说接下来做什么"),
    ("肯定回答", r"可以呀|可以的|对呀|对的|有呀|有的|是的|是呀|没错", "对 / 有 / 可以，或者直接给答案"),
    ("久等", r"久等啦|久等了|让你久等了|让你久等啦|刚在忙", "来啦 / 刚看到，或者不提"),
    ("道谢", r"谢谢你?(帮忙确认|提醒|帮忙)?|谢啦|多谢|辛苦啦|辛苦了|感谢|多亏你|帮大忙了", "谢啦 / 辛苦啦 / 多亏你 / 帮大忙了"),
]
_STOCK = [(scene, re.compile(rf"(?:{p})", re.I), alt) for scene, p, alt in STOCK]
_LAUGH = re.compile(r"哈{2,}|嘿{2,}|嘻{2,}")
_SORRY = re.compile(r"多问了|问偏|(?<!没)问错|重复问(?:了|你)|怪我|我的锅|对不起"
                    r"|(?:不好意思|抱歉)(?![^。！？!?\n]{0,14}(?:麻烦|能不能|能帮|想问|请你|打扰))"
                    r"|(?:是我|我刚才|刚才)[^，,。！？!?\n]{0,8}(?:搞错|说错|认错|看错|催错|发错)")
_ENDS_ASK = re.compile(r"[?？][^\w?？]{0,8}$")


def _clauses(text):
    out = []
    for c in re.split(r"[，,。！!～~？?\n、；;：:（）()]+", _EMOJI.sub("", plain(text))):
        c = re.sub(r"\s+", "", c)
        for scene, rx, alt in _STOCK if 1 < len(c) < 10 else ():
            if rx.fullmatch(c):
                out.append((c, scene, alt))
                break
    return out


def _skeleton(text):
    """去掉人名单号、标点，只剩句式"""
    return re.sub(r"[\W_]+", "", re.sub(r"@\S+|[A-Za-z0-9][A-Za-z0-9_.-]*", "", plain(text)))


def repeats(text, recent, names=()):
    """recent：这段对话里你最近发过的，新的在前（最多看 8 条，建议只传几小时内的）。names：对方的名字、叫法"""
    recent, out = [x for x in (recent or []) if x][:8], []
    if not recent:
        return out
    new = _skeleton(text)
    for old in recent[:5]:
        o = _skeleton(old)
        if min(len(new), len(o)) >= 8 and difflib.SequenceMatcher(None, new, o).ratio() >= 0.7:
            out.append(f"和最近一条句式差不多（“{plain(old).strip()[:24]}”）：换个开头和说法")
            break
    said = {c for old in recent[:3] for c, _, _ in _clauses(old)}
    for c, scene, alt in _clauses(text):
        if c in said:
            out.append(f"“{c}”刚说过（{scene}），换一个：{alt}")
            break
    laughed = {x for old in recent for x in _LAUGH.findall(plain(old))}
    same = next((x for x in _LAUGH.findall(plain(text)) if x in laughed), None)
    if same:
        out.append(f"又是“{same}”：照笑，换个长短，看有多好笑")
    sorry = _SORRY.search(plain(text))
    if sorry and any(_SORRY.search(plain(x)) for x in recent[:3]):
        out.append(f"又认了一次错（“{sorry.group(0)}”）：这段对话刚认过，直接答他要的")
    if not structured(text) and _ENDS_ASK.search(qmark(plain(text)).strip()) and len(recent) >= 2 \
            and all(_ENDS_ASK.search(qmark(plain(x)).strip()) for x in recent[:2]):
        out.append("连着第 3 条都在问，像做问卷：查得到、猜得到的别问，真缺的一次问完")
    alt = "|".join(re.escape(n) for n in sorted(names or (), key=len, reverse=True))
    m = alt and re.match(rf"\s*(?:[^，,。！？!?\n]{{0,4}}[，,]\s*)?({alt})\s*[，,～~！!]", plain(text))
    if m:
        out.append(f"开头又叫了“{m.group(1)}”：正聊着就直接说事")
    return out


def review(text, intent=None, recent=None, names=()):
    """发送前调这一个：这条本身的毛病 + 跟最近几条重复的"""
    return check(text, intent) + repeats(text, recent, names)


def message(problems):
    """还给模型看的话"""
    return "没发：这条读起来不像同事随手打的字。\n- " + "\n- ".join(problems) + "\n照提示改一稿再发，事实不能动。"


def main(argv=None):
    ap = argparse.ArgumentParser(description="发消息前的说话检查。正文从标准输入读，或用 --text")
    ap.add_argument("--text")
    ap.add_argument("--intent", choices=sorted(INTENTS))
    ap.add_argument("--recent", help="JSON 文件：你最近发过的消息，字符串数组，新的在前")
    ap.add_argument("--name", action="append", default=[], help="对方的名字、叫法，可以写多个")
    ap.add_argument("--config", help="JSON 文件：改阈值，比如 {\"para\": 80}")
    a = ap.parse_args(argv)
    if a.config:
        with open(a.config, encoding="utf-8") as f:
            set_limits(**json.load(f))
    recent = []
    if a.recent:
        with open(a.recent, encoding="utf-8") as f:
            recent = json.load(f)
    problems = review(a.text if a.text is not None else sys.stdin.read(), a.intent, recent, a.name)
    if problems:
        print(message(problems), file=sys.stderr)
        return 5
    print("可以发")
    return 0


if __name__ == "__main__":
    sys.exit(main())
