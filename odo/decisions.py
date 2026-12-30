"""已经定下来的事。

防的是：对方前几天说过「模板已建好，只复制改时间」、定过几点开始，过两天又拿同一件事去问他——
处理那件在办的一轮只翻了两天聊天。整段历史塞进提示既长又分不清哪句作数（前天说 4–5 场，昨天改成循环到结束），
所以只记「对方明确定下来的」：一条一件，带原话和日期，新的覆盖旧的。回这个人 / 这个群、跟进他的在办时，
代回进程把这里的条目放进提示；要问之前先对这里（odo think --checked 写查过哪儿）。

    python3 -m odo decision add --who "小禾 oc_…" --topic "直播排期" --text "…" --said "12-01 10:05 小禾：…"
    python3 -m odo decision list --who "小禾 oc_…"
    python3 -m odo decision add … --replaces 3      # 改主意了：新的一条顶掉旧的
    python3 -m odo decision drop 3 --reason "…"     # 不作数了（记错、事情结束）

分三类：
- once 本次：只管这一单、这一票。带 --todo 挂在那件在办上，在办关了自动作废；没挂在办的 14 天后作废。
- rule 以后：这个人、这个群以后都照做的规则。照旧贴回他、这个群的提示。
- owner 分工：谁说了某类事、某款货、某个仓归谁。--about 写按什么查（货号、事情、仓），
  不管是谁说的，提示里提到这些东西就会带上（只挂在说的人名下的话，替别人办到这款货时看不到）。
- 规矩也能写 --about（--kind rule --about "海外 带电 渠道"）：替别人办到这些事时也带上，不只回立规矩的人
  （物流定的渠道规矩只挂在他名下的话，替别人选渠道时看不到）。
不写 --kind 时：话里有「本次 / 本票 / 这票 / 仅此」这类字的算 once，其余算 rule；写了 --about 就要写明 --kind（rule 还是 owner）。

--about 怎么写（写得太泛，一句「在吗」就会带进十来条不相干的规矩）：
- 空格分开的是「任一个对上就算」；用 + 连起来的要同时出现才算：`欧洲+退货`、`海外+寄`、`官网+重发`。
- 英文、数字按整词对：`POD` 不撞 tripod，`IG` 不撞 high；数字结尾的（货号）后面跟字母也算（K27 对得上 K27B）。
- 单独一个泛词不收（GENERIC：渠道、物流、审批、欧洲……，纯数字、两个字母的英文），要跟事情连起来写。
- 改词用 `decision edit <id> --about "…"`，不用 --replaces 重记（编号和时间不变）。

    python3 -m odo decision add --kind owner --about "K27" --who "阿澄 ou_…" --topic "K27 分货" --text "K27 归老周" --said "…"
    python3 -m odo decision list --kind owner --about K27
    python3 -m odo decision add --kind rule --about "海外+带电" --who "木子 ou_…" --topic "海外渠道" --text "…" --said "…"
"""
import datetime
import json
import re

from . import store

BJ = datetime.timezone(datetime.timedelta(hours=8))
MAX_TEXT = 400
KINDS = {"once": "本次", "rule": "以后", "owner": "分工"}
ONCE_DAYS = 14   # 没挂在办的「本次」多久作废
ONCE_RE = re.compile(r"本次|本票|这票|此票|这一票|本单|这单|此单|仅此|仅限本次|这次")


class DecisionError(ValueError):
    pass


