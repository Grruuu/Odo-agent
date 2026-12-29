"""开发需求（主人 11-25）：Odo 遇到要改系统才能解决的事，总结好放到开发需求列表（odo dev list），主人看到了自己去领。

Odo（Codex）回人时碰到 bug、缺功能、流程要改，自己改不了：
  1. `dev add` 登记一条：要改什么、为什么（谁、原话）、给 Claude 的说明；不私聊主人，只放平台；
  2. 主人在平台「开发」栏看到，点「复制给 Claude」贴进他的 Claude 会话，点「领了」；不做就点「不做」；
  3. Claude 做完上线跑 `dev done`，Odo 建一条马上到点的在办，去告诉当初提的人。

（11-25 先做过「主人回『派』→ Odo 在 Mac 上开 Claude 新会话预填说明」，主人说不用，改成放平台自己领。）

    python3 -m odo dev add --system crm --title "订单页能批量改地址" --why "小禾 11-25 15:00：一次改 20 个地址要点 20 次" \
        --brief "给 Claude 的说明：现象、要什么、已知线索" \
        --have "订单页只能逐条改地址；批量操作栏有改渠道、没有改地址" --for "小禾" --chat oc_… --message om_…
    python3 -m odo dev list [--all]
    python3 -m odo dev show 3
    python3 -m odo dev done 3 --result "已上线（CRM 1a2b3c4），订单页多选后可一次改地址" \
        --answer "你那 20 个地址现在多选后一次就能改" --cut 无 --pending 无
    python3 -m odo dev drop 3 --reason "主人：先不做"

存在服务端的会话库里（命令自动转过去）。
"""
import datetime
import json
import os
import re

from . import owner, store
from .botconfig import OWNER_NAME

STATUS = {"pending": "待领", "claimed": "已领", "deployed": "待验收", "done": "已上线", "dropped": "不做"}
OPEN = ("pending", "claimed", "deployed")
BJ = datetime.timezone(datetime.timedelta(hours=8))


class DevError(ValueError):
    pass


