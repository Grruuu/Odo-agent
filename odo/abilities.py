"""能力（主人 11-25）：Odo 会什么，一样一条，人来定收不收录。

主人要在管理命令看清 Odo 全局会什么、每个系统（CRM / OMS）下多会什么、和人聊天时又学会了什么；
收不收录由人判断，像「开发」栏领需求一样：

  - 开发会话（Claude / Codex）做好的能力：`ability add` 直接记成「已收录」；
  - Codex 在聊天里摸出一套可复用的办法：`ability propose` 记成「待确认」，不私聊主人，只放平台；
  - 主人在平台「能力」栏点「收录」「不收录」；已收录的可以「取消收录」，取消 / 不收录的可以「恢复收录」；
  - 已收录的能力，被人纠正、学到新东西：`ability improve` 记一条优化（原话 + 谁 + 北京时间），平台上能看到。

个人能力（--scope person --person 谁）：某个人自己的习惯和要求，放「个人能力」一块，由他本人确认（Codex 当面问，
他说对再 accept）；不写成公共技能，只在回他时附进提示。用一段时间，Codex 每周复看觉得别人也用得上就 `ability hint`，
主人在平台点「转公共」（`ability promote`）。

已收录的能力由 Mac 上的代回进程写成 Codex 技能（Odo 仓库 `.agents/skills/odo-<slug>/SKILL.md`，见 export_local），
Codex 会话自动认得；待确认、不收录、取消收录的不写，Codex 就用不上。

    python3 -m odo ability add --slug weekly-report --title "周报汇总" --scope crm --source dev \\
        --summary "一句话：会做什么" --body-file 怎么用.md --commands "erp-orders,bitable-update" --flows "crm.sample_%"
    python3 -m odo ability propose --slug brief-outline --title "拍摄 brief 先对大纲" --scope crm \\
        --summary "…" --body-file 草稿.md --why "小禾 11-25 10:43：「等我们确认完具体细节之后再开始输出完整的最终版」" \\
        --for "小禾" --chat oc_… --message om_…
    python3 -m odo ability improve 3 --text "以后先查「本周」视图" --quote "主人 11-25 18:43：可以呀，就优先看这个视图"
    python3 -m odo ability edit 3 --summary … --body-file …
    python3 -m odo ability accept|reject|retire|restore 3 [--note …]
    python3 -m odo ability list [--all] [--scope crm]
    python3 -m odo ability show 3
    python3 -m odo ability seed          # 把自带的通用能力（odo/seeds/abilities/）收进来，`doctor --fix` 会顺手跑

存在服务端的会话库里（命令自动转过去）。
"""
import datetime
import hashlib
import json
import os
import re
import shutil

from . import owner, store
from . import botconfig

STATUS = {"candidate": "待确认", "active": "已收录", "rejected": "不收录", "retired": "已取消收录"}
SOURCES = {"dev": "开发的", "handbook": "手册规则", "learned": "会话里学到的", "job": "定时任务", "builtin": "自带的"}
SCOPES_FIXED = {"global": "全局", "person": "个人"}  # 「主人助理」分组 12-02 并进全局
PROMOTE_TO = ("global",)  # 加上已登记的系统；个人能力转公共只能转到这些
LOG_KINDS = {"add": "建档", "propose": "提议", "accept": "收录", "reject": "不收录", "retire": "取消收录",
             "restore": "恢复收录", "improve": "优化", "edit": "改写", "promote": "转公共", "hint": "建议转公共", "unhint": "不转公共", "seed": "自带的版本"}
BJ = datetime.timezone(datetime.timedelta(hours=8))
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


class AbilityError(ValueError):
    pass


def _ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS abilities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT UNIQUE, title TEXT, summary TEXT, scope TEXT, source TEXT, body TEXT,
        commands TEXT, flows TEXT, files TEXT,
        status TEXT, why TEXT, proposed_by TEXT, for_name TEXT, chat_id TEXT, source_message_id TEXT,
        decided_at INTEGER, decided_note TEXT, created_at INTEGER, updated_at INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS ability_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ability_id INTEGER, at INTEGER, by_owner TEXT,
        kind TEXT, text TEXT, quote TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_ability_logs ON ability_logs(ability_id, at)")
    # 个人能力（主人 11-25）：某个人自己的习惯和要求，单独一块，由本人确认；用一段时间再看要不要转公共
    have = {r[1] for r in c.execute("PRAGMA table_info(abilities)")}
    for col in ("person_open_id", "person_name", "promote_scope", "promote_why"):
        if col not in have:
            c.execute(f"ALTER TABLE abilities ADD COLUMN {col} TEXT")