def _db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        who TEXT,          -- 空格分开的几个键：名字、open_id、chat_id（群的事写群 chat_id）
        topic TEXT,        -- 哪件事，几个字（「直播秒杀排期」）
        text TEXT,         -- 定下来的是什么，一两句
        said TEXT,         -- 谁、北京时间、原话一句
        source TEXT,       -- 原话那条 message_id
        status TEXT,       -- active / replaced / dropped
        replaced_by INTEGER, reason TEXT,
        by_owner TEXT, created_at INTEGER, closed_at INTEGER)""")
    cols = {r[1] for r in c.execute("PRAGMA table_info(decisions)")}
    for col, typ in (("kind", "TEXT"), ("todo_id", "INTEGER"), ("about", "TEXT")):
        if col not in cols:
            c.execute(f"ALTER TABLE decisions ADD COLUMN {col} {typ}")
    if "kind" not in cols:   # 加类别以前记的：按字面补上
        for r in c.execute("SELECT id, topic, text FROM decisions WHERE kind IS NULL").fetchall():
            c.execute("UPDATE decisions SET kind=? WHERE id=?", (guess_kind(r["topic"], r["text"]), r["id"]))
    return c


def guess_kind(topic, text):
    return "once" if ONCE_RE.search(f"{topic or ''} {text or ''}") else "rule"


def expire(c=None):
    """「本次」作废：挂的在办关了，或者没挂在办、记了超过 ONCE_DAYS 天。留痕不删（status=expired）"""
    c = c or _db()
    now = store.now()
    n = 0
    try:
        n += c.execute("""UPDATE decisions SET status='expired', closed_at=?, reason='在办 #' || todo_id || ' 关了'
                          WHERE status='active' AND kind='once' AND todo_id IS NOT NULL
                          AND todo_id IN (SELECT id FROM todos WHERE status!='open')""", (now,)).rowcount
    except Exception:   # 还没有 todos 表（单测、新库）
        pass
    n += c.execute("""UPDATE decisions SET status='expired', closed_at=?, reason=?
                      WHERE status='active' AND kind='once' AND todo_id IS NULL AND created_at<?""",
                   (now, f"本次的事，记了超过 {ONCE_DAYS} 天", now - ONCE_DAYS * 86400)).rowcount
    return n


def bj(ts):
    return datetime.datetime.fromtimestamp(ts, BJ).strftime("%m-%d %H:%M") if ts else ""


def _keys(s):
    return [k for k in re.split(r"[\s,，、/（）()]+", s or "") if len(k) >= 2]


# 单独出现时太泛、几乎每次都会撞上的词：要跟事情用 + 连起来（「欧洲+退货」「官网+重发」）。
# 自己公司里天天挂在嘴边的系统名、品牌名、平台名也加进来
GENERIC = {w.lower() for w in """
渠道 运费 报价 原表 物流 快递 寄送 发货 配货 备货 回货 到货 入库 外箱 查件 用途 材质 报关 工单 客服 售后 品质
直播 分货 调到 在办 审批 库存 广告 店铺 主页 账号 权限 退款
北美 日韩 欧洲 东南亚 印尼 越南 日本 美国 加拿大 德国 英国 法国 中国 国内 海外
tiktok tk amazon 亚马逊 b2b b2c meta facebook fb ig instagram youtube shopify shop kol bot
erp null
""".split()}


def _terms(about):
    """--about 拆成几组：组之间任一组对上就算，组里用 + 连的几个词都要出现"""
    return [[p for p in t.split("+") if p] for t in _keys(about) if any(t.split("+"))]


_ASCII = re.compile(r"[A-Za-z0-9._\-]+")


def _part_hit(p, low):
    p = p.lower()
    if not _ASCII.fullmatch(p):
        return p in low
    right = r"(?![0-9])" if p[-1].isdigit() else r"(?![a-z0-9])"
    return re.search(r"(?<![a-z0-9])" + re.escape(p) + right, low) is not None


def _term_hit(parts, low):
    return all(_part_hit(p, low) for p in parts)


def check_about(about):
    """记、改 --about 时拦掉单独的泛词、纯数字、两个字母的英文；返回出错的说明，没问题返回 None"""
    bad = []
    for parts in _terms(about):
        if len(parts) > 1:
            continue
        p = parts[0].lower()
        if p in GENERIC or p.isdigit() or (len(p) <= 2 and p.isascii() and p.isalpha()):
            bad.append(parts[0])
    if bad:
        return (f"--about 里 {'、'.join(bad)} 单独出现太泛，几乎每次都会对上、把这条带进不相干的事。"
                f"用 + 跟具体的事连起来（例：欧洲+退货、海外+寄、官网+重发），或者换成货号、仓号、渠道名这类具体的词")
    return None


def _row(r):
    d = dict(r)
    d["at_bj"] = bj(d.get("created_at"))
    d["kind_text"] = KINDS.get(d.get("kind") or "", "")
    return d


def get(did):
    r = _db().execute("SELECT * FROM decisions WHERE id=?", (did,)).fetchone()
    if not r:
        raise DecisionError(f"没有 #{did}")
    return _row(r)


def listing(who=None, topic=None, all=False, limit=30, kind=None, about=None, with_about=False, todo=None):
    """who 里任一个键出现在条目的 who 里就算；topic 是子串；about 里任一个键出现在分工条目的 about、topic、text 里就算；
    with_about 只要写了 --about 的（分工、跨人的规矩）；todo 只要挂在这几件在办上的（编号，不管谁说的）。默认只要还作数的，新的在前"""
    tids = {int(x) for x in re.findall(r"\d+", str(todo))} if todo else None
    c = _db()
    expire(c)
    rows = c.execute("SELECT * FROM decisions" + ("" if all else " WHERE status='active'") + " ORDER BY id DESC").fetchall()
    keys = _keys(who)
    akeys = [k.lower() for k in _keys(about)]
    out = []
    for r in rows:
        if keys and not any(k in (r["who"] or "") for k in keys):
            continue
        if topic and topic not in (r["topic"] or ""):
            continue
        if tids is not None and r["todo_id"] not in tids:
            continue
        if kind and (r["kind"] or "") != kind:
            continue
        if with_about and not _keys(r["about"]):
            continue
        if akeys and not any(_part_hit(k, f"{r['about'] or ''} {r['topic'] or ''} {r['text'] or ''}".lower()) for k in akeys):
            continue
        out.append(_row(r))
        if len(out) >= limit:
            break
    return out


def about_hits(d, low):
    """这条的 about 对上了多少：对上的每组按组里的词数算（「欧洲+退货」对上算 2，比单个词准）"""
    return sum(len(t) for t in _terms(d.get("about")) if _term_hit(t, low))


def about_in(text, rows):
    """这段话里提到了哪些条目的 about（货号、事情、仓、国家）：按事查，不管是谁说的。
    对上词多的在前，一样多的新的在前（rows 本来就是新的在前）：提示里只放前几条，别让只沾一个泛词的挤掉对得最准的"""
    low = (text or "").lower()
    if not low.strip():
        return []
    hit = [(about_hits(d, low), n, d) for n, d in enumerate(rows)]
    return [d for k, n, d in sorted((h for h in hit if h[0]), key=lambda h: (-h[0], h[1]))]


# 单票记录跟这次说的是不是同一票：单号、SKU、运单号（带数字的一串），英文名，寄去哪
_CODE = re.compile(r"(?=[A-Za-z0-9_\-]*\d)[A-Za-z][A-Za-z0-9_\-]{3,}|\d{6,}[A-Za-z0-9]*")
_NAME = re.compile(r"(?<![A-Za-z0-9])[A-Z][a-z]{2,}(?![A-Za-z0-9])")
PLACES = """美国 加拿大 墨西哥 巴西 智利 阿根廷 哥伦比亚 秘鲁 英国 爱尔兰 德国 法国 意大利 西班牙 葡萄牙 荷兰 比利时 卢森堡 瑞士 奥地利 瑞典 挪威
丹麦 芬兰 波兰 捷克 斯洛伐克 斯洛文尼亚 匈牙利 罗马尼亚 保加利亚 希腊 克罗地亚 乌克兰 俄罗斯 土耳其 以色列 伊拉克 沙特 阿联酋 埃及 南非 摩洛哥
印度 巴基斯坦 孟加拉 泰国 越南 印尼 马来西亚 新加坡 菲律宾 柬埔寨 日本 韩国 澳洲 澳大利亚 新西兰 夏威夷 巴厘岛""".split()


def ticket_hits(d, text, todo_ids=()):
    """这条「本次」跟这段话说的是不是同一票，越准分越高；对不上是 0。
    todo_ids：他引用的消息所在的在办"""
    own = f"{d.get('topic') or ''} {d.get('text') or ''}"
    low = (text or "").lower()
    tid = d.get("todo_id")
    n = 4 if tid and (tid in todo_ids or re.search(rf"#{tid}(?!\d)", low)) else 0
    if not low.strip():
        return n
    skip = {k.lower() for k in _keys(d.get("who"))} | GENERIC
    n += 3 * sum(_part_hit(w, low) for w in set(_CODE.findall(own)))
    n += 2 * sum(_part_hit(w, low) for w in set(_NAME.findall(own)) if w.lower() not in skip)
    return n + sum(p in low for p in PLACES if p in own)


def owners_in(text, rows=None):
    """这段话里提到了哪些分工条目的 about（货号、事情、仓）"""
    rows = listing(kind="owner", limit=500) if rows is None else rows
    return [d for d in about_in(text, rows) if (d.get("kind") or "owner") == "owner"]


def add(who, topic, text, said, source=None, replaces=None, owner=None, kind=None, todo=None, about=None):
    who, topic, text, said = (x.strip() if x else "" for x in (who, topic, text, said))
    about = (about or "").strip()
    if about and not kind:
        raise DecisionError("写了 --about 要写明 --kind：谁管什么写 --kind owner，别人办事也要照的规矩写 --kind rule")
    kind = kind or guess_kind(topic, text)
    if kind not in KINDS:
        raise DecisionError(f"--kind 只能是 {' / '.join(f'{k}（{v}）' for k, v in KINDS.items())}")
    if kind == "owner" and not _keys(about):
        raise DecisionError("分工（--kind owner）要写 --about：按什么查到这条，货号、事情、仓都行，空格分开（例：--about \"K27 K31\"）")
    if about and kind == "once":
        raise DecisionError("--about 给分工、以后都照做的规矩用；只管这一单的不用写")
    if about and check_about(about):
        raise DecisionError(check_about(about))
    if todo and kind != "once":
        raise DecisionError("--todo 只给「本次」（--kind once）用：在办关了这条跟着作废")
    if not _keys(who):
        raise DecisionError("--who 写这件事归谁：名字、open_id 或群 chat_id，可以写几个")
    if not topic or not text:
        raise DecisionError("--topic、--text 都要写")
    if not re.search(r"\d", said or ""):
        raise DecisionError("--said 写谁、北京时间、原话一句（例：12-01 10:05 小禾：早上 10 点开始）；没有原话的不算定下来")
    if len(text) > MAX_TEXT:
        raise DecisionError(f"--text {len(text)} 字，一条只记一件，{MAX_TEXT} 字以内")
    old = get(replaces) if replaces else None
    if old and old["status"] != "active":
        raise DecisionError(f"#{replaces} 已经不作数了（{old['status']}）")
    now = store.now()
    c = _db()
    with store.tx():
        cur = c.execute("""INSERT INTO decisions (who, topic, text, said, source, status, by_owner, created_at, kind, todo_id, about)
                           VALUES (?,?,?,?,?,'active',?,?,?,?,?)""",
                        (who, topic, text, said, source, owner or "", now, kind, todo, about or None))
        did = cur.lastrowid
        if old:
            c.execute("UPDATE decisions SET status='replaced', replaced_by=?, closed_at=? WHERE id=?", (did, now, replaces))
    same = [d for d in listing(who, topic) if d["id"] != did]
    return did, same


ON_TODO_MAX = 10      # 记新的一条时，同一件在办上的旧条目最多列几条
ON_TODO_TEXT = 70


def on_todo(did):
    """这件在办上别的还作数的条目（不管谁说的），新的在前。同一个人同一件事的已经由 add 的 same 提醒，这里不重复。
    防的是：后来的人说了这条路走不通，早先选的那条没人作废，照着又问了几天"""
    d = get(did)
    if not d.get("todo_id"):
        return []
    same = {x["id"] for x in listing(d["who"], d["topic"], limit=500)} | {did}
    return [x for x in listing(todo=d["todo_id"], limit=500) if x["id"] not in same]


def close_for_todo(tid, c=None):
    """在办关了：挂在它上面的「本次」跟着作废（todos.close 调）"""
    d = _db()   # 先确保表和新列在
    c = c or d
    return c.execute("""UPDATE decisions SET status='expired', closed_at=?, reason=? WHERE status='active' AND kind='once' AND todo_id=?""",
                     (store.now(), f"在办 #{tid} 关了", tid)).rowcount


def edit(did, about=None, kind=None):
    """改按什么查（和类别），编号、原话、时间都不变（用 --replaces 重记的话编号和时间全刷成当天）"""
    d = get(did)
    if d["status"] != "active":
        raise DecisionError(f"#{did} 已经不作数了（{d['status']}）")
    kind = kind or d.get("kind")
    about = d.get("about") if about is None else about.strip()
    if kind not in ("rule", "owner") and about:
        raise DecisionError("--about 只给分工（owner）、以后照做的规矩（rule）用")
    if kind == "owner" and not _keys(about):
        raise DecisionError("分工要有 --about")
    if about and check_about(about):
        raise DecisionError(check_about(about))
    _db().execute("UPDATE decisions SET about=?, kind=? WHERE id=?", (about or None, kind, did))
    return get(did)


def drop(did, reason=None):
    d = get(did)
    if d["status"] != "active":
        raise DecisionError(f"#{did} 已经不作数了（{d['status']}）")
    _db().execute("UPDATE decisions SET status='dropped', reason=?, closed_at=? WHERE id=?", (reason or "", store.now(), did))


REF_DIRS = ("codex",)


def doc_refs(ids, root=None):
    """手册、经验、SOP 里哪几行写着「决定 #12」：[(文件, 行号, 那一行)]。只在本机有 codex/，服务端没有就返回空"""
    import os
    root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    want = re.compile(r"决定[^|\n]*?#(?:" + "|".join(str(int(i)) for i in ids) + r")(?!\d)") if ids else None
    out = []
    for base in REF_DIRS if want else ():
        for d, _, names in os.walk(os.path.join(root, base)):
            for n in sorted(names):
                path = os.path.join(d, n)
                if not n.endswith(".md"):
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        out += [(os.path.relpath(path, root), i, x.strip()) for i, x in enumerate(f, 1) if want.search(x)]
                except (OSError, UnicodeDecodeError):
                    continue
    return out


