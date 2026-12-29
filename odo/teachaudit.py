"""每日带教确定性审计（主人 11-30）：把每晚 codex-odo-teach-daily 里耗时的机械检查收成一条 Python 命令。

以前每晚 Claude 定时任务要手写脚本翻全天上百轮对话和 7 类「人做不到的」，连续 5 晚跑到 49 分钟超时中断。
现在 `python3 -m odo teach-audit --since <ISO或小时数>` 在服务端本地库 2 秒内算出全部确定性指标与异常清单，
Claude 带教只看这里筛出来的异常样本和少量业务抽检，几分钟就能稳稳跑完。

隐私约定：odo.config.json 里 privacy.count_only 登记的私聊只统计条数与命中类别，不摘录任何正文原话。
"""
import collections
import datetime
import json
import os
import re
import time

from . import devreq, runs, store, todos, workhours

BJ = workhours.BJ
TIME_RE = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)")
SYSTEM_LOG_RE = re.compile(r"读回一致|联动[:：]|已写入成功|不用下班|几点看了消息")
LABEL_LINE_RE = re.compile(r"(?m)^\s*(?:下一步|现状|结论|原因|进展|备注)[:：]")
FOOTNOTE_RE = re.compile(r"替\s*([^\s，。、]+)问")


def parse_since(since=None, hours=24, now=None):
    """ISO 字符串或过去 N 小时 → unix 秒"""
    now = now or int(time.time())
    if not since:
        return now - int(float(hours) * 3600)
    s = str(since).strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return now - int(float(s) * 3600)
    dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BJ)
    return int(dt.timestamp())


def _is_private_chat(chat_id, name):
    from . import botconfig
    keys = botconfig.PRIVATE_CHATS
    return any(k == chat_id or (k and k.lower() in (name or "").lower()) for k in keys)


def _extract_text(raw):
    if not raw:
        return ""
    s = str(raw).strip()
    if s.startswith("{"):
        try:
            d = json.loads(s)
            if isinstance(d, dict):
                if isinstance(d.get("text"), str):
                    return d["text"]
                # 卡片 JSON：提取 markdown content
                parts = []
                def walk(x):
                    if isinstance(x, dict):
                        if x.get("tag") == "markdown" and isinstance(x.get("content"), str):
                            parts.append(x["content"])
                        for v in x.values():
                            walk(v)
                    elif isinstance(x, list):
                        for v in x:
                            walk(v)
                walk(d)
                if parts:
                    return "\n".join(parts)
        except ValueError:
            pass
    return s


def _chat_names(c):
    names = {}
    try:
        for r in c.execute("SELECT chat_id, name FROM chats"):
            names[r["chat_id"]] = r["name"] or ""
    except Exception:
        pass
    return names