def _db():
    c = store.db()
    _ensure(c)
    return c


def bj(ts):
    return datetime.datetime.fromtimestamp(ts, BJ).strftime("%m-%d %H:%M") if ts else ""


def scope_label(scope):
    if scope in SCOPES_FIXED:
        return SCOPES_FIXED[scope]
    from . import systems
    return (systems.get(scope) or {}).get("label") or (scope or "").upper()


def _check_scope(scope, person_name=None):
    from . import systems
    if scope == "person" and not (person_name or "").strip():
        raise AbilityError("个人能力要写 --person 是谁的（如 小禾），最好再带 --person-open-id")
    if scope in SCOPES_FIXED or systems.get(scope):
        return scope
    raise AbilityError(f"--scope 只能是 global / person 或已登记的系统（{', '.join(systems.all_systems())}），不是 {scope}")


def _check_public(scope):
    from . import systems
    if scope in PROMOTE_TO or systems.get(scope):
        return scope
    raise AbilityError(f"转公共只能转到 global 或已登记的系统（{', '.join(systems.all_systems())}），不是 {scope}")


def _need(**kw):
    miss = [k for k, v in kw.items() if not (v or "").strip()]
    if miss:
        raise AbilityError("这几项要写清楚：" + "、".join(miss))


def _log(c, aid, kind, text, quote=None):
    c.execute("INSERT INTO ability_logs (ability_id, at, by_owner, kind, text, quote) VALUES (?,?,?,?,?,?)",
              (aid, store.now(), owner.current(), kind, (text or "").strip(), (quote or "").strip() or None))


def get(key):
    c = _db()
    r = c.execute("SELECT * FROM abilities WHERE id=? OR slug=?", (key if str(key).isdigit() else -1, str(key))).fetchone()
    if not r:
        raise AbilityError(f"没有能力 {key}")
    return r