def after(argv, root=None):
    """decision drop、add --replaces 办成以后，在本机对一遍手册：还照着旧决定写的行列出来，一起改。没有就返回空。
    决定作废了、经验里那行还写着照它走，下次照着办又会错"""
    argv = list(argv)
    if argv[:2] == ["decision", "drop"]:
        ids = [a for b, a in zip(argv[1:], argv[2:]) if a.isdigit() and b != "--reason"][:1]
    elif argv[:2] == ["decision", "add"]:
        ids = [b for a, b in zip(argv, argv[1:]) if a == "--replaces" and b.isdigit()]
        ids += [a.split("=", 1)[1] for a in argv if a.startswith("--replaces=") and a.split("=", 1)[1].isdigit()]
    else:
        return ""
    refs = doc_refs(ids, root)
    if not refs:
        return ""
    return (f"#{'、#'.join(ids)} 不作数了，这几处还照着它写，现在一起改掉（能改的自己改；你改不了的文件记进 codex/notes.md）：\n"
            + "\n".join(f"- {p}:{n} {x[:120]}{'…' if len(x) > 120 else ''}" for p, n, x in refs))


def line(d):
    """放进提示里的一行"""
    tag = {"once": "本次", "owner": "分工"}.get(d.get("kind") or "", "")
    return f"- #{d.get('id')}{'〔' + tag + '〕' if tag else ''}【{d.get('topic') or ''}】{d.get('text') or ''}（{d.get('said') or ''}）"