def _ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS dev_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        system TEXT, title TEXT, why TEXT, brief TEXT,
        for_name TEXT, chat_id TEXT, source_message_id TEXT,
        status TEXT, result TEXT, notify_message_id TEXT,
        by_owner TEXT, created_at INTEGER, updated_at INTEGER, sent_at INTEGER, closed_at INTEGER)""")
    c.execute("UPDATE dev_requests SET status='claimed' WHERE status='sent'")  # 11-25 第一版叫 sent（已派给 Claude）
    cols = {r[1] for r in c.execute("PRAGMA table_info(dev_requests)").fetchall()}
    if "hits" not in cols:  # 同一件事又有人要：记次数，主人按需要的人多少排先后（11-25）
        c.execute("ALTER TABLE dev_requests ADD COLUMN hits INTEGER DEFAULT 1")
    if "deployed_at" not in cols:  # 哪一刻能用了（算开发速度用，updated_at 会被 plus 改掉）
        c.execute("ALTER TABLE dev_requests ADD COLUMN deployed_at INTEGER")
        c.execute("UPDATE dev_requests SET deployed_at=updated_at WHERE status='deployed'")
    if "claimed_by" not in cols:  # 谁领的：平台按钮记 platform，会话记它的会话 ID（平台先点了领了，贴进去的会话再 claim 不能当成撞车）
        c.execute("ALTER TABLE dev_requests ADD COLUMN claimed_by TEXT")
    if "have" not in cols:  # 查过哪些现有功能、差哪一段（只写缺什么，开发会话会照着把已有的再做一遍）
        c.execute("ALTER TABLE dev_requests ADD COLUMN have TEXT")
    if "more" not in cols:  # 上线后又要开发的那一段；再上线就清掉（待验收时补了新要求，看板上要看得出有新活）
        c.execute("ALTER TABLE dev_requests ADD COLUMN more TEXT")
    if "reopened_at" not in cols:  # 哪一刻从待验收退回待领的：上一轮的转交不算这一轮已经转交过
        c.execute("ALTER TABLE dev_requests ADD COLUMN reopened_at INTEGER")
    if "doer" not in cols:  # 现在谁在做；空着就是主人这边（换了人做，开发卡和代回的说法要跟着变）
        c.execute("ALTER TABLE dev_requests ADD COLUMN doer TEXT")


def _db():
    c = store.db()
    _ensure(c)
    return c


def _label(system):
    from . import systems
    if system == "odo":
        return "Odo"
    return (systems.get(system) or {}).get("label") or (system or "").upper()


def _known(system):
    from . import systems
    return system == "odo" or bool(systems.get(system))


def bj(ts):
    return datetime.datetime.fromtimestamp(ts, BJ).strftime("%m-%d %H:%M") if ts else ""


def get(rid):
    r = _db().execute("SELECT * FROM dev_requests WHERE id=?", (rid,)).fetchone()
    if not r:
        raise DevError(f"没有开发需求 #{rid}")
    return r


HAVE_MIN = 10  # 「没有」「没查到」这种不算写了


def _need_have(have):
    """登记前先看系统里已经有什么。只写「缺某功能」，开发会话会照着再做一个"""
    have = (have or "").strip()
    if len(have) < HAVE_MIN:
        raise DevError("缺 --have 现在有什么：查过哪些现有功能（系统手册、工具、页面、已放行的接口），各自能办到哪、差哪一段。"
                       "先照系统手册和工具说明查一遍；现有的能办就直接用，不用登记。修 bug 的写这个功能现在停在哪一步")
    return have


def add(system, title, why, brief, for_name=None, chat_id=None, message_id=None, have=None):
    for k, v in {"--system 哪个系统": system, "--title 要改什么": title, "--why 为什么（谁遇到、原话）": why, "--brief 给 Claude 的说明": brief}.items():
        if not (v or "").strip():
            raise DevError(f"缺 {k}")
    system = system.strip().lower()
    if not _known(system):
        raise DevError(f"不认识系统「{system}」：写 crm / oms / odo，或先在 odo/systems.json 登记")
    have = _need_have(have)
    now = store.now()
    c = _db()
    dup = c.execute(f"SELECT id, status FROM dev_requests WHERE status IN {OPEN} AND system=? AND title=?",
                    (system, title.strip())).fetchone()
    if dup:
        raise DevError(f"已经有一条一样的开发需求 #{dup['id']}（{STATUS[dup['status']]}），别重复报；"
                       f"又有人要就 dev plus {dup['id']} --why …")
    cur = c.execute("""INSERT INTO dev_requests (system, title, why, brief, for_name, chat_id, source_message_id, status,
                       by_owner, created_at, updated_at, have) VALUES (?,?,?,?,?,?,?,'pending',?,?,?,?)""",
                    (system, title.strip(), why.strip(), brief.strip(), (for_name or "").strip() or None, chat_id, message_id,
                     owner.current(), now, now, have))
    return cur.lastrowid


def plus(rid, why, for_name=None, chat_id=None, message_id=None, same=False, more=None, title=None):
    """同一件事又有人要：
    不另开一条，次数 +1、把这次的谁和原话接在「为什么」后面。第一次提的人留着，上线后 Odo 去告诉他。
    已经待验收的要说清是哪种：same 只是又有人要这个能力，状态不动；more 上线的不够、还要开发什么，退回待领。"""
    if not (why or "").strip():
        raise DevError("缺 --why：谁、北京时间、原话")
    r = get(rid)
    if r["status"] not in OPEN:
        raise DevError(f"#{rid} 已经{STATUS[r['status']]}，要再做就 dev add 新开一条")
    more, title = (more or "").strip(), (title or "").strip()
    if title and not more:
        raise DevError("--title 只跟 --more 一起用：上线的不够、要的内容变了才改标题")
    if title and _db().execute(f"SELECT 1 FROM dev_requests WHERE status IN {OPEN} AND system=? AND title=? AND id<>?",
                               (r["system"], title, rid)).fetchone():
        raise DevError(f"已经有一条开发需求叫「{title}」，换个标题")
    if r["status"] == "deployed" and not more and not same:
        raise DevError(f"没记：#{rid} 代码已上线、待验收，先分清是哪种再跑一次。"
                       "只是又有人要这个已经上线的能力，加 --same（照新能力直接替他办，别叫他等）；"
                       "上线的不够、还要开发，加 --more \"这次还要开发什么\"，会退回「待领」，标题对不上了再带 --title")
    if r["status"] == "deployed" and more:
        return _reopen(r, why.strip(), more, title, (for_name or "").strip(), (chat_id or "").strip(), message_id)
    if more:   # 还没上线，或者已经退回来了又补一段
        why = f"{why.strip()}\n这次还要：{more}"
    who = f"（{for_name.strip()}）" if (for_name or "").strip() else ""
    now = store.now()
    _db().execute("UPDATE dev_requests SET hits=COALESCE(hits,1)+1, why=?, updated_at=?, "
                  "for_name=COALESCE(for_name,?), chat_id=COALESCE(chat_id,?), source_message_id=COALESCE(source_message_id,?) WHERE id=?",
                  (f"{r['why']}\n又一次{who}：{why.strip()}", now, (for_name or "").strip() or None, chat_id, message_id, rid))
    if more and r["more"]:
        _db().execute("UPDATE dev_requests SET more=? WHERE id=?", (f"{r['more']}\n{more}", rid))
    if title:
        _db().execute("UPDATE dev_requests SET title=? WHERE id=?", (title, rid))
    _db().commit()
    return (r["hits"] or 1) + 1


def _reopen(r, why, more, title, for_name, chat_id, message_id):
    """上线的不够，退回待领。deployed_at 不动：开发速度按第一次能用算。
    提的人换成这次的（上线后要替他接着办），领的人、谁在做都清掉，哪个会话都能重新领；原来那个人要的已经能用，他的卡不动。"""
    if for_name and for_name != r["for_name"] and not chat_id:
        raise DevError("缺 --chat 他的会话：这次提的人换了，上线后要去找他")
    if chat_id and chat_id != r["chat_id"] and not for_name:
        raise DevError("缺 --for 谁提的：会话换了，上线后要知道去找谁")
    who = f"（{for_name}）" if for_name else ""
    now = store.now()
    chat = chat_id or r["chat_id"]
    asker = (for_name or r["for_name"], chat, message_id or (r["source_message_id"] if chat == r["chat_id"] else None))
    _db().execute("""UPDATE dev_requests SET status='pending', hits=COALESCE(hits,1)+1, why=?, more=?, title=?, reopened_at=?, updated_at=?,
                     sent_at=NULL, claimed_by=NULL, doer=NULL, for_name=?, chat_id=?, source_message_id=? WHERE id=?""",
                  (f"{r['why']}\n上线后又要{who}：{why}", more, title or r["title"], now, now, *asker, r["id"]))
    _db().commit()
    try:
        from . import devcard
        devcard.reopen(r["id"], chat_id or (r["chat_id"] if for_name else None))
    except Exception:  # noqa: BLE001  卡改不了不影响开发需求本身
        pass
    return (r["hits"] or 1) + 1


def reopened(r):
    """上线过、又退回来要接着开发的"""
    return bool(r["more"]) and r["status"] in ("pending", "claimed")


def _need_claim(r):
    """退回待领后没领就标上线：多半是上一轮的会话在补结果，或 Codex 在收上一轮的尾，会把新要的那段盖掉"""
    if reopened(r) and r["status"] == "pending":
        raise DevError(f"#{r['id']} 上线后又要开发：{r['more']}。这段还没人领，做的话先 dev claim {r['id']}，做完再标")


def reassign(rid, for_name, chat_id, message_id=None):
    """换提的人（主人 12-01）：登记的是引荐人，真正要用的另有其人，不换的话上线会去告诉引荐人。
    换人时会话、起因那条一起换，不留原来那个人的。"""
    if not (for_name or "").strip() or not (chat_id or "").strip():
        raise DevError("缺 --for 谁提的 / --chat 他的会话")
    r = get(rid)
    if r["status"] not in OPEN:
        raise DevError(f"#{rid} 已经{STATUS[r['status']]}，不用换人")
    _db().execute("UPDATE dev_requests SET for_name=?, chat_id=?, source_message_id=?, updated_at=? WHERE id=?",
                  (for_name.strip(), chat_id.strip(), message_id, store.now(), rid))
    _db().commit()


OWNER = OWNER_NAME   # 没写谁在做，就是主人这边


def set_doer(rid, name=None):
    """换人开发：这件改由别人做，进度卡、代回的说法跟着改，不提醒提的人。
    name 不给就是接回来、还是主人这边做。待领的一并记成已领：有人在做了，别的会话不用再领。
    原来说的多快是按我们这边的速度算的，换了人就不作数，清掉。返回改了哪几张卡"""
    name = " ".join((name or "").split())
    if name.lower() in ("主人", OWNER_NAME.lower()):
        name = ""
    r = get(rid)
    if r["status"] not in ("pending", "claimed"):
        raise DevError(f"#{rid} 已经{STATUS[r['status']]}，不用换人做")
    if (r["doer"] or "") == name:
        raise DevError(f"#{rid} 本来就是 {name or OWNER} 在做")
    now = store.now()
    take = bool(name) and r["status"] == "pending"
    c = _db()
    c.execute("UPDATE dev_requests SET doer=?, status=?, sent_at=?, updated_at=? WHERE id=?",
              (name or None, "claimed" if take else r["status"], now if take else r["sent_at"], now, rid))
    c.commit()
    from . import devcard
    return devcard.new_doer(rid)


# ---- 开发速度：告诉对方要不要等----
# 按最近真实的需求算，不写死。没做完的也算进去，只挑做完的算会偏快；做好 = 上线待验收或直接收尾。
SPEED_WINDOW = 60 * 86400
SPEED_LAST = 20
SPEED_MIN = 5
SPEED_STEPS = ((3600, "一小时内"), (3 * 3600, "两三个小时"), (86400, "一天内"))


def speed(now=None):
    """同事提的需求，一半以上在多久内做好；样本不够或没到一半返回 None"""
    now = now or store.now()
    rows = _db().execute("""SELECT created_at, COALESCE(deployed_at, CASE WHEN status='done' THEN closed_at END) AS ready
                            FROM dev_requests WHERE status<>'dropped' AND doer IS NULL AND for_name IS NOT NULL AND created_at>=?
                            ORDER BY id DESC LIMIT ?""", (now - SPEED_WINDOW, SPEED_LAST)).fetchall()
    for secs, label in SPEED_STEPS:
        # 还没做完、也没等够这么久的不知道结果，不算
        known = [r for r in rows if r["ready"] or now - r["created_at"] > secs]
        ok = sum(1 for r in known if r["ready"] and r["ready"] - r["created_at"] <= secs)
        if len(known) >= SPEED_MIN and ok * 2 > len(known):
            return {"label": label, "ok": ok, "total": len(known)}
    return None


def speed_note(now=None):
    """dev add / plus 返回里给 Codex 的那句"""
    from . import workhours
    now = now or store.now()
    s = speed(now)
    tail = (f"登记完就回他（手册「要开发才能解决的」第 3 条）；带了 --chat 的，照下一行发开发进度卡。"
            "没带 --chat 的照常说：已经交给{OWNER_NAME}开发，做好你来告诉他，不急就等一等，急的话先自己怎么做")
    if not s:
        return f"开发速度：不说多久。{tail}"
    if not workhours.in_work_hours(datetime.datetime.fromtimestamp(now, BJ)):
        return f"开发速度：现在不是上班时间，说下个工作日再看，不说多久。{tail}"
    return (f"开发速度：一般{s['label']}就能做好（最近 {s['total']} 件里 {s['ok']} 件）；"
            f"要等外部平台、等授权、等别人定规则的不说多久。{tail}")


def _where(system):
    """代码和手册在哪：主人常在机器人自己的仓库开会话接别的系统的需求，不给路径就只看得到手边这个仓库。
    在服务端生成，路径照 systems.json 原样写（~ 是主人那台电脑的）。副本型系统给源仓库，不给只读副本"""
    from . import systems
    s = systems.get(system) or {}
    repo = s.get("source") or s.get("repo")
    if not repo:
        return ""
    out = f"代码在 `{repo}`" + (f"（主线 `{s['branch']}`，先确认看的是主线最新）" if s.get("branch") else "")
    return out + (f"，先读它的 AGENTS.md、README.md、`{s['handbook']}` 和同目录的工具说明" if s.get("handbook") else "，先读它的 AGENTS.md、README.md")


def prompt(r):
    """「复制给 Claude」的内容：主人贴进他的 Claude 会话"""
    lines = [f"【Odo 转来的开发需求 #{r['id']} · {_label(r['system'])}】{r['title']}", "",
             "为什么要做" + (f"（{r['hits']} 次有人要）" if (r["hits"] or 1) > 1 else "") + f"：{r['why']}"]
    if r["for_name"]:
        lines.append(f"谁提的：{r['for_name']}")
    if r["doer"]:
        lines.append(f"现在是 {r['doer']} 在做，不是我们写代码。要接回来自己做，先跑 `python3 -m odo dev doer {r['id']} --back`。")
    if reopened(r):
        lines += ["", "上线后又要的，这次只补这段：", r["more"], "", "已经上线的，别重做：", r["result"] or "（没写）",
                  "", "最早登记时的说明（跟上面这次要的不一样，以这次的为准）：", r["brief"], ""]
    else:
        lines += ["", "说明：", r["brief"], ""]
    if r["have"]:
        lines += ["现在有什么（Odo 登记时查的，可能没查全）：", r["have"], ""]
    where = _where(r["system"])
    lines += [
              # 一件事只让一个会话做：排查的会话顺手改了、另一个会话又接了这段模板，就做了两遍
              f"第一步跑 `python3 -m odo dev claim {r['id']}`：平台上点过「领了」不算撞车，它会归到这个会话；"
              "报「另一个会话已领」「待验收」「已上线」才是别的会话在做或做完了，停下告诉我，不要再做一遍。",
              # 小改也挤在主目录，几个会话互相盖暂存区、把别人半成品带上线
              f"要改机器人自己仓库的代码（odo/、agents/、tests/）：先开一个隔离的 git worktree（分支 dev-{r['id']}），"
              "在里面改、测、提交，做完合回 main 再发版；只改 codex/ 手册、考题、文档的照常在主目录改。别的仓库照它自己的 AGENTS.md。",
              (where or "先读仓库的 AGENTS.md") + "，再沿这件事现有的链路把代码读完，把情况查清楚。",
              # 先看现在有什么：只看到缺一个接口就建议新加，其实别处早有同样的功能
              "然后用几句话跟我讲方案，固定三段，等我确认了再动代码：",
              "1. 现在有什么：已有的功能、接口、规则，写到文件或页面；说明里写「没有」的自己再核一遍。",
              "2. 为什么没覆盖到这次。",
              "3. 补哪一段：改哪里、影响谁、要不要迁移或发版。现有的能用就直接用，不另写一套；不用开发的直接说不用。",
              f"做完上线后跑 `python3 -m odo dev done {r['id']} --result \"上线了什么、提交号\" --answer \"提的人那件事的结论，带查到的数据\" "
              "--cut \"没做的，没有写无\" --pending \"等谁定的、没核实的，没有写无\"`，Odo 会去告诉提的人；还差一张真单验收的，把 done 换成 deployed。"
              "范围缩小、有事等我定，都写进这几项：Codex 看不到你这个会话。"]
    return "\n".join(lines)


PLATFORM = "platform"   # 平台「开发」栏点的「领了」


def _is_session(by):
    return bool(by) and by != PLATFORM and owner.valid(by)


def claim(rid, by=None):
    """领了：只记已领，Codex 照常回提的人（主人 11-27：需求被领走后提的人接着问，开发会话顾不上回，就没人理了）。
    开发中暂停 Codex 回他的那条路已经删了。
    by：谁领的。平台按钮传 PLATFORM，命令行传会话 ID（owner.current()）。
    主人常在平台点了「领了」再把说明贴进会话，会话第一步 claim 时不能当成撞车：
    平台领的、没记是谁领的，会话再 claim 就归这个会话；同一个会话再领也算它的；别的会话领的才报撞车。
    返回 new（刚领）/ took（从平台接过来）/ mine（本来就是这个会话领的）"""
    r = get(rid)
    now = store.now()
    if r["status"] == "pending":
        _db().execute("UPDATE dev_requests SET status='claimed', sent_at=?, updated_at=?, claimed_by=? WHERE id=?",
                      (now, now, by or None, rid))
        _db().commit()
        _refresh(rid)
        return "new"
    held = r["claimed_by"] if "claimed_by" in r.keys() else None
    if r["status"] == "claimed" and r["doer"] and not (_is_session(by) and held == by):
        raise DevError(f"#{rid} 现在是 {r['doer']} 在做，不用领；要接回来自己做先 dev doer {rid} --back")
    if r["status"] == "claimed" and _is_session(by):
        if held == by:
            return "mine"
        if not _is_session(held):
            _db().execute("UPDATE dev_requests SET claimed_by=?, updated_at=? WHERE id=?", (by, now, rid))
            _db().commit()
            return "took"
    if r["status"] == "claimed" and _is_session(held):
        raise DevError(f"#{rid} 另一个会话已领（{held}，{bj(r['sent_at'])} 领的）")
    raise DevError(f"#{rid} {STATUS.get(r['status'], r['status'])}")


def _refresh(rid):
    """开发进度卡跟着改（devcard）。卡改不了不影响开发需求本身"""
    try:
        from . import devcard
        devcard.refresh(rid)
    except Exception:  # noqa: BLE001
        pass


def _others(r):
    """plus 里记过的、不是第一个提的人：答应过「做好告诉你」的也要有交代"""
    seen = re.findall(r"^又一次（(.+)）：", r["why"] or "", re.M)
    return [n for n in dict.fromkeys(seen) if n != r["for_name"]]


def _others_note(r):
    names = _others(r)
    return f"\n后来也要过这件的：{'、'.join(names)}。之前说过做好告诉他们的，也各说一声（先对人找到单聊）。" if names else ""


NO_REASON = "主人说不做"


def _text_arg(a, name):
    v = getattr(a, name, None)
    return v if isinstance(v, str) and v.strip() else None


def drop(rid, reason, told=False, instead=None):
    """不做了：有提的人就转交 Codex 去告诉他（主人 12-01：登记时答应了「做好告诉你」，不做也要有个交代，别让人一直等）。
    told：不用去说（测试、重复、已经告诉过）。提的是主人本人不转交。
    instead：他这件事接下来怎么办（对方看得懂的一句），写在开发卡那一行「不用开发」下面（卡上只写「不做了」，会读成他要的东西被拒了）。
    返回转交的在办 id 或 None"""
    r = get(rid)
    if r["status"] not in OPEN:
        raise DevError(f"#{rid} 已经{STATUS[r['status']]}")
    now = store.now()
    again = reopened(r)
    result = reason.strip() + (f"\n不做的是上线后又要的这段：{r['more']}\n之前上线的照常能用：{r['result'] or ''}" if again else "")
    _db().execute("UPDATE dev_requests SET status='dropped', result=?, closed_at=?, updated_at=? WHERE id=?", (result, now, now, rid))
    _db().commit()
    if instead and instead.strip():
        from . import devcard
        devcard.set_instead(rid, instead, refresh_now=False)
    _refresh(rid)
    if told or not (r["for_name"] and r["chat_id"]) or r["chat_id"] == os.environ.get("FEISHU_OWNER_CHAT_ID"):
        return None
    from . import todos
    why = f"没写原因，别替{OWNER_NAME}编" if reason.strip() == NO_REASON else reason.strip()
    text = ((f"开发需求 #{rid}「{r['title']}」之前上线的照常能用，不做的只是后来又要的这段：{r['more']}\n别说成整件都不做了。原因" if again else
             f"开发需求 #{rid}「{r['title']}」{'' if r['doer'] else OWNER_NAME}定了不做。原因")
            + f"（内部写法，要说就换成人话，成本、内部机制不说）：{why}\n"
            "先翻你和他的对话：没跟他说过在开发、没答应过做好告诉他，或者原因里写了不用告诉他，就不发，直接 todo done 写明。\n"
            f"说过的，一条说完：这个{'' if r['doer'] else OWNER_NAME}看过，暂时不开发了，不用再等；他这件事现在怎么办（已经有别的办法、你能直接办的就替他办，不行再教他自己怎么做）。"
            "不说以后会做。"
            + (f"\n开发卡上这一行已经改成「不用开发」，下面写着：{' '.join(instead.split())}。跟卡上说的一致，别说两样。" if instead and instead.strip() else "")
            + _others_note(r))
    try:
        return todos.handoff(r["for_name"], f"「{r['title']}」" + ("后来补的那段不开发了，不用等" if again else "不开发了，不用等"), text,
                             to=r["chat_id"], message_id=r["source_message_id"], system=r["system"])[0]
    except todos.TodoError:
        return None


ANSWER_MIN = 10
_NONE = ("无", "没有")
_OPEN_END = re.compile(r"另外定|另外处理|另行处理|以后再说|回头再说|待定|还没定|没核实|未核实")   # 只收明说没收尾的，「等她点确认」这种正常流程不算


def handover(r, result, answer=None, cut=None, pending=None):
    """标「待验收 / 已上线」时交给 Codex 的话：先写提的人那件事的结论，再写没做的、没定的，最后才是上线了什么。
    开发会话查完了他问的事，--result 却只写新上的功能；范围缩过、有事等主人定，也只在开发会话里说过，
    Codex 看不到，就会去追问对方、答应重新查一遍。
    Codex 自己走通真单收尾、没有提的人的，不用写。"""
    if not (result or "").strip():
        raise DevError("缺 --result：上线了什么、提交号、验收标准")
    answer, cut, pending = ((x or "").strip() for x in (answer, cut, pending))
    if not (answer or cut or pending) and (owner.current() == "codex" or not (r["for_name"] and r["chat_id"])):
        return result.strip()
    lack = []
    if len(answer) < ANSWER_MIN:
        lack.append(f"--answer 提的人（{r['for_name'] or '在等的人'}）那件事的结论：以他最后一次说的为准，直接答他问的，带上已经查到的数据；不是写上线了什么")
    if not cut:
        lack.append("--cut 需求里哪些没做（范围缩小过的都写）；全做了写「无」")
    if not pending:
        lack.append("--pending 还等谁定的、还没核实的，以及他问起怎么答；没有写「无」")
    if lack:
        raise DevError("交给 Codex 前要写全，缺的它只能自己猜、重新查或回头追问对方：\n" + "\n".join(lack))
    m = _OPEN_END.search(f"{result}\n{answer}")
    if m and pending in _NONE:
        raise DevError(f"--answer / --result 里写了「{m.group(0)}」，--pending 却写「无」：把这件写进 --pending，说清等谁、他问起怎么答；不是没定的就换个说法")
    return (f"他这件事的结论：{answer}\n没做的：{cut}\n还没定、没核实的：{pending}\n上线了什么：{result.strip()}")


def deployed(rid, result):
    """功能已上线、等 Codex 用真单验收闭环（主人 11-30：和仍在写代码的「已领」区分开，避免看板看起来一直没开发完）。
    马上转交 Codex 接着办，走通真单后由它跑 dev done --told 收尾。
    返回转交的在办 id（没建就是 None）。"""
    if not (result or "").strip():
        raise DevError("缺 --result：上线了什么、提交号、验收标准")
    r = get(rid)
    if r["status"] not in ("pending", "claimed", "deployed"):
        raise DevError(f"#{rid} 已经{STATUS[r['status']]}")
    _need_claim(r)
    now = store.now()
    _db().execute("UPDATE dev_requests SET status='deployed', more=NULL, result=?, updated_at=?, deployed_at=COALESCE(deployed_at,?) WHERE id=?",
                  (result.strip(), now, now, rid))
    _db().commit()
    _refresh(rid)
    return None if r["status"] == "deployed" else _wake(r, result.strip(), now)


def _handed_over(t, rid, pat):
    """这件转交说的是不是这条需求。标题写了需求编号的按标题认：别的需求的交接正文里顺带提到这条的编号，
    不能当成这条已经转交过。标题没写编号的（开发会话手写的）才看正文。并进来的每一条各看各的标题"""
    import re
    from . import todos
    parts = [[t["title"], ""]]
    for x in t.get("logs") or []:
        if x["text"].startswith(todos.MERGED_PREFIX):
            title, _, body = x["text"][len(todos.MERGED_PREFIX):].partition("\n")
            parts.append([title, body])
        else:
            parts[0][1] += "\n" + x["text"]
    for title, body in parts:
        named = re.findall(r"(?:需求|开发)\s*#(\d+)", title)
        if str(rid) in named if named else pat.search(f"{title}\n{body}"):
            return True
    return False


def _related_todos(r, now):
    """这条需求卡住的那几件在办：提的人那个会话里，起因是同一条消息，或者写着这条需求的编号。
    转交只认写着编号的（同一条消息可能起因于别的事）；刚闭环的转交也算：开发会话先转交、Codex 已经办了，再标已上线，别来第二遍。
    需求没登记提的人和会话（Codex 在群里替人登记时常漏），就不限会话、只认写着编号的（不然上线时叫不醒在等它的在办）
    挂满 7 天自动清掉的也算：等开发的在办没交付就被清掉，上线时要有在办可叫醒。只认写着编号的"""
    import re
    from . import todos
    pat = re.compile(rf"(?:需求|开发|dev \w+)\s*#?{r['id']}(?!\d)")
    out = []
    for t in todos.listing(include_closed=True, with_logs=True, limit=1000):
        handoff = t["title"].startswith(todos.HANDOFF_PREFIX)
        recent = handoff and t["status"] == "done" and (t["closed_at"] or 0) > now - 1800 and _this_round(r, t)
        expired = not handoff and not t["parent_id"] and t["status"] == "dropped" and (t["result"] or "").startswith(todos.EXPIRE_TAG)
        if (r["chat_id"] and t["chat_id"] != r["chat_id"]) or not (t["status"] == "open" or recent or expired):
            continue
        if handoff:
            if _handed_over(t, r["id"], pat):
                out.append(t)
            continue
        texts = [t["title"], t["waiting_on"] or "", *(x["text"] for x in t.get("logs") or [])]
        same = not expired and r["chat_id"] and r["source_message_id"] and t["source_message_id"] == r["source_message_id"]
        if same or any(pat.search(x) for x in texts):
            out.append(t)
    return out


def _this_round(r, t):
    """上线后退回来又做的：退回之前的转交说的是上一轮，不算这一轮已经转交过"""
    return (t["created_at"] or 0) >= (r["reopened_at"] or 0)


def _revive(r, ts, now):
    """因为满 7 天被自动清掉的，这条需求好了就放回在办：编号、历史接着用"""
    from . import todos
    for t in ts:
        if t["status"] == "dropped":
            try:
                todos.reopen(t["id"], f"在等的开发需求 #{r['id']} 好了，之前挂满 7 天自动清掉的，放回来接着办", now + 86400)
            except todos.TodoError:
                pass   # 同时被别人放回来了


HANDOVER_RULE = ("「他这件事的结论」开发会话已经查完，直接照它答他：不重新查，不为它回头问他。「没做的」别说成做了，他还要就照手册登记；"
                 "「还没定、没核实的」不替谁答应，也别当成事实说。\n")


def _wake(r, result, now, closed=False):
    """标了已上线就叫醒提的人那件事（主人 12-01：功能下午就能用了，等它的那件在办还排在明早，
    全靠开发会话记得再转交一次）。走转交通道，Codex 马上接着替他办。
    需求没登记提的人：按写着编号的在办，照那件在办的人和会话转交（closed：需求已经 done，不用再 dev done）。"""
    from . import owner, todos
    if owner.current() == "codex":   # Codex 自己标的，它正在办
        return None
    related = _related_todos(r, now)
    if r["for_name"] and r["chat_id"]:
        groups = [(r["for_name"], r["chat_id"], r["source_message_id"], related)]
    else:   # 一件在办一个会话，按在办里记的人去转交
        by_chat = {}
        for t in related:
            if t["for_name"] and t["chat_id"]:
                by_chat.setdefault(t["chat_id"], []).append(t)
        groups = [(ts[0]["for_name"], c, ts[0]["source_message_id"], ts) for c, ts in by_chat.items()]
    first = None
    for name, chat, msg, ts in groups:
        if any(t["title"].startswith(todos.HANDOFF_PREFIX) and _this_round(r, t) for t in ts):
            continue   # 开发会话已经为它转交过：不再来一遍
        ids = [t["id"] for t in ts]
        if not ids and not (r["for_name"] and r["chat_id"]):
            continue
        text = (f"开发需求 #{r['id']}「{r['title']}」已上线：{result}\n"
                + (f"这次补的是上线后又要的：{r['more']}\n" if r["more"] else "")
                + f"为什么要做：{r['why'] or ''}\n"
                + (HANDOVER_RULE if "他这件事的结论：" in result else "")
                + "他当时那件事还没办，就现在用新能力接着替他办，要他点确认的直接发卡片，他不用再说一遍；先看他是不是已经自己办完了。"
                "答应过做好告诉他的，跟办的这件事合成一条说。没有现成的事要办、也没答应过要告诉他，就不发，todo drop。"
                + ("需求已经 done 了，不用再 dev done。" if closed else f"正式环境用真单走通、读回一致后 dev done {r['id']} --told。")
                + (f"\n卡在这里的在办：{'、'.join('#%s' % i for i in ids)}，这轮接着办的就是它，别按两件事各发一遍；办完一起 done，还要跟的写下次时间。" if ids else ""))
        try:
            # 标题带上这次补的内容：跟上一轮的同名，会并进上一轮那件，陪它等到它的下次时间
            what = f" 补的「{r['more'].splitlines()[0][:24]}」" if r["more"] else " "
            tid = todos.handoff(name, f"开发需求 #{r['id']}{what}能办了，接着替他办", text, to=chat,
                                message_id=msg, system=r["system"])[0]
        except todos.TodoError:
            continue
        _revive(r, ts, now)
        for i in ids:
            if i == tid:   # 上一轮的转交还没发，这次并进了它
                continue
            todos.note(i, f"【以这条为准】开发需求 #{r['id']} 已上线，转交 #{tid} 那一轮马上接着办这件")
        first = first or tid
    return first


def done(rid, result, told=False):
    """上线了：记结果；有提的人就转交 Codex 去告诉他（攒一会儿，和同一个人的别的转交一起说）。

    told：已经告诉过提的人，只收尾、不再转交。真单由 Codex 走通的需求，
    它办完那单时多半已经跟人说过了，再转交就说两遍。"""
    r = get(rid)
    if r["status"] not in OPEN:
        raise DevError(f"#{rid} 已经{STATUS[r['status']]}")
    _need_claim(r)
    now = store.now()
    _db().execute("UPDATE dev_requests SET status='done', more=NULL, result=?, closed_at=?, updated_at=? WHERE id=?", (result.strip(), now, now, rid))
    _db().commit()
    _refresh(rid)
    if r["for_name"] and r["chat_id"] and not told:
        from . import owner, todos
        by = "Codex 走通真单、读回无误" if owner.current() == "codex" else f"{r['doer']} 做完了" if r["doer"] else f"{OWNER_NAME}的 Claude 做完了"
        try:
            # 走转交：同一个人还有别的转交没发，就攒在一起、一条说完（别半小时里连发好几条）
            cleared = [t for t in _related_todos(r, now) if t["status"] == "dropped"]
            back = (f"\n当时没交付、挂满 7 天自动清掉的在办：{'、'.join('#%s' % t['id'] for t in cleared)}，已经放回来了。"
                    "先看他是不是已经自己办完，没办完就这轮接着替他办，和上线这件合成一条说。") if cleared else ""
            rule = "\n" + HANDOVER_RULE.strip() if "他这件事的结论：" in result else ""
            tid = todos.handoff(r["for_name"], f"开发需求 #{rid}「{r['title']}」改好了", f"{by}：{result.strip()}{rule}{_others_note(r)}{back}",
                                to=r["chat_id"], message_id=r["source_message_id"], system=r["system"])[0]
            _revive(r, cleared, now)
            return tid
        except todos.TodoError:
            return None
    if not (r["for_name"] and r["chat_id"]) and not told and r["status"] != "deployed":
        return _wake(r, result.strip(), now, closed=True)   # 没登记提的人：叫醒写着这条编号的在办
    return None


def _idle_days(r, now=None):
    """已领的几天没更新：领用、又有人要、补进展都算更新；不是已领的为 0"""
    if r["status"] != "claimed":
        return 0
    return max(0, ((now or store.now()) - (r["updated_at"] or r["created_at"])) // 86400)


def _row(r, labels=None):
    from . import devcard
    d = dict(r)
    d.pop("paused", None)   # 旧列：开发中暂停 Codex 回提的人，已经删了
    d.update(status_label=STATUS.get(r["status"], r["status"]), system_label=_label(r["system"]), prompt=prompt(r),
             created_bj=bj(r["created_at"]), claimed_bj=bj(r["sent_at"]), closed_bj=bj(r["closed_at"]),
             card_label=(devcard.labels() if labels is None else labels).get(r["id"], ""), idle_days=_idle_days(r))
    return d


def listing(include_closed=False, limit=200):
    q = "SELECT * FROM dev_requests" + ("" if include_closed else f" WHERE status IN {OPEN}")
    q += " ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'deployed' THEN 1 WHEN 'claimed' THEN 2 ELSE 3 END, id DESC LIMIT ?"
    from . import devcard
    labels = devcard.labels()
    return [_row(r, labels) for r in _db().execute(q, (limit,)).fetchall()]


def main(a):
    c = a.dev_cmd
    if c == "add":
        rid = add(a.system, a.title, a.why, a.brief, a.for_name, a.chat, a.message, have=getattr(a, "have", None))
        from . import devcard
        tail = f"\n{devcard.hint(a.chat, rid)}".replace("<id>", str(rid)) if a.chat else ""
        return f"已登记开发需求 #{rid}，放在会话平台「开发」栏等{OWNER_NAME}领\n{speed_note()}{tail}"
    if c == "plus":
        was = get(a.id)["status"]
        n = plus(a.id, a.why, a.for_name, a.chat, a.message, same=bool(getattr(a, "same", False)),
                 more=_text_arg(a, "more"), title=_text_arg(a, "title"))
        msg = f"#{a.id} 又记了一次，现在 {n} 次有人要"
        if was == "deployed" and _text_arg(a, "more"):
            msg = f"#{a.id} 退回「待领」，开发栏上写着这次要的内容；现在 {n} 次有人要"
        st = get(a.id)["status"]
        if st == "deployed":
            return msg + "\n代码已上线、待验收：照新能力直接替他办，别叫他等"
        from . import devcard
        tail = f"\n{devcard.hint(a.chat, a.id)}".replace("<id>", str(a.id)) if a.chat else ""
        if a.chat and a.chat != get(a.id)["chat_id"]:   # 登记的是别人：不带 --chat 就发到先提的那位那里去了
            tail = (tail.replace(f"dev card {a.id}", f"dev card {a.id} --chat {a.chat}")
                    + "。这件是别人先登记的，--chat 一定带上，不然发到先提的那位那里"
                    + (f"；要引用他那条就加 --reply-to {a.message}" if a.message else ""))
        doer = get(a.id)["doer"]
        if doer:
            return f"{msg}（{STATUS[st]}）\n这件现在是 {doer} 在做：不说多久，下面写的{OWNER_NAME}都换成 {doer}{tail}"
        return f"{msg}（{STATUS[st]}）\n{speed_note()}{tail}"
    if c == "doer":
        cards = set_doer(a.id, None if a.back else a.to)
        return (f"#{a.id} 记为 {get(a.id)['doer'] or OWNER} 在做"
                + (f"，开发卡跟着改了 {', '.join(cards)}（不提醒对方）" if cards else "；没有改到开发卡"))
    if c == "reassign":
        reassign(a.id, a.for_name, a.chat, a.message)
        return f"#{a.id} 提的人改成 {a.for_name}"
    if c == "list":
        from . import devcard
        rows = [{k: v for k, v in r.items() if k != "prompt"} for r in listing(a.all)]
        for r in rows:
            if devcard.missing(r):
                r["card"] = "还没给提的人发进度卡：回他时先 dev show 这件看怎么发"
        return json.dumps(rows, ensure_ascii=False, indent=1)
    if c == "show":
        from . import devcard
        d = _row(get(a.id))
        if devcard.missing(d):
            d["card"] = ("还没给提的人发过进度卡（登记的会话没发）。"
                         + devcard.hint(d["chat_id"]).replace("<id>", str(a.id)))
        return json.dumps(d, ensure_ascii=False, indent=1)
    if c == "claim":
        got = claim(a.id, owner.current())
        other = f"。不是我们写代码、交给别人做的，跑 dev doer {a.id} --to 名字，他的开发卡跟着改"
        return {"new": f"#{a.id} 记为已领{other}",
                "took": f"#{a.id} 平台上先点了「领了」，记为这个会话领的，接着做{other}",
                "mine": f"#{a.id} 这个会话已经领过了，接着做"}[got]
    if c == "drop":
        instead = _text_arg(a, "instead")
        tid = drop(a.id, a.reason, told=bool(getattr(a, "told", False)), instead=instead)
        from . import devcard
        hint = ""
        if devcard.on_card(a.id) and not (instead or "").strip():
            hint = (f"。这件在他的开发卡上，卡上只显示「不用开发」，容易读成被拒：补一句他这件事接下来怎么办，"
                    f"dev card {a.id} --instead \"…\"（例如「老周直接在后台给你开，开好告诉你」）")
        return f"#{a.id} 不做了" + (f"，在办 #{tid} 让 Odo 去告诉提的人" if tid else "") + hint
    if c == "deployed":
        tid = deployed(a.id, handover(get(a.id), a.result, _text_arg(a, "answer"), _text_arg(a, "cut"), _text_arg(a, "pending")))
        return (f"#{a.id} 已标为「待验收」（代码已上线，等 Codex 走通真单后 dev done --told 收尾）"
                + (f"，已转交 Codex 马上接着替他办（在办 #{tid}）；不用另外 handoff，怎么办要补充就 todo note {tid}" if tid else ""))
    if c == "done":
        told = bool(getattr(a, "told", False))
        rest = _others_note(get(a.id)) if told else ""
        tid = done(a.id, a.result if told else handover(get(a.id), a.result, _text_arg(a, "answer"), _text_arg(a, "cut"), _text_arg(a, "pending")), told=told)
        return f"#{a.id} 已上线" + (f"，在办 #{tid} 让 Odo 去告诉提的人" if tid else "") + rest
    if c == "card":
        from . import devcard
        r = get(a.id)
        chat = a.chat or r["chat_id"]
        if not chat:
            raise DevError(f"#{a.id} 没记会话，加 --chat")
        given = _text_arg(a, "chat")
        if _text_arg(a, "instead"):
            if r["status"] != "dropped" or not devcard.on_card(a.id, given):
                raise DevError(f"#{a.id} --instead 只给已经不做、在{'这个会话的' if given else ''}开发卡上的那一行用")
            return f"#{a.id} 卡上「不用开发」下面补了接下来怎么办，改了原卡 {', '.join(devcard.set_instead(a.id, a.instead, chat_id=given)) or '（没改成）'}（不提醒对方）"
        if a.tip and not given and not _text_arg(a, "label"):   # 只补临时办法、没说给谁
            held = devcard.held(a.id)
            if len(held) > 1:
                raise DevError(f"#{a.id} 在 {len(held)} 个会话的卡上，--tip 是跟其中一个人说的，加 --chat 写明补给谁："
                               + "；".join(f"{k}「{v}」" for k, v in held.items()))
            chat = next(iter(held), chat)
        # 只看要发给的这个会话：同一件别人先有卡的，照常给他另发一张，不去改别人那张
        if a.tip and not (_text_arg(a, "label") and reopened(r)) and devcard.on_card(a.id, chat):
            return f"#{a.id} 已经在卡上，补了急的话怎么做，改了原卡 {', '.join(devcard.set_tip(a.id, a.tip, chat)) or '（没改成）'}（不提醒对方）"
        try:
            mid, new = devcard.attach(a.id, chat, a.label, reply_to=a.reply_to or (r["source_message_id"] if r["chat_id"] == chat else None),
                                      eta=None if a.no_eta else "auto", tip=a.tip)
        except ValueError as e:
            raise DevError(str(e))
        return f"#{a.id} " + (f"发了开发进度卡 {mid}" if new else f"加进了原来的开发进度卡 {mid}（改原卡，不提醒对方）")
    raise DevError(f"不认识的子命令 {c}")