def _create(status, slug, title, summary, scope, source, body, commands=None, flows=None, files=None,
            why=None, for_name=None, chat_id=None, message_id=None, note=None, person_name=None, person_open_id=None):
    _need(**{"--slug": slug, "--title 叫什么": title, "--summary 一句话说会做什么": summary, "--scope 范围": scope,
             "--body 怎么用": body})
    slug = slug.strip().lower()
    if not SLUG_RE.match(slug):
        raise AbilityError("--slug 用小写英文、数字和短横线，2–41 个字符，例如 sample-ship")
    if source not in SOURCES:
        raise AbilityError(f"--source 只能是 {' / '.join(SOURCES)}")
    _check_scope(scope, person_name)
    if scope != "person":
        person_name = person_open_id = None
    now = store.now()
    c = _db()
    with store.tx() as c:
        _ensure(c)
        dup = c.execute("SELECT id, status FROM abilities WHERE slug=? OR title=?", (slug, title.strip())).fetchone()
        if dup:
            raise AbilityError(f"已经有这个能力 #{dup['id']}（{STATUS.get(dup['status'])}）：要补充用 ability improve {dup['id']}，要改写用 ability edit {dup['id']}")
        cur = c.execute("""INSERT INTO abilities (slug, title, summary, scope, source, body, commands, flows, files, status, why,
                           proposed_by, for_name, chat_id, source_message_id, created_at, updated_at, decided_at,
                           person_name, person_open_id)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (slug, title.strip(), summary.strip(), scope, source, body.strip(), (commands or "").strip() or None,
                         (flows or "").strip() or None, (files or "").strip() or None, status, (why or "").strip() or None,
                         owner.current(), (for_name or "").strip() or None, chat_id, message_id, now, now,
                         now if status == "active" else None, (person_name or "").strip() or None, person_open_id or None))
        aid = cur.lastrowid
        if status == "active":
            _log(c, aid, "add", note or "开发会话建档，直接收录")
        else:
            _log(c, aid, "propose", note or "提议收录", quote=why)
    return aid


def add(**kw):
    """开发会话做好的能力：直接收录"""
    return _create("active", **kw)


def propose(**kw):
    """Codex 从聊天里摸出来的：待主人确认"""
    _need(**{"--why 为什么值得收（谁、原话、北京时间）": kw.get("why")})
    return _create("candidate", **kw)


# 页面按钮和命令行共用：哪个状态能点哪个
TRANSITIONS = {
    "accept": ({"candidate"}, "active"),
    "reject": ({"candidate"}, "rejected"),
    "retire": ({"active"}, "retired"),
    "restore": ({"rejected", "retired"}, "active"),
}


def decide(key, action, note=None):
    if action not in TRANSITIONS:
        raise AbilityError(f"不认识的操作 {action}")
    allowed, to = TRANSITIONS[action]
    r = get(key)
    if r["status"] not in allowed:
        raise AbilityError(f"#{r['id']} 现在是「{STATUS.get(r['status'])}」，不能{LOG_KINDS[action]}")
    now = store.now()
    with store.tx() as c:
        c.execute("UPDATE abilities SET status=?, decided_at=?, decided_note=?, updated_at=? WHERE id=?",
                  (to, now, (note or "").strip() or None, now, r["id"]))
        _log(c, r["id"], action, (note or "").strip() or f"{LOG_KINDS[action]}")
    return to


def improve(key, text, quote=None):
    _need(**{"--text 学到了什么、以后怎么做": text})
    r = get(key)
    with store.tx() as c:
        c.execute("UPDATE abilities SET updated_at=? WHERE id=?", (store.now(), r["id"]))
        _log(c, r["id"], "improve", text, quote)
    return r["id"]


def edit(key, note=None, **fields):
    r = get(key)
    sets, args = [], []
    for k in ("title", "summary", "scope", "source", "body", "commands", "flows", "files", "person_name", "person_open_id"):
        v = fields.get(k)
        if v is None:
            continue
        if k == "scope":
            _check_scope(v, fields.get("person_name") or r["person_name"])
        if k == "source" and v not in SOURCES:
            raise AbilityError(f"--source 只能是 {' / '.join(SOURCES)}")
        sets.append(f"{k}=?")
        args.append(v.strip())
    if not sets:
        raise AbilityError("没有要改的")
    with store.tx() as c:
        c.execute(f"UPDATE abilities SET {', '.join(sets)}, updated_at=? WHERE id=?", (*args, store.now(), r["id"]))
        _log(c, r["id"], "edit", note or "改了：" + "、".join(s.split("=")[0] for s in sets))
    return r["id"]


def promote(key, scope, note=None):
    """个人能力转公共（主人在平台点「转公共」）：范围改成系统 / 全局，原来是谁的留在 for_name 当出处，记录跟着走"""
    r = get(key)
    if r["scope"] != "person":
        raise AbilityError(f"#{r['id']} 不是个人能力，不用转公共")
    _check_public(scope)
    who = r["person_name"] or ""
    with store.tx() as c:
        c.execute("""UPDATE abilities SET scope=?, for_name=COALESCE(for_name, ?), person_name=NULL, person_open_id=NULL,
                     promote_scope=NULL, promote_why=NULL, updated_at=? WHERE id=?""", (scope, who or None, store.now(), r["id"]))
        _log(c, r["id"], "promote", (note or "").strip() or f"从 {who} 的个人能力转成{scope_label(scope)}")
    return r["id"]


def hint(key, scope, why):
    """建议转公共（每周复看时 Codex 记）：只挂在平台上等主人点，不私聊他"""
    _need(**{"--why 为什么别人也用得上": why})
    r = get(key)
    if r["scope"] != "person":
        raise AbilityError(f"#{r['id']} 不是个人能力")
    _check_public(scope)
    no = _db().execute("SELECT at, text FROM ability_logs WHERE ability_id=? AND kind='unhint' ORDER BY id DESC LIMIT 1",
                       (r["id"],)).fetchone()
    if no:  # 主人点过「不转」就别每周再挂回来（主人 12-04）
        raise AbilityError(f"#{r['id']} 主人 {bj(no['at'])} 定了不转公共：{no['text']}。共用的部分写进已有的公共能力")
    with store.tx() as c:
        c.execute("UPDATE abilities SET promote_scope=?, promote_why=?, updated_at=? WHERE id=?",
                  (scope, why.strip(), store.now(), r["id"]))
        _log(c, r["id"], "hint", f"建议转成{scope_label(scope)}：{why.strip()}")
    return r["id"]


def unhint(key, note=None):
    """主人在平台点「不转」：清掉转公共建议，之后 hint 不再挂回来（主人 12-04）"""
    r = get(key)
    if not r["promote_scope"]:
        raise AbilityError(f"#{r['id']} 没有转公共建议")
    with store.tx() as c:
        c.execute("UPDATE abilities SET promote_scope=NULL, promote_why=NULL, updated_at=? WHERE id=?", (store.now(), r["id"]))
        _log(c, r["id"], "unhint", (note or "").strip() or "不转公共，留作个人能力")
    return r["id"]


def for_person(keys):
    """这个人的个人能力（收录的 + 待他确认的），代回回他时附进提示。keys：open_id 或名字片段"""
    keys = [k for k in keys if k]
    if not keys:
        return []
    out = []
    for r in _db().execute("SELECT * FROM abilities WHERE scope='person' AND status IN ('candidate','active') ORDER BY id"):
        if (r["person_open_id"] and r["person_open_id"] in keys) or any(k in (r["person_name"] or "") for k in keys if not k.startswith("ou_")):
            out.append(_row(r, with_logs=True))
    return out


def _usage(c, flows, now):
    pats = [p.strip() for p in (flows or "").split(",") if p.strip()]
    if not pats:
        return None
    where = " OR ".join(["flow LIKE ?"] * len(pats))
    r = c.execute(f"""SELECT COUNT(*) n, MAX(sent_at) last FROM sends WHERE error IS NULL AND message_id IS NOT NULL
                      AND sent_at>=? AND ({where})""", (now - 30 * 86400, *pats)).fetchone()
    last = c.execute(f"SELECT MAX(sent_at) FROM sends WHERE error IS NULL AND message_id IS NOT NULL AND ({where})", pats).fetchone()[0]
    return {"n30": r["n"] or 0, "last": last, "last_bj": bj(last)}


def _row(r, with_logs=True):
    d = dict(r)
    d["status_text"] = STATUS.get(d["status"], d["status"])
    d["source_text"] = SOURCES.get(d["source"], d["source"])
    d["scope_text"] = scope_label(d["scope"])
    if d["scope"] == "person":
        d["scope_text"] = f"个人 · {d.get('person_name') or ''}"
    if d.get("promote_scope"):
        d["promote_scope_text"] = scope_label(d["promote_scope"])
    d["created_bj"], d["updated_bj"], d["decided_bj"] = bj(d["created_at"]), bj(d["updated_at"]), bj(d["decided_at"])
    c = _db()
    if with_logs:
        d["logs"] = [dict(x, at_bj=bj(x["at"]), kind_text=LOG_KINDS.get(x["kind"], x["kind"]))
                     for x in c.execute("SELECT * FROM ability_logs WHERE ability_id=? ORDER BY at, id", (d["id"],))]
        d["improves"] = sum(1 for x in d["logs"] if x["kind"] == "improve")
    try:
        d["usage"] = _usage(c, d.get("flows"), store.now())
    except Exception:
        d["usage"] = None
    return d


def listing(include_closed=True, scope=None, with_logs=True):
    q, args, conds = "SELECT * FROM abilities", [], []
    if not include_closed:
        conds.append("status IN ('candidate','active')")
    if scope:
        conds.append("scope=?")
        args.append(scope)
    if conds:
        q += " WHERE " + " AND ".join(conds)
    q += " ORDER BY CASE status WHEN 'candidate' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, scope, id"
    return [_row(r, with_logs) for r in _db().execute(q, args)]


# ---- 自带的通用能力 ----
SEEDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seeds", "abilities")
SEED_FIELDS = ("title", "summary", "commands", "files", "body")


def seeds(folder=SEEDS):
    """自带的能力卡：一份一个 <slug>.md，开头四行 title / summary / commands / files，后面是正文"""
    out = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".md"):
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            head, _, body = f.read()[4:].partition("\n---\n")
        d = dict(line.split(":", 1) for line in head.split("\n") if ":" in line)
        out.append({"slug": name[:-3], "body": body.strip(), **{k.strip(): v.strip() for k, v in d.items()}})
    return out


def _sign(d):
    return hashlib.sha1("\n".join((d[k] or "").strip() for k in SEED_FIELDS).encode()).hexdigest()[:16]


def seed(folder=SEEDS):
    """没有的收录进来；主人没动过的跟着新版更新；改过的、取消收录的、不收录的都不碰。重复跑没有副作用"""
    n = {"new": 0, "updated": 0, "kept": 0}
    for s in seeds(folder):
        sign, c = _sign(s), _db()
        r = c.execute("SELECT * FROM abilities WHERE slug=? OR title=?", (s["slug"], s["title"])).fetchone()
        if not r:
            aid = _create("active", scope="global", source="builtin", note="自带的能力", **s)
            n["new"] += 1
        else:
            last = c.execute("SELECT quote FROM ability_logs WHERE ability_id=? AND kind='seed' ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
            if not last or r["status"] != "active" or _sign(r) != last["quote"] or sign == last["quote"]:
                n["kept"] += 1
                continue
            aid = edit(r["id"], note="自带的能力有新版", **{k: s[k] for k in SEED_FIELDS})
            n["updated"] += 1
        with store.tx() as c:
            _log(c, aid, "seed", "自带的版本", sign)
    return n


# ---- Mac：已收录的写成 Codex 技能 ----
SKILL_PREFIX = botconfig.SKILL_PREFIX


def skill_text(a):
    def esc_yaml(s):
        return (s or "").replace("\n", " ").replace('"', "'").strip()
    head = f"""---
name: {SKILL_PREFIX}{a['slug']}
description: "{esc_yaml(a['summary'])}（Odo 能力 · {esc_yaml(a.get('scope_text') or a['scope'])}）"
---
"""
    meta = [f"- 范围：{a.get('scope_text') or a['scope']}", f"- 来源：{a.get('source_text') or a['source']}"]
    if a.get("commands"):
        meta.append("- 相关命令：" + "、".join(f"`python3 -m odo {x.strip()}`" for x in a["commands"].split(",") if x.strip()))
    if a.get("files"):
        meta.append("- 相关文件：" + "、".join(f"`{x.strip()}`" for x in a["files"].split(",") if x.strip()))
    imps = [l for l in (a.get("logs") or []) if l["kind"] == "improve"][-8:]
    tail = ""
    if imps:
        tail = "\n\n## 最近的优化（新的在下）\n\n" + "\n".join(
            f"- {l['at_bj']}（北京时间）{l['text']}" + (f"　原话：{l['quote']}" if l.get("quote") else "") for l in imps)
    return (head + f"\n# {a['title']}\n\n> 这份由能力列表（odo ability list）生成（能力 #{a['id']}），别直接改：要改用 "
            f"`python3 -m odo ability edit {a['id']}`，学到新东西用 `ability improve {a['id']}`。\n\n"
            + "\n".join(meta) + "\n\n" + a["body"].strip() + tail + "\n")


def export_local(items, skills_dir):
    """把已收录的写成 skills_dir/odo-<slug>/SKILL.md，其余 odo-* 删掉。返回改了几份"""
    os.makedirs(skills_dir, exist_ok=True)
    # 个人能力不写成公共技能：只在回那个人时由代回进程附进提示（主人 11-25）
    want = {SKILL_PREFIX + a["slug"]: skill_text(a) for a in items if a["status"] == "active" and a.get("scope") != "person"}
    changed = 0
    for name, text in want.items():
        p = os.path.join(skills_dir, name, "SKILL.md")
        old = open(p, encoding="utf-8").read() if os.path.exists(p) else None
        if old != text:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            changed += 1
    for name in os.listdir(skills_dir):
        if name.startswith(SKILL_PREFIX) and name not in want and os.path.isdir(os.path.join(skills_dir, name)):
            shutil.rmtree(os.path.join(skills_dir, name))
            changed += 1
    return changed


def _body(a):
    if getattr(a, "body_file", None):
        return open(a.body_file, encoding="utf-8").read()
    return getattr(a, "body", None)


def main(a):
    act = a.ability_cmd
    if act == "list":
        if a.person:
            return json.dumps(for_person(a.person.split()), ensure_ascii=False, indent=1)
        return json.dumps(listing(include_closed=a.all, scope=a.scope, with_logs=a.json), ensure_ascii=False, indent=1)
    if act == "seed":
        n = seed()
        return f"自带的能力：新收录 {n['new']} 条，更新 {n['updated']} 条，没动 {n['kept']} 条"
    if act == "promote":
        promote(a.id, a.scope, a.note)
        return f"#{a.id} 已转成{scope_label(a.scope)}能力"
    if act == "hint":
        hint(a.id, a.scope, a.why)
        return f"已给 #{a.id} 挂上「建议转成{scope_label(a.scope)}」，等主人在平台点"
    if act == "unhint":
        unhint(a.id, a.note)
        return f"#{a.id} 的转公共建议已清掉"
    if act == "show":
        return json.dumps(_row(get(a.id)), ensure_ascii=False, indent=1)
    if act in ("add", "propose"):
        kw = dict(slug=a.slug, title=a.title, summary=a.summary, scope=a.scope, source=a.source or ("dev" if act == "add" else "learned"),
                  body=_body(a), commands=a.commands, flows=a.flows, files=a.files, note=a.note,
                  person_name=a.person, person_open_id=a.person_open_id)
        if act == "propose":
            kw.update(why=a.why, for_name=a.for_name, chat_id=a.chat, message_id=a.message)
            aid = propose(**kw)
            if a.scope == "person":
                return (f"已提议 {a.person} 的个人能力 #{aid}：由 {a.person} 本人确认。正在跟他聊就当场问一句，"
                        f"他说对就 `ability accept {aid} --note \"{a.person} 原话\"`，说不对就 `ability reject {aid}`（不用私聊主人）")
            return f"已提议能力 #{aid}，放在能力列表（odo ability list）等主人确认收不收录（不用私聊他）"
        return f"已收录能力 #{add(**kw)}"
    if act in TRANSITIONS:
        return f"#{a.id} 现在是「{STATUS[decide(a.id, act, a.note)]}」"
    if act == "improve":
        return f"已给能力 #{improve(a.id, a.text, a.quote)} 记一条优化"
    if act == "edit":
        edit(a.id, note=a.note, title=a.title, summary=a.summary, scope=a.scope, source=a.source, body=_body(a),
             commands=a.commands, flows=a.flows, files=a.files, person_name=a.person, person_open_id=a.person_open_id)
        return f"已改写能力 #{a.id}"
    raise AbilityError(f"不认识 {act}")


def add_parser(sub):
    s = sub.add_parser("ability", help="能力：Odo 会什么，人来定收不收录（odo/abilities.py）")
    ss = s.add_subparsers(dest="ability_cmd", required=True)
    l = ss.add_parser("list")
    l.add_argument("--all", action="store_true", help="连不收录 / 取消收录的一起列")
    l.add_argument("--scope")
    l.add_argument("--json", action="store_true", help="带上每条的记录（导出成 Codex 技能用）")
    l.add_argument("--person", help="只列这个人的个人能力：open_id 或名字片段，空格分开")
    ss.add_parser("show").add_argument("id")
    ss.add_parser("seed", help="把自带的通用能力收进来；你改过的、取消收录的不碰")
    for name in ("add", "propose", "edit"):
        p = ss.add_parser(name)
        if name == "edit":
            p.add_argument("id")
        p.add_argument("--slug", required=name != "edit")
        p.add_argument("--title", required=name != "edit")
        p.add_argument("--summary", required=name != "edit")
        p.add_argument("--scope", required=name != "edit")
        p.add_argument("--source", choices=list(SOURCES))
        p.add_argument("--body")
        p.add_argument("--body-file")
        p.add_argument("--commands", help="逗号分隔的 odo 子命令")
        p.add_argument("--flows", help="逗号分隔的发送 flow 匹配（SQL LIKE），用来数用过几次")
        p.add_argument("--files", help="逗号分隔的相关文件")
        p.add_argument("--note")
        p.add_argument("--person", help="个人能力是谁的（--scope person 时必填），如 小禾")
        p.add_argument("--person-open-id")
        if name == "propose":
            p.add_argument("--why", required=True)
            p.add_argument("--for", dest="for_name")
            p.add_argument("--chat")
            p.add_argument("--message")
    for name in TRANSITIONS:
        p = ss.add_parser(name)
        p.add_argument("id")
        p.add_argument("--note")
    p = ss.add_parser("promote", help="个人能力转公共")
    p.add_argument("id")
    p.add_argument("--scope", required=True)
    p.add_argument("--note")
    p = ss.add_parser("hint", help="建议某条个人能力转公共（只挂平台）")
    p.add_argument("id")
    p.add_argument("--scope", required=True)
    p.add_argument("--why", required=True)
    p = ss.add_parser("unhint", help="不转公共：清掉转公共建议（主人定的）")
    p.add_argument("id")
    p.add_argument("--note")
    p = ss.add_parser("improve")
    p.add_argument("id")
    p.add_argument("--text", required=True)
    p.add_argument("--quote", help="原话（谁、北京时间）")
    return s
