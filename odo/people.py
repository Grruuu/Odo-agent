"""认人：每个找过 Odo、或 Odo 找过的人一份档案——岗位、职能、用哪些系统、在每个系统里是什么角色（主人 11-24）。

Odo 要给多个系统当助手。别人私聊 Odo 时，先由这里认出他是谁、该进哪个系统，
再由那个系统按自己的规则判断他是一级还是二级、能看什么。档案只记「这个人是谁、做什么」，不记业务内容和消息原文；
业务记忆仍归各项目（见 docs/persona.md「记忆归项目」）。

来源（便宜、准的在前）：
  0. 飞书通讯录：部门、职称、上级。Odo 应用要开通对应的通讯录权限，没开时这一项为空，不影响其它来源
  1. 各系统的「这人在你那边是谁」接口（ODO_SYSTEMS；CRM 是 /api/assistant/odo-whois）：有没有账号、角色、所属大区、是否开通助手、近 30 天用得多不多
  2. Odo 自己的发送记录：替哪个项目找过他（flow 前缀 crm. / oms. …），就是那个项目的二级用户
人工改的（主人在查看页填的职能、去向、固定）永远优先。

三档：
  owner   主人本人：个人助理，所有系统都能进
  pinned  固定：人工固定，或只在一个系统里、开通了助手或用得很勤（近 30 天操作 ≥ PIN_ACTIONS 次）——不出卡片直接进
  guessed 推测：认得出系统或项目，但不够确定——前台卡片问一句「您是 xx 系统的 xx 吗」再进
  unknown 不认识：前台打招呼、问要办什么，同时告诉主人
"""
import json
import os
import re
import threading
import time
import urllib.request