def add_parser(sub):
    s = sub.add_parser("decision", help="已经定下来的事：对方明确说过的规则、答复，回他和跟进时自动带上（odo/decisions.py）")
    ds = s.add_subparsers(dest="decision_cmd", required=True)
    t = ds.add_parser("add", help="记一条：对方这轮定了规则、答了你的问题、说了以后怎么办")
    t.add_argument("--who", required=True, help="归谁：名字、open_id、群 chat_id，空格分开可写几个")
    t.add_argument("--topic", required=True, help="哪件事，几个字（例：直播秒杀排期）")
    t.add_argument("--text", required=True, help="定下来的是什么，一两句，写成以后照做的规则")
    t.add_argument("--said", required=True, help="谁、北京时间、原话一句")
    t.add_argument("--source", help="原话那条 message_id")
    t.add_argument("--replaces", type=int, help="改主意了：顶掉旧的那条")
    t.add_argument("--kind", choices=list(KINDS), help="once 本次（只管这一单）/ rule 以后（照做的规则）/ owner 分工（谁管什么）；不写按字面猜")
    t.add_argument("--todo", type=int, help="本次的事挂在哪件在办上：在办关了这条跟着作废")
    t.add_argument("--about", help="按什么查：货号、事情、仓，空格分开是任一个，+ 连起来是都要有（例：\"K27 K31\"、\"欧洲+退货 海外+寄\"）。"
                                   "写了的不管是谁说的，替别人办到这些事也会带上；要写明 --kind owner（谁管什么）或 --kind rule（别人也要照的规矩）。"
                                   "单独的泛词（渠道、物流、欧洲……）不收")
    t = ds.add_parser("list", help="还作数的（JSON）")
    t.add_argument("--who", help="名字、open_id、群 chat_id，空格分开")
    t.add_argument("--topic")
    t.add_argument("--all", action="store_true", help="连已经顶掉、作废的一起")
    t.add_argument("--kind", choices=list(KINDS))
    t.add_argument("--about", help="按事查分工：货号、事情、仓，空格分开（例：--kind owner --about K27）")
    t.add_argument("--with-about", action="store_true", help="只要写了 --about 的（分工、跨人的规矩）")
    t.add_argument("--todo", help="挂在这件在办上的，不管谁说的；几件用逗号隔开")
    t.add_argument("--limit", type=int, default=30)
    t = ds.add_parser("edit", help="改按什么查（--about）或类别，编号、时间不变")
    t.add_argument("id", type=int)
    t.add_argument("--about", help="新的按什么查，整串换掉；写空串 \"\" 是去掉（只给规矩用，以后只回立规矩的人时带上）")
    t.add_argument("--kind", choices=["rule", "owner"])
    t = ds.add_parser("drop", help="不作数了：记错了、事情结束了")
    t.add_argument("id", type=int)
    t.add_argument("--reason", required=True)