def audit(since_ts=None, hours=24, now=None):
    """返回结构化审计结果（dict）"""
    now = now or int(time.time())
    since = parse_since(since_ts, hours=hours, now=now) if not isinstance(since_ts, (int, float)) else int(since_ts)
    c = store.db()
    owner_chat = os.environ.get("FEISHU_OWNER_CHAT_ID") or ""
    names = _chat_names(c)

    # 1. 运行健康（agent_runs + agent_events + overdue）
    health = {"runs": 0, "failed": 0, "timeout": 0, "busy_429": 0, "overdue_alerts": 0, "top_failed_tools": [], "slow_runs": []}
    try:
        runs.db()
        rrows = c.execute(
            "SELECT id, kind, subject, code, status, started_at, ended_at, ctx_tokens FROM agent_runs WHERE started_at>=? ORDER BY started_at",
            (since,),
        ).fetchall()
        health["runs"] = len(rrows)
        for r in rrows:
            code = r["code"] or 0
            if code != 0:
                health["failed"] += 1
            if code == 124:
                health["timeout"] += 1
            if code == 75:
                health["busy_429"] += 1
            secs = (r["ended_at"] - r["started_at"]) if (r["ended_at"] and r["started_at"]) else 0
            if secs >= 300:
                health["slow_runs"].append({
                    "id": r["id"], "kind": r["kind"], "subject": r["subject"],
                    "secs": secs, "code": code, "ctx_tokens": r["ctx_tokens"] or 0,
                })
        health["slow_runs"].sort(key=lambda x: -x["secs"])
        health["slow_runs"] = health["slow_runs"][:10]
        frows = c.execute(
            """SELECT tool, COUNT(*) AS calls, SUM(code<>0) AS failed
               FROM agent_events WHERE at>=? AND type='tool.call'
               GROUP BY tool HAVING failed>0 ORDER BY failed DESC LIMIT 10""",
            (since,),
        ).fetchall()
        health["top_failed_tools"] = [dict(x) for x in frows]
    except Exception:
        pass

    try:
        health["overdue_alerts"] = c.execute(
            "SELECT COUNT(*) FROM sends WHERE sent_at>=? AND flow='odo.codex_overdue' AND error IS NULL",
            (since,),
        ).fetchone()[0]
    except Exception:
        pass

    # 2. 「人做不到的」检查（对同事发出的所有非报错消息）
    sends = []
    try:
        sends = c.execute(
            """SELECT s.message_id, s.chat_id, s.flow, s.owner, s.identity, s.content, s.sent_at,
                      COALESCE(m.recalled_at, CASE WHEN m.deleted=1 THEN s.sent_at ELSE NULL END) AS recalled_at
               FROM sends s LEFT JOIN messages m ON m.message_id = s.message_id
               WHERE s.sent_at>=? AND s.error IS NULL ORDER BY s.sent_at""",
            (since,),
        ).fetchall()
    except Exception:
        pass

    hits = {
        "after_hours": [],
        "night_send": [],
        "lunch_fast_reply": [],
        "same_minute_multi": [],
        "style_leaks": [],
        "exact_minute_cron": [],
        "rapid_recall_or_edit": [],
    }
    private_counts = collections.Counter()

    # 用于检查连续带「～」、同分钟多发
    tilde_streak = collections.defaultdict(int)
    by_minute = collections.defaultdict(list)
    recalls_by_chat = collections.defaultdict(list)

    for s in sends:
        cid = s["chat_id"] or ""
        if not cid or cid == owner_chat:
            continue
        flow = s["flow"] or ""
        if flow.endswith(".edit"):
            continue
        cname = names.get(cid, cid[-8:])
        private = _is_private_chat(cid, cname)
        ts = int(s["sent_at"] or 0)
        dt = datetime.datetime.fromtimestamp(ts, BJ)
        txt = _extract_text(s["content"])
        snip = "" if private else txt[:80].replace("\n", " ")
        rec = {"at": dt.strftime("%m-%d %H:%M"), "chat": cname, "flow": flow, "owner": s["owner"] or ""}
        if not private:
            rec["preview"] = snip

        def record_hit(bucket, reason=None):
            if private:
                private_counts[bucket] += 1
                return
            item = dict(rec)
            if reason:
                item["reason"] = reason
            hits[bucket].append(item)

        # (a) 深夜 23:00–07:30 或下班时间发送
        hm = (dt.hour, dt.minute)
        if hm >= (23, 0) or hm < (7, 30):
            record_hit("night_send")
        elif not workhours.in_work_hours(dt):
            record_hit("after_hours")

        # (b) 午休 12:00–12:30 内不到 10 分钟就回
        if workhours.in_lunch(dt):
            try:
                prev = c.execute(
                    """SELECT MAX(create_time) FROM messages
                       WHERE chat_id=? AND sender_type='user' AND create_time<? AND create_time>?""",
                    (cid, ts * 1000, (ts - 3600) * 1000),
                ).fetchone()[0]
                if prev and (ts - int(prev) // 1000) < 600:
                    record_hit("lunch_fast_reply", f"间隔 {ts - int(prev) // 1000}s")
            except Exception:
                pass

        # (c) 同一分钟发长消息给不同的人
        if len(txt) >= 60:
            by_minute[dt.strftime("%Y-%m-%d %H:%M")].append((cid, cname, private, rec))

        # (d) 写法漏网（连着 3 条带～、系统日志腔、>=2 个时间点、名目冒号）
        if "～" in txt:
            tilde_streak[cid] += 1
            if tilde_streak[cid] >= 3:
                record_hit("style_leaks", f"连续 {tilde_streak[cid]} 条带「～」")
        else:
            tilde_streak[cid] = 0
        if SYSTEM_LOG_RE.search(txt):
            record_hit("style_leaks", "命中系统日志腔")
        if len(TIME_RE.findall(txt)) >= 2:
            record_hit("style_leaks", "单条含 2 个以上时间点")
        if LABEL_LINE_RE.search(txt):
            record_hit("style_leaks", "命中名目冒号骨架")

        # (e) 定时任务整点/半点整分
        if ("job" in flow or "watch" in flow or "weekly" in flow or "morning" in flow) and dt.minute in (0, 30):
            record_hit("exact_minute_cron", f"落在 {dt.strftime('%H:%M')}")

        # (f) 撤回统计
        if s["recalled_at"]:
            recalls_by_chat[cid].append((ts, rec, private))

    for minute, lst in by_minute.items():
        chats = {x[0] for x in lst}
        if len(chats) >= 2:
            has_private = any(x[2] for x in lst)
            if has_private:
                private_counts["same_minute_multi"] += 1
            hits["same_minute_multi"].append({
                "at": minute[5:],
                "chats": [x[1] for x in lst if not x[2]] + (["隐私会话"] if has_private else []),
                "count": len(chats),
            })

    for cid, lst in recalls_by_chat.items():
        if len(lst) >= 2:
            lst.sort(key=lambda x: x[0])
            for i in range(1, len(lst)):
                if lst[i][0] - lst[i - 1][0] <= 120:
                    if lst[i][2]:
                        private_counts["rapid_recall_or_edit"] += 1
                    else:
                        hits["rapid_recall_or_edit"].append(dict(lst[i][1], reason="2 分钟内连续撤回"))

    # 3. 在办空转 / 开发需求积压 / 候选能力
    stale_todos = []
    try:
        for t in todos.listing(include_closed=False, limit=200):
            if (t.get("checks") or 0) >= 5 and not t.get("parked_at"):
                stale_todos.append({
                    "id": t["id"], "for_name": t["for_name"], "checks": t["checks"],
                    "title": t["title"][:45], "waiting_on": (t.get("waiting_on") or "")[:30],
                    "next_bj": t.get("next_bj") or "",
                })
    except Exception:
        pass

    open_devs = []
    try:
        for d in devreq.listing(include_closed=False, limit=100):
            age_h = int((now - (d.get("created_at") or now)) // 3600)
            open_devs.append({
                "id": d["id"], "status": d["status"], "status_label": d["status_label"],
                "system": d["system"], "hits": d.get("hits") or 1, "age_hours": age_h,
                "title": d["title"][:45],
            })
    except Exception:
        pass

    pending_abilities = 0
    try:
        pending_abilities = c.execute("SELECT COUNT(*) FROM abilities WHERE status='candidate'").fetchone()[0]
    except Exception:
        pass

    # 4. 下一年法定节假日表提醒（每年 11 月起检查）
    now_dt = datetime.datetime.fromtimestamp(now, BJ)
    next_year_missing = now_dt.month >= 11 and not workhours.is_known_year(now_dt.year + 1)

    total_unhuman = sum(len(v) for v in hits.values()) + sum(private_counts.values())
    return {
        "since_bj": datetime.datetime.fromtimestamp(since, BJ).strftime("%Y-%m-%d %H:%M"),
        "now_bj": now_dt.strftime("%Y-%m-%d %H:%M"),
        "health": health,
        "unhuman_total": total_unhuman,
        "unhuman": hits,
        "private_unhuman_counts": dict(private_counts),
        "stale_todos": stale_todos,
        "open_devs": open_devs,
        "pending_abilities": pending_abilities,
        "next_year_workday_missing": (now_dt.year + 1) if next_year_missing else None,
    }


def format_report(data):
    """人类 / Claude 带教易读的紧凑摘要"""
    h = data["health"]
    lines = [
        f"# Odo 带教审计（{data['since_bj']} ～ {data['now_bj']} 北京时间）",
        "",
        f"## 健康：共 {h['runs']} 轮｜失败 {h['failed']}（超时 {h['timeout']}，429 {h['busy_429']}）｜20 分钟兜底 {h['overdue_alerts']} 次",
    ]
    if h["top_failed_tools"]:
        lines.append("- 出错命令：" + "，".join(f"{x['tool']} {x['failed']}/{x['calls']}" for x in h["top_failed_tools"][:6]))
    if h["slow_runs"]:
        lines.append("- 慢轮次（≥300s）：" + "，".join(f"{x['kind']}/{x['subject'] or '-'} {x['secs']}s" for x in h["slow_runs"][:5]))

    lines += ["", f"## 人做不到的：共命中 {data['unhuman_total']} 条"]
    if data["unhuman_total"] == 0:
        lines.append("- 无")
    else:
        for k, v in data["unhuman"].items():
            if not v:
                continue
            lines.append(f"- **{k}**（{len(v)} 条）：")
            for item in v[:8]:
                extra = f"（{item['reason']}）" if item.get("reason") else ""
                prev = f"「{item['preview']}」" if item.get("preview") else ""
                who = item.get("chat") or ",".join(item.get("chats") or [])
                lines.append(f"  - {item.get('at', '')} {who}{extra} {prev}".rstrip())
        if data["private_unhuman_counts"]:
            lines.append("- **隐私会话（仅计数）**：" + "，".join(f"{k} {n} 条" for k, n in data["private_unhuman_counts"].items()))

    lines += ["", f"## 队列卫生：空转在办 {len(data['stale_todos'])} 条｜未闭环开发 {len(data['open_devs'])} 条｜待审能力 {data['pending_abilities']} 条"]
    for t in data["stale_todos"][:8]:
        lines.append(f"- 空转在办 #{t['id']}（已查 {t['checks']} 次，{t['for_name']}）：{t['title']}｜等 {t['waiting_on']}｜下次 {t['next_bj']}")
    for d in data["open_devs"][:8]:
        lines.append(f"- 开发 #{d['id']} [{d['status_label']}]（{d['age_hours']}h，{d['hits']} 次要）：{d['title']}")
    if data["next_year_workday_missing"]:
        lines.append(f"- ⚠️ {data['next_year_workday_missing']} 年法定节假日表尚未补进 odo/workhours.py")
    return "\n".join(lines)


def main(args):
    res = audit(since_ts=getattr(args, "since", None), hours=getattr(args, "hours", 24))
    if getattr(args, "json", False):
        return json.dumps(res, ensure_ascii=False, indent=1)
    return format_report(res)