from . import store
from .feishu import FeishuError, client

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    open_id      TEXT PRIMARY KEY,
    union_id     TEXT,
    name         TEXT,
    directory    TEXT,          -- {"departments": [...], "job_title": ..., "leader_open_id": ...}；没权限时 {"error": ...}
    systems      TEXT,          -- [{system, label, known, role, role_label, regions, assistant, actions_30d, last_login_at}]
    contacted    TEXT,          -- [{project, label, flows, count, last_at, waiting}] Odo 替哪个项目找过他
    manual       TEXT,          -- {"function", "route", "pinned", "note", "at"} 主人在查看页改的
    tier         TEXT,          -- owner / pinned / guessed / unknown
    route        TEXT,          -- owner / 系统代号（crm …）/ 空
    function     TEXT,          -- 一句话职能，例：CRM · 社媒运营（北美）
    evidence     TEXT,          -- [{source, text}] 结论怎么来的
    identified_at INTEGER,
    errors       TEXT,          -- 这次哪些来源没取到
    groups       TEXT           -- 来源 3：以主人身份看到他在哪些群说话 {"at", "groups": [{chat_id, name, count}], "dm": n}，只存群名和条数
);
"""

TTL = 12 * 3600          # 档案多久重新认一次
PIN_ACTIONS = 20         # 只用一个系统、近 30 天操作这么多次，就算固定用户
AUTO_PIN = 3             # 前台卡片里同一个去向选了这么多次，转固定
GROUPS_TTL = 7 * 86400   # 来源 3 多久重看一次
GROUPS_DAYS = 60         # 来源 3 看最近多少天
PROJECT_LABELS = {"crm": "CRM", "oms": "OMS 物流"}
ROLE_LABELS = {"EXEC": "决策层", "MGR": "管理层", "OPS": "社媒运营", "FINANCE": "财务", "AMBASSADOR": "品牌大使", "ADMIN": "管理员"}

_ready = False
_lock = threading.Lock()
_running = set()


def _db():
    global _ready
    c = store.db()
    if not _ready:
        c.executescript(SCHEMA)
        try:
            c.execute("ALTER TABLE people ADD COLUMN groups TEXT")  # 11-24 第一版的表没有这列
        except Exception:
            pass
        _ready = True
    return c


def _j(v, default):
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


_KEY_SPLIT = re.compile(r"[（）()/、,，\s]+")
_SHARED = {"at": 0, "keys": frozenset()}
SHARED_TTL = 600


def _shared_keys():
    """通讯录里不止一个人在用的名字（小写）：两个人同一个英文名、或同名同姓……10 分钟算一次"""
    now = time.time()
    if now - _SHARED["at"] > SHARED_TTL:
        owners = {}
        try:
            rows = store.db().execute("SELECT name FROM users WHERE name IS NOT NULL").fetchall()
        except Exception:  # noqa: BLE001 — 取不到通讯录就不去重，照原来按每个名字搜
            rows = []
        for (full,) in rows:
            for k in _KEY_SPLIT.split(full):
                if len(k.strip()) >= 2:
                    owners.setdefault(k.strip().lower(), set()).add(full.strip())
        _SHARED.update(at=now, keys=frozenset(k for k, v in owners.items() if len(v) > 1))
    return _SHARED["keys"]


def name_keys(name):
    """「小禾（Ning）」→ ["小禾"]：拆成能拿去搜的名字，通讯录里别人也在用的去掉。
    按「Ning」搜会把另一位也叫 Ning 的同事的在办也带进来。全都跟别人重名的照原样给，
    只写了「Ning」的也照原样给：问的人自己就只给了这个"""
    keys = list(dict.fromkeys(k.strip() for k in _KEY_SPLIT.split(str(name or "")) if len(k.strip()) >= 2))
    shared = _shared_keys()
    return [k for k in keys if k.lower() not in shared] or keys


def owner_open_id():
    return os.environ.get("FEISHU_OWNER_OPEN_ID") or ""


def systems_config():
    """接了哪些系统：ODO_SYSTEMS='{"crm": {"label": "CRM", "whois": "http://…/api/assistant/odo-whois"}}'。
    没配时，配了影子作答（ODO_SHADOW_URL 指向 CRM 的 odo-inbound）就顺着它推出 CRM 的地址，服务端上不用多加配置。"""
    raw = os.environ.get("ODO_SYSTEMS")
    if raw:
        return _j(raw, {})
    shadow = os.environ.get("ODO_SHADOW_URL") or ""
    if shadow.endswith("/odo-inbound"):
        return {"crm": {"label": "CRM", "whois": shadow[: -len("/odo-inbound")] + "/odo-whois"}}
    return {}


# ---- 来源 0：通讯录 ----
def from_directory(open_id):
    u = client().user(open_id)
    out = {"name": u.get("name"), "union_id": u.get("union_id"), "job_title": u.get("job_title") or None,
           "leader_open_id": u.get("leader_user_id") or None, "country": u.get("country") or None, "departments": []}
    for d in u.get("department_ids") or []:
        try:
            dep = client().get(f"/contact/v3/departments/{d}", "查询部门", department_id_type="open_department_id").get("department") or {}
            if dep.get("name"):
                out["departments"].append(dep["name"])
        except FeishuError:
            pass
    return out


# ---- 来源 1：各系统 ----
def _post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ.get('ODO_HUB_TOKEN', '')}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def from_systems(union_id, open_id, post=None):
    out, errors = [], []
    for key, cfg in systems_config().items():
        try:
            r = (post or _post)(cfg["whois"], {"unionId": union_id, "openId": open_id})
        except Exception as e:  # 一个系统连不上不影响别的；identify 会沿用它上次的回答
            errors.append(f"{cfg.get('label') or key}：{str(e)[:120]}")
            out.append({"system": key, "failed": True})
            continue
        out.append({"system": key, "label": cfg.get("label") or key.upper(), "known": bool(r.get("known")),
                    "name": r.get("name"), "role": r.get("role"), "role_label": r.get("roleLabel") or ROLE_LABELS.get(r.get("role") or "", r.get("role")),
                    "regions": r.get("regions") or [], "assistant": bool(r.get("assistant")),
                    "actions_30d": int(r.get("actions30d") or 0), "last_login_at": r.get("lastLoginAt"),
                    "directory": r.get("directory") or None})  # 系统自己的飞书应用看到的职称、部门（Odo 应用没这两项权限时用）
    return out, errors


# ---- 来源 2：Odo 的发送记录 ----
def from_history(open_id, union_id):
    chats = [c["chat_id"] for c in store.chats() if c.get("chat_mode") == "p2p" and c.get("peer_open_id") == open_id]
    ids = [x for x in [open_id, union_id] if x] + chats
    if not ids:
        return []
    rows = _db().execute(
        f"SELECT flow, sent_at, asks FROM sends WHERE error IS NULL AND flow LIKE '%.%' AND receive_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    last_reply = _db().execute("SELECT MAX(create_time) FROM messages WHERE sender_id=?", (open_id,)).fetchone()[0] or 0
    by = {}
    for r in rows:
        project = r["flow"].split(".", 1)[0]
        if project == "odo":  # Odo 自己的测试、演示，不算替哪个项目找人
            continue
        p = by.setdefault(project, {"project": project, "label": PROJECT_LABELS.get(project, project.upper()),
                                    "flows": [], "count": 0, "last_at": 0, "last_ask_at": 0})
        p["count"] += 1
        p["last_at"] = max(p["last_at"], r["sent_at"] or 0)
        if r["asks"]:
            p["last_ask_at"] = max(p["last_ask_at"], r["sent_at"] or 0)
        if r["flow"] not in p["flows"]:
            p["flows"].append(r["flow"])
    for p in by.values():  # 最近一次提问之后他还没开过口，就是还在等他
        p["waiting"] = bool(p["last_ask_at"]) and last_reply < p["last_ask_at"] * 1000
        del p["last_ask_at"]
    return sorted(by.values(), key=lambda p: p["last_at"], reverse=True)


# ---- 来源 3：以主人身份看他在哪些群说话 ----
def from_owner_view(open_id, search=None, chat_name=None):
    """用主人的用户令牌搜这个人最近 GROUPS_DAYS 天发过的消息，只数在哪些群、各几条，不存消息内容（主人 11-24）。
    主人没授权或令牌过期时返回 None，不影响其它来源。"""
    from . import userauth
    owner = owner_open_id()
    if not owner or open_id == owner:
        return None
    token = None if search else userauth.valid_token(owner)
    if not search and not token:
        return None
    start = time.strftime("%Y-%m-%d", time.localtime(time.time() - GROUPS_DAYS * 86400))
    hits = search(open_id, start) if search else userauth._search(token, "", {"from_ids": [open_id], "start": start}, 100)
    counts, dm = {}, 0
    for h in hits:
        meta = h.get("meta_data") or {}
        if meta.get("is_p2p_chat"):
            dm += 1
            continue
        cid = meta.get("chat_id")
        if cid:
            counts[cid] = counts.get(cid, 0) + 1
    groups = []
    for cid, n in sorted(counts.items(), key=lambda x: -x[1])[:5]:
        groups.append({"chat_id": cid, "name": (chat_name or _owner_chat_name)(cid, token), "count": n})
    return {"at": int(time.time()), "groups": groups, "dm": dm, "total": len(hits)}


def _owner_chat_name(chat_id, token):
    c = store.chat(chat_id)
    if c and c.get("name"):
        return c["name"]
    from . import userauth
    for get in (lambda: userauth._ureq(token, "GET", f"/im/v1/chats/{chat_id}", "以用户身份查群名"), lambda: client().chat_info(chat_id)):
        try:
            name = get().get("name")
            if name:
                return name
        except Exception:
            pass
    return "群聊"


# ---- 判断 ----
def _region_text(s):
    return f"（{'、'.join(s['regions'])}）" if s.get("regions") else ""


def decide(open_id, directory, systems, contacted, manual, groups=None):
    """返回 (tier, route, function, evidence)。纯函数，方便测。"""
    ev = []
    groups = groups or {}
    if directory.get("job_title") or directory.get("departments"):
        ev.append({"source": "通讯录", "text": " · ".join(filter(None, ["、".join(directory.get("departments") or []), directory.get("job_title")]))})
    known = [s for s in systems if s["known"]]
    for s in known:
        bits = [f"{s['label']} 账号：{s['role_label'] or s['role'] or '有'}{_region_text(s)}",
                "开通了助手" if s["assistant"] else None, f"近 30 天操作 {s['actions_30d']} 次"]
        ev.append({"source": s["label"], "text": "，".join(filter(None, bits))})
    for s in systems:
        if not s["known"]:
            ev.append({"source": s["label"], "text": f"{s['label']} 里没有这个人"})
    for c in contacted:
        ev.append({"source": "Odo 记录", "text": f"替 {c['label']} 找过 {c['count']} 次（{'、'.join(c['flows'][:3])}）" + ("，还在等回复" if c["waiting"] else "")})
    if groups.get("groups") or groups.get("dm"):
        g = "、".join(f"{x['name']}（{x['count']}）" for x in groups.get("groups") or [])
        ev.append({"source": "主人视角", "text": f"近 {GROUPS_DAYS} 天" + (f"常在群：{g}" if g else "") + (f"{'；' if g else ''}和主人单聊 {groups['dm']} 条" if groups.get("dm") else "")})
    picks = {k: v for k, v in (manual.get("choices") or {}).items() if v}
    if picks:
        ev.append({"source": "前台", "text": "选过：" + "、".join(f"{'别的事' if k == 'other' else k} {v} 次" for k, v in picks.items())})
    if manual.get("function") or manual.get("route") or manual.get("pinned"):
        ev.insert(0, {"source": "人工", "text": "主人改过：" + "，".join(filter(None, [manual.get("function"), manual.get("route") and f"去向 {manual['route']}", manual.get("pinned") and "固定"]))})

    # 职能：人工 > 系统角色 > 通讯录职称 > 二级用户
    func = manual.get("function")
    if not func and known:
        func = "；".join(f"{s['label']} · {s['role_label'] or s['role'] or '用户'}{_region_text(s)}" for s in known)
    if not func and directory.get("job_title"):
        func = directory["job_title"]
    if not func and contacted:
        func = "；".join(f"{c['label']} 二级用户" for c in contacted)
    if not func and groups.get("groups"):
        func = "常在：" + "、".join(x["name"] for x in groups["groups"][:3])

    if open_id and open_id == owner_open_id():
        return "owner", "owner", func or "主人", ev
    if manual.get("route") or manual.get("pinned"):
        route = manual.get("route") or (known[0]["system"] if len(known) == 1 else (contacted[0]["project"] if contacted else ""))
        return "pinned", route, func, ev
    top = max(picks.items(), key=lambda x: x[1]) if picks else None
    if top and top[0] != "other" and top[1] >= AUTO_PIN:  # 前台卡片里一直选同一个系统
        return "pinned", top[0], func, ev
    if len(known) == 1 and (known[0]["assistant"] or known[0]["actions_30d"] >= PIN_ACTIONS):
        return "pinned", known[0]["system"], func, ev
    if known:  # 好几个系统都有账号，猜最常用的那个
        return "guessed", max(known, key=lambda s: (s["assistant"], s["actions_30d"]))["system"], func, ev
    if contacted:  # 等着他回的项目优先，其次最近找过他的
        return "guessed", sorted(contacted, key=lambda c: (c["waiting"], c["last_at"]), reverse=True)[0]["project"], func, ev
    return "unknown", "", func, ev


def identify(open_id, force=False, post=None, search=None):
    """认一次并存档案；TTL 内直接返回旧档案。网络来源各自失败不影响其它来源。"""
    old = profile(open_id)
    if old and not force and time.time() - (old.get("identified_at") or 0) < TTL:
        return old
    errors = []
    directory = (old or {}).get("directory") or {}
    try:
        d = from_directory(open_id)
        directory = {k: d.get(k) for k in ("departments", "job_title", "leader_open_id", "country")}
        union_id, name = d.get("union_id"), d.get("name")
    except FeishuError as e:
        errors.append(f"通讯录：{e.msg or e}")
        union_id, name = (old or {}).get("union_id"), (old or {}).get("name")
    name = name or (store.user(open_id) or {}).get("name")
    systems, errs = from_systems(union_id, open_id, post) if union_id else ([], ["没拿到 union_id，没问各系统"])
    errors += errs
    prev = {x["system"]: x for x in (old or {}).get("systems") or []}
    # 系统这次没连上（例如正在发版重启）：沿用上次的回答，别把固定用户降成推测
    systems = [dict(prev[x["system"]], stale=True) if x.get("failed") and x["system"] in prev else x
               for x in systems if not (x.get("failed") and x["system"] not in prev)]
    if not (directory.get("job_title") or directory.get("departments")):
        for s in systems:  # Odo 应用看不到职称、部门时，用系统应用带回来的
            d = s.pop("directory", None) or {}
            if d.get("jobTitle") or d.get("departments"):
                directory = {**directory, "job_title": d.get("jobTitle"), "departments": d.get("departments") or [], "via": s["label"]}
                break
    for s in systems:
        s.pop("directory", None)
    contacted = from_history(open_id, union_id)
    groups = (old or {}).get("groups") or {}
    if force or time.time() - (groups.get("at") or 0) > GROUPS_TTL:
        try:
            groups = from_owner_view(open_id, search=search) or groups
        except Exception as e:
            errors.append(f"主人视角：{str(e)[:120]}")
    manual = (old or {}).get("manual") or {}
    tier, route, func, ev = decide(open_id, directory, systems, contacted, manual, groups)
    with _lock:
        _db().execute("""INSERT OR REPLACE INTO people(open_id, union_id, name, directory, systems, contacted, manual, tier, route, function, evidence, identified_at, errors, groups)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (open_id, union_id, name, json.dumps(directory, ensure_ascii=False), json.dumps(systems, ensure_ascii=False),
                       json.dumps(contacted, ensure_ascii=False), json.dumps(manual, ensure_ascii=False), tier, route, func,
                       json.dumps(ev, ensure_ascii=False), int(time.time()), json.dumps(errors, ensure_ascii=False),
                       json.dumps(groups, ensure_ascii=False)))
        _db().commit()
    return profile(open_id)