def main(a):
    from . import owner
    c = a.decision_cmd
    if c == "add":
        did, same = add(a.who, a.topic, a.text, a.said, a.source, a.replaces, owner.current(), a.kind, a.todo, a.about)
        d = get(did)
        msg = f"记下了 #{did}（{d['kind_text']}）" + (f"，顶掉了 #{a.replaces}" if a.replaces else "")
        if d["kind"] == "once" and not a.todo:
            msg += f"\n这条算「本次」，没挂在办，{ONCE_DAYS} 天后作废；要跟着某件在办走就重记加 --todo <id>，其实是以后照做的规则就重记加 --kind rule"
        if same:
            msg += ("\n同一件事还有这几条也作数，过时的用 decision drop，或者重记时加 --replaces：\n"
                    + "\n".join(line(d) for d in same))
        rest = on_todo(did)
        if rest:
            msg += (f"\n在办 #{a.todo} 上还有这些定过的也作数（别人说的也算）。这次说的让哪条走不通、不用再等了，现在就 decision drop <id> --reason，"
                    "并 todo note 写明哪条路不走了：\n"
                    + "\n".join(f"- #{x['id']}【{x['topic']}】{x['text'][:ON_TODO_TEXT]}" + ("…" if len(x["text"]) > ON_TODO_TEXT else "")
                                + f"（{(x['who'] or '').split()[0]} {x['at_bj']}）" for x in rest[:ON_TODO_MAX])
                    + (f"\n另有 {len(rest) - ON_TODO_MAX} 条更早的：decision list --todo {a.todo}" if len(rest) > ON_TODO_MAX else ""))
        return msg
    if c == "list":
        return json.dumps(listing(a.who, a.topic, a.all, a.limit, a.kind, a.about, a.with_about, a.todo), ensure_ascii=False, indent=1)
    if c == "edit":
        d = edit(a.id, a.about, a.kind)
        return f"#{a.id}（{d['kind_text']}）按什么查：{d.get('about') or '（不按事带，只回立规矩的人时带上）'}"
    if c == "drop":
        drop(a.id, a.reason)
        return f"#{a.id} 不作数了"
    raise DecisionError(f"不认识 {c}")