def identify_later(open_id):
    """长连接收到消息时调：后台认人，不挡消息处理；同一个人同时只认一次"""
    if not open_id or open_id in _running:
        return
    _running.add(open_id)

    def run():
        try:
            identify(open_id)
        except Exception as e:
            print(f"[认人] {open_id} 失败：{e}", flush=True)
        finally:
            _running.discard(open_id)
    threading.Thread(target=run, daemon=True).start()


def _row(r):
    d = dict(r)
    for k, default in (("directory", {}), ("systems", []), ("contacted", []), ("manual", {}), ("evidence", []), ("errors", []), ("groups", {})):
        d[k] = _j(d.get(k), default)
    return d


def profile(open_id):
    r = _db().execute("SELECT * FROM people WHERE open_id=?", (open_id,)).fetchone()
    return _row(r) if r else None


def profiles():
    return {r["open_id"]: _row(r) for r in _db().execute("SELECT * FROM people")}


# ---- 跟他说哪种话（海外同事用英文问，招呼和授权卡不能还是中文）----
CN_COUNTRIES = {"CN", "HK", "MO", "TW"}
_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_WORD = re.compile(r"[A-Za-z]{2,}")


def _recent_texts(open_id, limit=20):
    from .reactions import message_text
    rows = store.db().execute("""SELECT msg_type, content FROM messages WHERE sender_id=? AND sender_type='user'
                                 AND msg_type IN ('text','post') AND COALESCE(deleted,0)=0 ORDER BY create_time DESC LIMIT ?""",
                              (open_id, limit)).fetchall()
    return [t for t in (message_text(r["msg_type"], r["content"]) for r in rows) if t]


def lang(open_id, texts=None, pf=None):
    """返回 'en' 或 'zh'。顺序：认人档案里主人手填的 > 他写过中文就是中文 > 通讯录国家不在国内 >
    他最近至少两句、每句三个以上英文词、一个中文字都没有。只凭一句「hi」「ok」不算（国内同事也这么打）。
    texts 给了就用它（还没进库的新消息也算上）。"""
    pf = pf if pf is not None else (profile(open_id) or {})
    m = (pf.get("manual") or {}).get("lang")
    if m in ("en", "zh"):
        return m
    seen = list(texts or []) + _recent_texts(open_id)
    if any(_CJK.search(t) for t in seen):
        return "zh"
    country = ((pf.get("directory") or {}).get("country") or "").upper()
    if country and country not in CN_COUNTRIES:
        return "en"
    if sum(1 for t in seen if len(_WORD.findall(t)) >= 3) >= 2:
        return "en"
    return "zh"


def set_manual(open_id, function=None, route=None, pinned=None, note=None, lang=None):
    """主人在查看页改档案：空字符串 = 清掉这一项，交回自动判断。改完立刻按新规则重算（不重新问各系统）。"""
    old = profile(open_id) or identify(open_id, force=True)
    m = dict(old.get("manual") or {})
    if lang is not None:
        if lang in ("en", "zh"):
            m["lang"] = lang
        elif not lang:
            m.pop("lang", None)
    for k, v in (("function", function), ("route", route), ("note", note)):
        if v is not None:
            v = str(v).strip()[:200]
            if v:
                m[k] = v
            else:
                m.pop(k, None)
    if pinned is not None:
        if pinned:
            m["pinned"] = True
        else:
            m.pop("pinned", None)
    m["at"] = int(time.time())
    return _save_manual(open_id, old, m)


def record_choice(open_id, route):
    """前台卡片选了哪个去向（系统代号，或 other = 别的事），累计次数；同一系统选够 AUTO_PIN 次转固定"""
    old = profile(open_id) or identify(open_id)
    m = dict(old.get("manual") or {})
    picks = dict(m.get("choices") or {})
    picks[route or "other"] = int(picks.get(route or "other") or 0) + 1
    m["choices"] = picks
    return _save_manual(open_id, old, m)


def _save_manual(open_id, old, m):
    tier, route_, func, ev = decide(open_id, old["directory"], old["systems"], old["contacted"], m, old.get("groups"))
    with _lock:
        _db().execute("UPDATE people SET manual=?, tier=?, route=?, function=?, evidence=? WHERE open_id=?",
                      (json.dumps(m, ensure_ascii=False), tier, route_, func, json.dumps(ev, ensure_ascii=False), open_id))
        _db().commit()
    return profile(open_id)
