"""本机 Codex 智力 / 降智监控。

三盏灯分开判，互不掩盖（题太简单弱模型也满分、断网也算「降智」都不行）：
- 连通：代理通不通、限流、首字、流式有没有被憋成整段。
- 路由：本次返回的模型，加代理日志 ~/.opencodex/usage.jsonl 里近 24 小时上游实际返回的模型
  （app-server 会话里的 model 只是把请求的模型抄回来，不能当证据）。
- 智力：题库 healthbank.py 每次抽一组，合并近几次的窗口跟固定基线比，规则见 healthjudge.py。
  样本不够就是「数据不足」，不给绿灯。
另单列「思考正好停在 516」的逐次占比，只作线索不定罪（不能把一轮里多次请求加总再看区间）。

工作日 09:00 / 12:00 / 15:00 / 18:00 各考一组；平台可手动考一组（light）或三组（deep，一次凑够窗口）。
某盏灯连续 2 次变红私聊主人一次，恢复后再说一次。

    python3 -m odo codex-health status                  # 平台摘要（服务端）
    python3 -m odo codex-health history --days 7        # 最近体检记录（服务端）
    python3 -m odo codex-health request [--mode deep]   # 记一条待体检请求（服务端）
    python3 -m odo codex-health run [--mode light|deep] # 本机立刻跑一次，不上报
    python3 -m odo codex-health calibrate [--rounds 12] # 本机重测基线写进 odo/healthbaseline.json（换主力模型后跑，确认没降智时跑）
"""
import datetime
import glob
import json
import os
import plistlib
import random
import re
import shutil
import socket
import sqlite3
import statistics
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import codexhome, healthbank, healthjudge, store

_BJ = datetime.timezone(datetime.timedelta(hours=8))
CODEX_HOME = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
REQ_KEY = "codex_health_req"
QUOTA_REQ_KEY = "codex_quota_req"
LIVE_KEY = "codex_live"
ALERT_KEY = "codex_health_alert"
POOL_ALERT_KEY = "codex_pool_alert"
POOL_LOW_REMAINING_PCT = 20.0
POOL_RECOVER_REMAINING_PCT = 35.0
OPENCODEX_CONFIG = os.path.expanduser(os.environ.get("ODO_OPENCODEX_CONFIG") or "~/.opencodex/config.json")
OPENCODEX_PLIST = os.path.expanduser("~/Library/LaunchAgents/com.opencodex.proxy.plist")
STALE = 10 * 60
QUOTA_REQ_STALE = 2 * 60
LIVE_PUSH_SECS = 60
LIVE_HEARTBEAT_SECS = 300
SCHEDULE_SLOTS = ("09:00", "12:00", "15:00", "18:00")
DEFAULT_MODEL = os.environ.get("ODO_CODEX_MODEL") or "gpt-6.3-astra"
DEFAULT_PROXY = os.environ.get("ODO_CODEX_PROXY") or "127.0.0.1:10100"   # 只有配了 OpenCodex 才有吐字速度等遥测

VERSION = 2
EXAM_EFFORT = "high"
# 题型和难度：实测能分开 astra high 与 low / medium / luna 的才留下
EXAM = (("寄存器程序", 60), ("约束组合", 18), ("路径计数", 18), ("发货流水", 150), ("大数乘法", 22))
ROUNDS = {"light": 1, "deep": 3}
EXAM_WORKERS = int(os.environ.get("ODO_HEALTH_WORKERS") or 2)  # 2 并发温和测，避免 5 并发像压力脚本、撞出 502
LIGHT_NAME = {"conn": "连通", "route": "路由", "mind": "智力"}
STATUS_NAME = {"ok": "正常", "warn": "预警", "bad": "异常", "none": "数据不足"}
PROXY_LOG = os.path.expanduser(os.environ.get("ODO_OPENCODEX_USAGE") or "~/.opencodex/usage.jsonl")
CUTOFF_TOKENS = 516  # 旧版 astra 上真出现过的截断点
TPS_WARN, TPS_BAD, TPS_MIN_SAMPLES = 30.0, 20.0, 10  # 纯吐字速度门槛（正常 55+ tok/s，暗标限速常跌到 12–28 tok/s）
LIMITED_WARN_PCT, LIMITED_MIN_HITS, RECENT_HOURS = 5.0, 10, 4  # 近 4h 429 占比预警（反映当下是否限流，不被半天前旧账拖住）

SCHEMA = """
CREATE TABLE IF NOT EXISTS codex_health (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at       INTEGER NOT NULL,
    mode             TEXT NOT NULL,
    trigger          TEXT NOT NULL,
    model            TEXT NOT NULL,
    served_model     TEXT,
    status           TEXT NOT NULL,
    score            INTEGER NOT NULL,
    summary          TEXT NOT NULL,
    quota_used_pct   REAL,
    quota_reset_at   INTEGER,
    safety_buf_hdr   INTEGER,
    safety_buf_model TEXT,
    stream_buffered  INTEGER,
    ttft_ms          INTEGER,
    reasoning_tokens INTEGER,
    logic_ok         INTEGER,
    fingerprint_ok   INTEGER,
    detail_json      TEXT
);
CREATE INDEX IF NOT EXISTS idx_codex_health_at ON codex_health(checked_at);
CREATE TABLE IF NOT EXISTS codex_quota_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            INTEGER NOT NULL,
    used_pct      REAL NOT NULL,
    reset_at      INTEGER,
    secondary_pct REAL,
    source        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_codex_quota_at ON codex_quota_log(at);
"""

_ready = False
_live_dirty = False
_last_live_push = 0.0
_last_live_sig = None


def db():
    global _ready
    c = store.db()
    if not _ready:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(codex_quota_log)").fetchall()}
        if "account_id" not in cols:
            c.execute("ALTER TABLE codex_quota_log ADD COLUMN account_id TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE INDEX IF NOT EXISTS idx_codex_quota_acc_at ON codex_quota_log(account_id, at)")
        _ready = True
    return c


def _bj_str(ts):
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(int(ts), _BJ).strftime("%m-%d %H:%M")


def _record_account_id(rec):
    if not isinstance(rec, dict):
        return "__main__"
    acc = (rec.get("detail") or {}).get("account") if isinstance(rec.get("detail"), dict) else None
    aid = (acc.get("id") if isinstance(acc, dict) else None) or rec.get("account_id")
    return str(aid) if aid else "__main__"


def _row_out(r):
    d = dict(r)
    d["checked_bj"] = _bj_str(d.get("checked_at"))
    d["quota_reset_bj"] = _bj_str(d.get("quota_reset_at")) if d.get("quota_reset_at") else ""
    raw = d.pop("detail_json", None)
    try:
        d["detail"] = json.loads(raw) if raw else {}
    except ValueError:
        d["detail"] = {}
    acc = d["detail"].get("account") if isinstance(d["detail"], dict) else None
    aid = (acc.get("id") if isinstance(acc, dict) else None) or "__main__"
    d["account_id"] = str(aid)
    d["account_label"] = (acc.get("label") if isinstance(acc, dict) else None) or ("main" if d["account_id"] == "__main__" else d["account_id"])
    d["account_egress"] = (acc.get("egress") if isinstance(acc, dict) else None) or ""
    return d


# ---- 服务端：记录、查询、平台一键触发请求 ----
def save(record):
    c = db()
    now = int(record.get("checked_at") or time.time())
    detail = record.get("detail")
    if isinstance(detail, dict) and detail.get("v") == VERSION:
        record = _with_mind(record, now)
        detail = record["detail"]
    detail_json = json.dumps(detail, ensure_ascii=False) if isinstance(detail, (dict, list)) else (record.get("detail_json") or "{}")
    cur = c.execute(
        """INSERT INTO codex_health(
               checked_at, mode, trigger, model, served_model, status, score, summary,
               quota_used_pct, quota_reset_at, safety_buf_hdr, safety_buf_model,
               stream_buffered, ttft_ms, reasoning_tokens, logic_ok, fingerprint_ok, detail_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            now,
            record.get("mode") or "light",
            record.get("trigger") or "manual",
            record.get("model") or DEFAULT_MODEL,
            record.get("served_model"),
            record.get("status") or "warn",
            int(record.get("score") if record.get("score") is not None else 0),
            (record.get("summary") or "")[:400],
            record.get("quota_used_pct"),
            record.get("quota_reset_at"),
            None if record.get("safety_buf_hdr") is None else (1 if record.get("safety_buf_hdr") else 0),
            record.get("safety_buf_model"),
            None if record.get("stream_buffered") is None else (1 if record.get("stream_buffered") else 0),
            record.get("ttft_ms"),
            record.get("reasoning_tokens"),
            None if record.get("logic_ok") is None else (1 if record.get("logic_ok") else 0),
            None if record.get("fingerprint_ok") is None else (1 if record.get("fingerprint_ok") else 0),
            detail_json,
        ),
    )
    row = c.execute("SELECT * FROM codex_health WHERE id=?", (cur.lastrowid,)).fetchone()
    out = _row_out(row)
    if out.get("quota_used_pct") is not None or (out["detail"] or {}).get("proxy"):
        save_live({
            "observed_at": now,
            "source": "exam",
            "model": out.get("model"),
            "served_model": out.get("served_model"),
            "quota_used_pct": out.get("quota_used_pct"),
            "quota_reset_at": out.get("quota_reset_at"),
            "proxy": (out["detail"] or {}).get("proxy"),
        }, now=now)
    return out


def listing(days=7, limit=80):
    cut = int(time.time() - days * 86400)
    rows = db().execute(
        "SELECT * FROM codex_health WHERE checked_at>=? ORDER BY checked_at DESC, id DESC",
        (cut,),
    ).fetchall()
    out = [_row_out(r) for r in rows]
    return [d for d in out if d["detail"].get("v") == VERSION][:limit]  # 旧口径的记录（100 分那批）不再展示


def _with_mind(record, now):
    """把这次的题和同模型、同账号前几次的题并成窗口判智力灯，再定总状态（不同账号不混滑窗）。"""
    detail = dict(record["detail"])
    items = list(detail.get("exam") or [])
    target_acc = _record_account_id(record)
    for d in listing(days=healthjudge.WINDOW_SECS / 86400):
        if d["model"] == record.get("model") and _record_account_id(d) == target_acc and d["checked_at"] <= now:
            items += d["detail"].get("exam") or []
    mind = healthjudge.judge(items, healthjudge.load_baseline(record.get("model"), EXAM_EFFORT))
    lights = dict(detail.get("lights") or {}, mind=mind)
    detail["lights"] = lights
    status = worst(lights)
    return dict(record, detail=detail, status=status, summary=summarize(lights),
                score=round(100 * mind["correct"] / mind["n"]) if mind.get("correct") is not None else 0)


def worst(lights):
    """总状态：取最差的一盏；智力数据不足时，其他都绿也只算「数据不足」。"""
    st = [x.get("status") for x in lights.values()]
    for k in ("bad", "warn", "none"):
        if k in st:
            return k
    return "ok"


def summarize(lights):
    return " · ".join(f"{LIGHT_NAME[k]}{STATUS_NAME.get(lights[k]['status'], '')}" for k in LIGHT_NAME if k in lights)


def passive_summary(hours=24):
    """汇总近 N 小时真实代回（agent_runs）的被动遥测指标与按任务类型消耗分布。"""
    try:
        from . import runs
        now = int(time.time())
        cut = now - int(hours * 3600)
        rows = [dict(r) for r in runs.db().execute(
            """SELECT id, kind, model, served_model, effort, status, code, stop_reason,
                      usage_in, usage_cached, usage_out, usage_reasoning,
                      ttft_ms, stream_chunks, requests, shell_calls, shell_failed, started_at, ended_at
               FROM agent_runs WHERE started_at>=? AND executor='codex'
               ORDER BY started_at DESC LIMIT 500""",
            (cut,),
        ).fetchall()]
    except Exception:
        now = int(time.time())
        rows = []

    total = len(rows)
    reasoning_vals = []
    cache_in = 0
    cache_hit = 0
    total_out = 0
    ttfts = []
    unstreamed = 0
    busy = 0
    failed = 0
    running = 0
    by_model = {}
    by_kind_map = {}

    for r in rows:
        m = r.get("model") or ""
        if m:
            by_model[m] = by_model.get(m, 0) + 1
        st = r.get("status")
        if st == "running" and (now - int(r.get("started_at") or 0)) <= 1800:
            running += 1
        elif st == "busy" or r.get("stop_reason") == "busy":
            busy += 1
        elif st not in ("done", "running", None) or (r.get("code") not in (0, None)):
            failed += 1
        uin = int(r.get("usage_in") or 0)
        uc = int(r.get("usage_cached") or 0)
        uout = int(r.get("usage_out") or 0)
        total_out += uout
        if uin > 0:
            cache_in += uin
            cache_hit += uc
        k = (r.get("kind") or "其他").strip() or "其他"
        bk = by_kind_map.setdefault(k, {"kind": k, "runs": 0, "usage_in": 0, "uncached": 0, "usage_out": 0})
        bk["runs"] += 1
        bk["usage_in"] += uin
        bk["uncached"] += max(0, uin - uc)
        bk["usage_out"] += uout
        ur = r.get("usage_reasoning")
        if ur is not None and int(ur) > 0:
            reasoning_vals.append(int(ur))
        tt = r.get("ttft_ms")
        if tt is not None and int(tt) > 0:
            ttfts.append(int(tt))
        sc = r.get("stream_chunks")
        if sc is not None and int(sc) <= 1 and uout >= 120 and (tt or 0) >= 6000:
            unstreamed += 1

    kind_sorted = sorted(by_kind_map.values(), key=lambda x: (-x["usage_in"], -x["runs"]))
    total_kind_in = sum(x["usage_in"] for x in kind_sorted)
    by_kind = []
    for x in kind_sorted[:4]:
        pct = round(x["usage_in"] * 100 / total_kind_in) if total_kind_in else round(x["runs"] * 100 / max(total, 1))
        by_kind.append(dict(x, pct=pct))
    if len(kind_sorted) > 4:
        rest = kind_sorted[4:]
        ru = sum(x["usage_in"] for x in rest)
        by_kind.append({
            "kind": "其他",
            "runs": sum(x["runs"] for x in rest),
            "usage_in": ru,
            "uncached": sum(x["uncached"] for x in rest),
            "usage_out": sum(x["usage_out"] for x in rest),
            "pct": max(0, 100 - sum(x["pct"] for x in by_kind)) if total_kind_in else 0,
        })

    return {
        "hours": hours,
        "runs": total,
        "running_runs": running,
        "avg_reasoning": round(sum(reasoning_vals) / len(reasoning_vals)) if reasoning_vals else None,
        "cache_pct": round(cache_hit * 100 / cache_in) if cache_in else None,
        "total_in": cache_in,
        "total_uncached": max(0, cache_in - cache_hit),
        "total_out": total_out,
        "avg_ttft_ms": round(sum(ttfts) / len(ttfts)) if ttfts else None,
        "unstreamed_runs": unstreamed,
        "busy_runs": busy,
        "failed_runs": failed,
        "by_model": by_model,
        "by_kind": by_kind,
    }


def req_status(now=None):
    s = store.get_meta(REQ_KEY) or {}
    now = int(now or time.time())
    if s.get("status") in ("waiting", "running") and now - int(s.get("requested_at") or 0) > STALE:
        s = dict(s, status="failed", text="Mac 上的代回进程 10 分钟没报体检结果，再点一次试试")
    return s


def _on_mac():
    from . import hubauth
    return not hubauth.enabled() and os.path.exists(os.path.join(CODEX_HOME, "config.toml"))


def request(mode="light", model=None, now=None):
    """平台点「立即体检 / 深度体检」：记一条请求，Mac 15 秒内领走。"""
    from . import pending
    mode = "deep" if mode == "deep" else "light"
    now = int(now or time.time())
    cur = req_status(now)
    if cur.get("status") in ("waiting", "running"):
        return cur
    label = "考三组" if mode == "deep" else "考一组"
    s = {
        "id": uuid.uuid4().hex[:12],
        "mode": mode,
        "model": model or "",
        "status": "waiting",
        "requested_at": now,
        "text": f"已发给 Mac（{label}），15 秒内开始",
    }
    age = pending.heartbeat_age(now)
    if not _on_mac() and (age is None or age > pending.HEARTBEAT_STALE):
        s["text"] = ("Mac 上的代回进程" + (f" {age // 60} 分钟没来了" if age is not None else "还没来过")
                     + "，它一回来就会执行体检")
    store.set_meta(REQ_KEY, s)
    if _on_mac():
        import threading
        threading.Thread(target=_run_here, args=(s["id"], mode, model or None), daemon=True).start()
    return s


def _run_here(rid, mode, model):
    take()
    try:
        res = run_local(mode=mode, trigger="manual", model=model)
        saved = save(res)
        finish(rid, True, saved["summary"], record_id=saved["id"])
    except Exception as e:
        finish(rid, False, f"体检出错：{e}")


def take(now=None):
    now = int(now or time.time())
    s = store.get_meta(REQ_KEY) or {}
    if s.get("status") != "waiting":
        return None
    label = "三组" if s.get("mode") == "deep" else "一组"
    s = dict(s, status="running", taken_at=now, text=f"Mac 正在考{label}…")
    store.set_meta(REQ_KEY, s)
    return s


def finish(rid, ok, text, record_id=None, now=None):
    s = store.get_meta(REQ_KEY) or {}
    if s.get("id") != rid:
        return None
    s = dict(s, status="done" if ok else "failed", text=text, record_id=record_id, finished_at=int(now or time.time()))
    store.set_meta(REQ_KEY, s)
    return s


def _same_cycle(a, b):
    """上游 reset_at 常有几秒钟漂移（按 now + 剩余秒数算），10 分钟内视为同一重置周期。"""
    if not a or not b:
        return True
    return abs(int(a) - int(b)) <= 600


# ---- 实时额度与代理遥测（独立于智力考题，0 考题自动同步 + 一键刷新） ----
def save_live(snap, now=None):
    """存一条最新实时遥测（额度 + 代理统计），并在额度变化或跨小时时记进 codex_quota_log 供趋势折线用。"""
    if not isinstance(snap, dict):
        return store.get_meta(LIVE_KEY) or {}
    c = db()
    now = int(now or time.time())
    prev = dict(store.get_meta(LIVE_KEY) or {})
    merged = dict(prev)
    merged["updated_at"] = now
    for k in ("model", "served_model", "proxy", "pool"):
        if snap.get(k) is not None:
            merged[k] = snap[k]

    inc_pct = _opt_float(snap.get("quota_used_pct"))
    inc_obs = _opt_int(snap.get("observed_at")) or now
    prev_obs = _opt_int(prev.get("observed_at")) or 0
    inc_reset = _opt_int(snap.get("quota_reset_at"))
    inc_src = snap.get("source") or "rollout"
    multi_pool_live = isinstance(merged.get("pool"), dict) and len(merged["pool"].get("accounts") or []) >= 2
    # 多号池已启用时，单次 exam/rollout 的单号响应头不覆盖全池汇总额度
    allow_agg_update = not (multi_pool_live and inc_src not in ("pool", "pool-refresh"))
    # 新观测时间不早于旧值、或是主动刷新 / 号池汇总 / 周期重置，才更新额度，防止旧 rollout 覆盖刚手动刷新的值
    if allow_agg_update and inc_pct is not None and (
        prev.get("quota_used_pct") is None
        or inc_obs >= prev_obs
        or inc_src in ("probe", "pool", "pool-refresh")
        or (inc_reset and not _same_cycle(inc_reset, prev.get("quota_reset_at")))
    ):
        merged["quota_used_pct"] = inc_pct
        if inc_reset:
            merged["quota_reset_at"] = inc_reset
        if snap.get("quota_window_mins") is not None:
            merged["quota_window_mins"] = _opt_int(snap.get("quota_window_mins"))
        sec_pct = _opt_float(snap.get("secondary_used_pct"))
        if sec_pct is not None:
            merged["secondary_used_pct"] = sec_pct
            if snap.get("secondary_reset_at"):
                merged["secondary_reset_at"] = _opt_int(snap.get("secondary_reset_at"))
            if snap.get("secondary_window_mins") is not None:
                merged["secondary_window_mins"] = _opt_int(snap.get("secondary_window_mins"))
        merged["observed_at"] = inc_obs
        merged["source"] = inc_src

        last = c.execute(
            "SELECT at, used_pct, reset_at FROM codex_quota_log WHERE COALESCE(account_id, '')='' ORDER BY at DESC, id DESC LIMIT 1"
        ).fetchone()
        need_log = (
            last is None
            or abs(inc_pct - float(last["used_pct"])) >= 0.5
            or (inc_reset and not _same_cycle(inc_reset, last["reset_at"]))
            or (inc_obs - int(last["at"])) >= 3600
        )
        if need_log:
            c.execute(
                "INSERT INTO codex_quota_log(at, used_pct, reset_at, secondary_pct, source, account_id) VALUES(?,?,?,?,?,?)",
                (inc_obs, inc_pct, inc_reset or merged.get("quota_reset_at"), merged.get("secondary_used_pct"), inc_src, ""),
            )
            c.execute("DELETE FROM codex_quota_log WHERE at < ?", (now - 14 * 86400,))

    # 同时按账号单独记一份去重后的消耗点，供前端切单账号视角画专属折线
    if isinstance(snap.get("pool"), dict):
        p_obs = _opt_int(snap["pool"].get("observed_at")) or inc_obs
        for acc in snap["pool"].get("accounts") or []:
            if not isinstance(acc, dict) or not acc.get("id"):
                continue
            a_pct = _opt_float(acc.get("weekly_used_pct"))
            if a_pct is None:
                continue
            aid = str(acc["id"])
            a_rst = _opt_int(acc.get("weekly_reset_at"))
            a_sec = _opt_float(acc.get("five_hour_used_pct"))
            last_a = c.execute(
                "SELECT at, used_pct, reset_at FROM codex_quota_log WHERE account_id=? ORDER BY at DESC, id DESC LIMIT 1",
                (aid,),
            ).fetchone()
            need_a = (
                last_a is None
                or abs(a_pct - float(last_a["used_pct"])) >= 0.5
                or (a_rst and not _same_cycle(a_rst, last_a["reset_at"]))
                or (p_obs - int(last_a["at"])) >= 3600
            )
            if need_a:
                c.execute(
                    "INSERT INTO codex_quota_log(at, used_pct, reset_at, secondary_pct, source, account_id) VALUES(?,?,?,?,?,?)",
                    (p_obs, a_pct, a_rst, a_sec, inc_src, aid),
                )
        c.execute("DELETE FROM codex_quota_log WHERE at < ?", (now - 14 * 86400,))

    store.set_meta(LIVE_KEY, merged)
    return merged


def quota_history(days=7, limit=96, now=None, account_id=""):
    """近 N 天额度变化点（account_id='' 为全池/总览，传账号 ID 返回该账号专属曲线）。"""
    c = db()
    now = int(now or time.time())
    cut = now - int(days * 86400)
    aid = str(account_id or "")
    if aid:
        rows = c.execute(
            "SELECT at, used_pct, reset_at, secondary_pct, source FROM codex_quota_log WHERE at>=? AND account_id=? ORDER BY at ASC, id ASC",
            (cut, aid),
        ).fetchall()
    else:
        rows = c.execute(
            "SELECT at, used_pct, reset_at, secondary_pct, source FROM codex_quota_log WHERE at>=? AND COALESCE(account_id, '')='' ORDER BY at ASC, id ASC",
            (cut,),
        ).fetchall()
    pts = [
        {"at": int(r["at"]), "bj": _bj_str(r["at"]), "pct": float(r["used_pct"]),
         "reset_at": r["reset_at"], "secondary_pct": r["secondary_pct"], "source": r["source"]}
        for r in rows
    ]
    if not aid and len(pts) < 2:
        hrows = c.execute(
            "SELECT checked_at, quota_used_pct, quota_reset_at FROM codex_health WHERE checked_at>=? AND quota_used_pct IS NOT NULL ORDER BY checked_at ASC",
            (cut,),
        ).fetchall()
        seen = {p["at"] for p in pts}
        for r in hrows:
            ts = int(r["checked_at"])
            if ts not in seen:
                pts.append({"at": ts, "bj": _bj_str(ts), "pct": float(r["quota_used_pct"]),
                            "reset_at": r["quota_reset_at"], "secondary_pct": None, "source": "exam"})
        pts.sort(key=lambda x: x["at"])
    if len(pts) > limit:
        step = (len(pts) - 1) / float(limit - 1)
        pts = [pts[round(i * step)] for i in range(limit)]
    return pts


def _live_view(latest, series, now=None):
    """拼出前端可直接渲染的实时状态对象（无实时上报时兜底回退到最近一次体检）。"""
    now = int(now or time.time())
    raw = dict(store.get_meta(LIVE_KEY) or {})
    if raw.get("quota_used_pct") is None and latest and latest.get("quota_used_pct") is not None:
        raw["quota_used_pct"] = latest["quota_used_pct"]
        raw["quota_reset_at"] = latest.get("quota_reset_at")
        raw["observed_at"] = latest.get("checked_at")
        raw["source"] = "exam"
    if not raw.get("proxy") and latest and (latest.get("detail") or {}).get("proxy"):
        raw["proxy"] = latest["detail"]["proxy"]
    if not raw.get("model"):
        raw["model"] = (latest or {}).get("model") or DEFAULT_MODEL
    if not raw.get("served_model"):
        raw["served_model"] = (latest or {}).get("served_model")

    pct = _opt_float(raw.get("quota_used_pct"))
    reset_at = _opt_int(raw.get("quota_reset_at"))
    win_mins = _opt_int(raw.get("quota_window_mins"))
    cycle_secs = (win_mins * 60) if win_mins else 7 * 86400

    # 今日增量（北京时间 00:00 至今，同一重置周期内）
    today_delta = None
    if pct is not None:
        bj_now = datetime.datetime.fromtimestamp(now, _BJ)
        day_start = int(bj_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        same_cycle = [p for p in series if _same_cycle(p.get("reset_at"), reset_at)]
        before = [p for p in same_cycle if p["at"] < day_start]
        today_pts = [p for p in same_cycle if p["at"] >= day_start]
        base_pct = before[-1]["pct"] if before else (today_pts[0]["pct"] if today_pts else None)
        if base_pct is not None:
            today_delta = round(max(0.0, pct - base_pct), 1)

    cycle_elapsed_pct = None
    if reset_at and reset_at > now and cycle_secs > 0:
        elapsed = cycle_secs - (reset_at - now)
        cycle_elapsed_pct = max(0, min(100, round(elapsed * 100 / cycle_secs)))

    raw["updated_bj"] = _bj_str(raw.get("updated_at"))
    raw["observed_bj"] = _bj_str(raw.get("observed_at"))
    raw["quota_reset_bj"] = _bj_str(reset_at) if reset_at else ""
    raw["secondary_reset_bj"] = _bj_str(raw.get("secondary_reset_at")) if raw.get("secondary_reset_at") else ""
    raw["today_delta_pct"] = today_delta
    raw["cycle_elapsed_pct"] = cycle_elapsed_pct
    raw["age_sec"] = max(0, now - int(raw["observed_at"])) if raw.get("observed_at") else None
    if isinstance(raw.get("pool"), dict):
        pl = dict(raw["pool"])
        pl["next_reset_bj"] = _bj_str(pl.get("next_reset_at")) if pl.get("next_reset_at") else ""
        accs = []
        for a in pl.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            item = dict(a)
            item["weekly_reset_bj"] = _bj_str(item.get("weekly_reset_at")) if item.get("weekly_reset_at") else ""
            item["five_hour_reset_bj"] = _bj_str(item.get("five_hour_reset_at")) if item.get("five_hour_reset_at") else ""
            accs.append(item)
        pl["accounts"] = accs
        raw["pool"] = pl
    return raw


def quota_req_status(now=None):
    s = store.get_meta(QUOTA_REQ_KEY) or {}
    now = int(now or time.time())
    if s.get("status") in ("waiting", "running") and now - int(s.get("requested_at") or 0) > QUOTA_REQ_STALE:
        s = dict(s, status="failed", text="Mac 2 分钟没回额度结果，再点一次试试")
    return s


def request_quota(model=None, now=None):
    """平台点「刷新额度」（0 考题）：记一条请求，Mac 15 秒内领走。"""
    from . import pending
    now = int(now or time.time())
    cur = quota_req_status(now)
    if cur.get("status") in ("waiting", "running"):
        return cur
    s = {
        "id": uuid.uuid4().hex[:12],
        "model": model or "",
        "status": "waiting",
        "requested_at": now,
        "text": "已通知 Mac 刷新额度（不考题），15 秒内完成",
    }
    age = pending.heartbeat_age(now)
    if not _on_mac() and (age is None or age > pending.HEARTBEAT_STALE):
        s["text"] = ("Mac 上的代回进程" + (f" {age // 60} 分钟没来了" if age is not None else "还没来过")
                     + "，它一回来就会刷新额度")
    store.set_meta(QUOTA_REQ_KEY, s)
    if _on_mac():
        import threading
        threading.Thread(target=_run_quota_here, args=(s["id"], model or None), daemon=True).start()
    return s


def _run_quota_here(rid, model):
    take_quota()
    try:
        res = probe_quota_local(model=model)
        saved = save_live(res)
        pct = saved.get("quota_used_pct")
        txt = f"实时额度已更新：{round(pct)}%" if pct is not None else "代理已刷新，上游未返回额度头"
        finish_quota(rid, True, txt)
    except Exception as e:
        finish_quota(rid, False, f"刷新额度失败：{e}")


def take_quota(now=None):
    now = int(now or time.time())
    s = store.get_meta(QUOTA_REQ_KEY) or {}
    if s.get("status") != "waiting":
        return None
    s = dict(s, status="running", taken_at=now, text="Mac 正在读取实时额度…")
    store.set_meta(QUOTA_REQ_KEY, s)
    return s


def finish_quota(rid, ok, text, now=None):
    s = store.get_meta(QUOTA_REQ_KEY) or {}
    if s.get("id") != rid:
        return None
    s = dict(s, status="done" if ok else "failed", text=text, finished_at=int(now or time.time()))
    store.set_meta(QUOTA_REQ_KEY, s)
    return s


def dashboard(days=7, limit=80):
    now = int(time.time())
    checks = listing(days=days, limit=limit)
    latest = checks[0] if checks else None
    series = quota_history(days=days, now=now)
    live = _live_view(latest, series, now=now)
    model = (latest or {}).get("model") or live.get("model") or DEFAULT_MODEL
    base = healthjudge.load_baseline(model, EXAM_EFFORT) or {}
    medians = {f: v.get("median") for f, v in (base.get("families") or {}).items() if v.get("median")}
    series_by_acc = {}
    if isinstance(live.get("pool"), dict):
        for acc in live["pool"].get("accounts") or []:
            aid = acc.get("id")
            if aid:
                series_by_acc[aid] = quota_history(days=days, now=now, account_id=aid)
    return {
        "overall": latest["status"] if latest else "none",
        "lights": (latest["detail"].get("lights") or {}) if latest else {},
        "latest": latest,
        "live": live,
        "quota_series": series,
        "quota_series_by_account": series_by_acc,
        "quota_req": quota_req_status(now),
        "baseline_medians": medians,
        "req": req_status(now),
        "checks": checks,
        "passive": passive_summary(24),
        "schedule_slots": list(SCHEDULE_SLOTS),
    }


# ---- Mac 本机：读 rollout 遥测 & 环境检查 ----
def read_rollout_meta(thread_id, home=codexhome.HOME):
    """从 Odo 的 Codex 目录（codexhome.py）的 state_5.sqlite 找到该 thread 的 rollout，提取最后一轮真实 model 和 reasoning_output_tokens。"""
    if not thread_id:
        return {}
    src = os.path.join(home, "state_5.sqlite")
    if not os.path.exists(src):
        return {}
    tmp = tempfile.mkdtemp(prefix="odo-health-ro-")
    rollout = None
    try:
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(src + suf):
                shutil.copy(src + suf, os.path.join(tmp, "s.sqlite" + suf))
        con = sqlite3.connect(os.path.join(tmp, "s.sqlite"))
        row = con.execute("SELECT rollout_path FROM threads WHERE id=?", (thread_id,)).fetchone()
        con.close()
        rollout = row[0] if row else None
    except (OSError, sqlite3.Error):
        rollout = None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not rollout:
        return {}
    if not os.path.exists(rollout):
        alt = glob.glob(os.path.join(home, "archived_sessions", "**", os.path.basename(rollout)), recursive=True)
        rollout = alt[0] if alt else None
    if not rollout or not os.path.exists(rollout):
        return {}
    model, reasoning, quota_pct, quota_reset = None, 0, None, None
    try:
        with open(rollout, encoding="utf-8") as f:
            for line in f:
                if '"turn_context"' in line:
                    try:
                        o = json.loads(line)
                        if o.get("type") == "turn_context":
                            m = (o.get("payload") or {}).get("model")
                            if m:
                                model = m
                    except ValueError:
                        pass
                elif '"token_count"' in line:
                    try:
                        o = json.loads(line)
                        p = o.get("payload") or {}
                        if p.get("type") == "token_count":
                            tot = ((p.get("info") or {}).get("total_token_usage") or {})
                            if tot.get("reasoning_output_tokens") is not None:
                                reasoning = int(tot["reasoning_output_tokens"])
                            pri = ((p.get("rate_limits") or {}).get("primary") or {})
                            if pri.get("used_percent") is not None:
                                quota_pct = float(pri["used_percent"])
                            if pri.get("resets_at"):
                                quota_reset = int(pri["resets_at"])
                    except (ValueError, TypeError):
                        pass
    except OSError:
        return {}
    out = {}
    if model:
        out["served_model"] = model
    if reasoning:
        out["usage_reasoning"] = reasoning
    if quota_pct is not None:
        out["quota_used_pct"] = quota_pct
    if quota_reset:
        out["quota_reset_at"] = quota_reset
    return out


def _iso_ts(val):
    if not val or not isinstance(val, str):
        return None
    try:
        return int(datetime.datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _tail_quota_from_rollout(path, max_bytes=262_144):
    """只读单个 rollout jsonl 尾部，提取最新一条 token_count.rate_limits（0 额外消耗）。"""
    try:
        mtime = int(os.path.getmtime(path))
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - max_bytes)
            f.seek(start)
            if start:
                f.readline()
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    best = None
    for line in data.splitlines():
        if '"token_count"' not in line or '"rate_limits"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        p = o.get("payload") or {}
        if p.get("type") != "token_count":
            continue
        rl = p.get("rate_limits") or {}
        pri = rl.get("primary") or {}
        if pri.get("used_percent") is None:
            continue
        obs = _iso_ts(o.get("timestamp")) or mtime
        sec = rl.get("secondary") or {}
        rec = {
            "quota_used_pct": float(pri["used_percent"]),
            "quota_reset_at": _opt_int(pri.get("resets_at")),
            "quota_window_mins": _opt_int(pri.get("window_minutes")),
            "secondary_used_pct": _opt_float(sec.get("used_percent")) if sec else None,
            "secondary_reset_at": _opt_int(sec.get("resets_at")) if sec else None,
            "secondary_window_mins": _opt_int(sec.get("window_minutes")) if sec else None,
            "observed_at": obs,
        }
        if best is None or rec["observed_at"] >= best["observed_at"]:
            best = rec
    return best


def read_latest_quota(homes=None, max_files=12):
    """跨 ~/.codex-odo（代回）与 ~/.codex（主人本机对话）扫最新修改的 rollout，拿最新实时额度（0 token）。"""
    if homes is None:
        homes = (("rollout:odo", codexhome.HOME), ("rollout:user", codexhome.USER_HOME))
    candidates = []
    for src, home in homes:
        if not home or not os.path.isdir(home):
            continue
        for p in glob.glob(os.path.join(home, "sessions", "*", "*", "*", "*.jsonl")):
            try:
                candidates.append((os.path.getmtime(p), src, p))
            except OSError:
                pass
    candidates.sort(key=lambda x: x[0], reverse=True)
    best = None
    for _, src, path in candidates[:max_files]:
        rec = _tail_quota_from_rollout(path)
        if not rec:
            continue
        rec["source"] = src
        if best is None or rec["observed_at"] > best["observed_at"]:
            best = rec
    return best


def _find_ocx_bin(explicit=None):
    for cand in (explicit, os.environ.get("ODO_OCX_BIN"), shutil.which("ocx")):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    nvm_bins = sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/ocx")))
    for cand in reversed(nvm_bins):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _sanitize_proxy_url(raw):
    """把代理地址脱敏为 host:port（剥离 user:pass@、路径与参数，不落盘任何凭据）。"""
    if not raw or not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""
    if s.lower() == "direct":
        return "direct"
    try:
        u = urllib.parse.urlparse(s if "://" in s else "http://" + s)
    except ValueError:
        return ""
    host = u.hostname or ""
    if not host:
        return ""
    return f"{host}:{u.port}" if u.port else host


def _read_opencodex_meta(config_path=None, plist_path=None):
    """只读 OpenCodex 的非敏感路由与策略元信息（单账号 egress、logLabel 映射、策略、默认端口；不读任何密钥或明文邮箱）。"""
    meta = {
        "egress_by_id": {},
        "log_label_to_id": {},
        "strategy": None,
        "auto_switch_threshold": None,
        "preserve_signed_in": False,
        "default_proxy": "",
    }
    cfg_p = config_path or OPENCODEX_CONFIG
    try:
        with open(cfg_p, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    if isinstance(cfg, dict):
        meta["strategy"] = cfg.get("accountPoolStrategy") or None
        meta["auto_switch_threshold"] = _opt_int(cfg.get("autoSwitchThreshold"))
        meta["preserve_signed_in"] = bool(cfg.get("codexPreserveSignedInAccount"))
        for row in cfg.get("codexAccounts") or []:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            aid = str(row["id"])
            eg = row.get("egress") or {}
            px = _sanitize_proxy_url(eg.get("proxy") if isinstance(eg, dict) else "")
            if px:
                meta["egress_by_id"][aid] = px
            ll = str(row.get("logLabel") or "").strip()
            if ll:
                meta["log_label_to_id"][ll] = aid
        if cfg.get("proxy"):
            meta["default_proxy"] = _sanitize_proxy_url(cfg.get("proxy"))

    pl_p = plist_path or OPENCODEX_PLIST
    try:
        if os.path.isfile(pl_p):
            with open(pl_p, "rb") as f:
                pl = plistlib.load(f)
            env_vars = pl.get("EnvironmentVariables") or {}
            for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
                if env_vars.get(k):
                    px = _sanitize_proxy_url(env_vars[k])
                    if px:
                        meta["default_proxy"] = px
                        break
    except Exception:  # noqa: BLE001
        pass
    if not meta["default_proxy"]:
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
            if os.environ.get(k):
                meta["default_proxy"] = _sanitize_proxy_url(os.environ[k])
                if meta["default_proxy"]:
                    break
    return meta


def collect_pool_local(refresh=False, ocx_bin=None, config_path=None, plist_path=None, timeout=15):
    """本机 0 token 读取 OpenCodex 多账号号池状态（各号余量、重置时间、出口线路、健康状态与全池汇总）。"""
    ocx = _find_ocx_bin(ocx_bin)
    if not ocx:
        return None
    cmd = [ocx, "account", "list", "openai", "--quota", "--json"]
    if refresh:
        cmd.insert(-1, "--refresh")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    try:
        raw = json.loads(r.stdout)
    except ValueError:
        return None
    rows = raw.get("accounts") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or not rows:
        return None

    meta = _read_opencodex_meta(config_path=config_path, plist_path=plist_path)
    now = int(time.time())
    default_egress = f"{meta['default_proxy']} (默认)" if meta["default_proxy"] else "默认"
    accounts = []
    eligible_used = []
    reset_candidates = []
    active_label = ""

    for row in rows:
        if not isinstance(row, dict):
            continue
        aid = str(row.get("id") or "")
        slot_kind = str(row.get("slotKind") or "")
        is_main = aid == "__main__" or slot_kind == "native-main"
        raw_label = str(row.get("label") or "").strip()
        plan = str(row.get("plan") or "").strip()
        label = "main" if is_main and (not raw_label or raw_label.lower() == plan.lower()) else (raw_label or aid)
        q = row.get("quota") if isinstance(row.get("quota"), dict) else {}
        w_pct = _opt_float(q.get("weeklyPercent") if "weeklyPercent" in q else q.get("usedPercent"))
        w_reset = _opt_int(q.get("weeklyResetAt") if "weeklyResetAt" in q else q.get("resetAt"))
        fh_pct = _opt_float(q.get("fiveHourPercent") if "fiveHourPercent" in q else q.get("primaryPercent"))
        fh_reset = _opt_int(q.get("fiveHourResetAt") if "fiveHourResetAt" in q else q.get("primaryResetAt"))
        egress = default_egress if is_main else (meta["egress_by_id"].get(aid) or default_egress)
        paused = bool(row.get("paused"))
        needs_reauth = bool(row.get("needsReauth"))
        active = bool(row.get("active"))
        health = str(row.get("health") or "")
        if active:
            active_label = label
        accounts.append({
            "id": aid,
            "label": label,
            "email": str(row.get("email") or ""),  # ocx 已脱敏（如 a***b@example.com）
            "plan": plan,
            "slot_kind": slot_kind or ("native-main" if is_main else "pool"),
            "active": active,
            "paused": paused,
            "health": health,
            "needs_reauth": needs_reauth,
            "weekly_used_pct": round(w_pct, 1) if w_pct is not None else None,
            "weekly_reset_at": w_reset,
            "five_hour_used_pct": round(fh_pct, 1) if fh_pct is not None else None,
            "five_hour_reset_at": fh_reset,
            "egress": egress,
        })
        if not paused and not needs_reauth and w_pct is not None:
            eligible_used.append(max(0.0, min(100.0, w_pct)))
        if w_reset:
            reset_candidates.append(w_reset)

    if not accounts:
        return None
    pool_used_pct = round(sum(eligible_used) / len(eligible_used), 1) if eligible_used else None
    pool_remaining_pct = round(max(0.0, 100.0 - pool_used_pct), 1) if pool_used_pct is not None else None
    remaining_units = round(sum(max(0.0, 100.0 - u) / 100.0 for u in eligible_used), 2) if eligible_used else None
    future_resets = [t for t in reset_candidates if t > now]
    next_reset = min(future_resets) if future_resets else (min(reset_candidates) if reset_candidates else None)
    return {
        "total_accounts": len(accounts),
        "eligible_accounts": len(eligible_used),
        "pool_used_pct": pool_used_pct,
        "pool_remaining_pct": pool_remaining_pct,
        "remaining_units": remaining_units,
        "next_reset_at": next_reset,
        "active_label": active_label,
        "strategy": meta["strategy"],
        "auto_switch_threshold": meta["auto_switch_threshold"],
        "preserve_signed_in": meta["preserve_signed_in"],
        "observed_at": now,
        "accounts": accounts,
    }


def collect_live_local(model=None, homes=None, proxy_path=None, include_pool=True):
    """本机 0 消耗采集：号池多账号额度 + 最新 rollout 额度 + 代理日志实时吐字速度 / 429 / 路由一致率。"""
    model = model or DEFAULT_MODEL
    out = {"model": model}
    q = read_latest_quota(homes=homes)
    if q:
        out.update(q)
    pool = collect_pool_local(refresh=False) if include_pool else None
    if pool:
        out["pool"] = pool
        if len(pool.get("accounts") or []) >= 2 and pool.get("pool_used_pct") is not None:
            # 多号模式以全池聚合消耗为准，避免切号时单线折线剧烈跳变
            out["quota_used_pct"] = pool["pool_used_pct"]
            if pool.get("next_reset_at"):
                out["quota_reset_at"] = pool["next_reset_at"]
            out["observed_at"] = pool["observed_at"]
            out["source"] = "pool"
        elif out.get("quota_used_pct") is None and pool.get("pool_used_pct") is not None:
            out["quota_used_pct"] = pool["pool_used_pct"]
            if pool.get("next_reset_at"):
                out["quota_reset_at"] = pool["next_reset_at"]
            out["observed_at"] = pool["observed_at"]
            out["source"] = "pool"
    px = proxy_stats(model, path=proxy_path)
    if px:
        out["proxy"] = px
        if px.get("swapped"):
            out["served_model"] = max(px["swapped"].items(), key=lambda x: x[1])[0]
        elif px.get("matched"):
            out["served_model"] = model
    return out


def probe_quota_local(model=None, home=CODEX_HOME, proxy_path=None):
    """主动零考题刷新：多号池优先走 ocx --quota --refresh（0 token 刷新全池）；单号或无 ocx 时走 1 词探针。"""
    model = model or DEFAULT_MODEL
    now = int(time.time())
    px = proxy_stats(model, path=proxy_path)
    pool = collect_pool_local(refresh=True)
    if pool and len(pool.get("accounts") or []) >= 2 and pool.get("pool_used_pct") is not None:
        return {
            "model": model,
            "served_model": (max(px["swapped"].items(), key=lambda x: x[1])[0] if px and px.get("swapped")
                             else (model if px and px.get("matched") else None)),
            "observed_at": pool.get("observed_at") or now,
            "source": "pool-refresh",
            "quota_used_pct": pool["pool_used_pct"],
            "quota_reset_at": pool.get("next_reset_at"),
            "pool": pool,
            "proxy": px,
        }

    info = _read_config_info(home)
    token, acct = _load_auth(home)
    r = _call_responses(info["base_url"], token, acct, model, "Reply: ok", effort="low", timeout=25)
    hdr = r.get("headers") or {}
    out = {
        "model": model,
        "served_model": r.get("served_model") or (model if px and px.get("matched") else None),
        "observed_at": now,
        "source": "probe",
        "proxy": px,
    }
    if pool:
        out["pool"] = pool
    if hdr.get("quota_used_pct") is not None:
        out["quota_used_pct"] = hdr["quota_used_pct"]
        out["quota_reset_at"] = hdr.get("quota_reset_at")
        out["quota_window_mins"] = hdr.get("quota_window_mins")
        out["secondary_used_pct"] = hdr.get("secondary_used_pct")
        out["secondary_reset_at"] = hdr.get("secondary_reset_at")
        out["secondary_window_mins"] = hdr.get("secondary_window_mins")
    else:
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "代理探测失败")
        q = read_latest_quota()
        if q:
            out.update(q)
    return out


def _read_config_info(home=CODEX_HOME):
    cfg = os.path.join(home, "config.toml")
    info = {"base_url": f"http://{DEFAULT_PROXY}/v1", "config_model": None, "config_effort": None, "location_on": None}
    try:
        text = open(cfg, encoding="utf-8").read()
        m = re.search(r'^\s*openai_base_url\s*=\s*"([^"]+)"', text, re.M)
        if m:
            info["base_url"] = m.group(1).rstrip("/")
        m = re.search(r'^\s*model\s*=\s*"([^"]+)"', text, re.M)
        if m:
            info["config_model"] = m.group(1)
        m = re.search(r'^\s*model_reasoning_effort\s*=\s*"([^"]+)"', text, re.M)
        if m:
            info["config_effort"] = m.group(1)
    except OSError:
        pass
    gs = os.path.join(home, ".codex-global-state.json")
    try:
        raw = json.load(open(gs, encoding="utf-8"))
        for k in ("locationEnabled", "location-enabled", "sendLocation", "shareLocation"):
            if k in raw:
                info["location_on"] = bool(raw[k])
                break
    except (OSError, ValueError):
        pass
    if os.environ.get("ODO_CODEX_BASE_URL"):
        info["base_url"] = os.environ["ODO_CODEX_BASE_URL"].rstrip("/")
    return info


def _load_auth(home=CODEX_HOME):
    p = os.path.join(home, "auth.json")
    try:
        d = json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    toks = d.get("tokens") or {}
    tok = toks.get("access_token") or d.get("OPENAI_API_KEY") or ""
    acct = toks.get("account_id") or ""
    return tok, acct


def _port_ok(base_url):
    from urllib.parse import urlparse
    u = urlparse(base_url)
    host = u.hostname or "127.0.0.1"
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False


# ---- 直连 Responses API 探针 ----
def _call_responses(base_url, token, account_id, model, prompt, effort="low", instructions="Follow instructions strictly.", timeout=60):
    url = base_url.rstrip("/") + "/responses"
    payload = {
        "model": model,
        "instructions": instructions,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
        "stream": True,
        "store": False,
        "reasoning": {"effort": effort},
    }
    hdrs = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    if account_id:
        hdrs["ChatGPT-Account-Id"] = account_id
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            h = {k.lower(): v for k, v in resp.headers.items()}
            text_parts = []
            text_chunks = 0
            ttft_ms = None
            served_model = None
            usage = {}
            completed = False
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                et = ev.get("type")
                if et == "response.created":
                    served_model = (ev.get("response") or {}).get("model") or served_model
                elif et == "response.output_text.delta":
                    delta = ev.get("delta") or ""
                    if delta:
                        text_parts.append(delta)
                        text_chunks += 1
                        if ttft_ms is None:
                            ttft_ms = int((time.time() - t0) * 1000)
                elif et == "response.completed":
                    completed = True
                    r = ev.get("response") or {}
                    served_model = r.get("model") or served_model
                    usage = r.get("usage") or {}
                    if not text_parts:
                        for item in r.get("output") or []:
                            for c in item.get("content") or []:
                                if c.get("text"):
                                    text_parts.append(c["text"])
            total_ms = int((time.time() - t0) * 1000)
            if ttft_ms is None:
                ttft_ms = total_ms
            od = usage.get("output_tokens_details") or {}
            return {
                "ok": True,
                "completed": completed,
                "status_code": resp.status,
                "headers": {
                    "quota_used_pct": _opt_float(h.get("x-codex-primary-used-percent")),
                    "quota_reset_at": _opt_int(h.get("x-codex-primary-reset-at")),
                    "quota_window_mins": _opt_int(h.get("x-codex-primary-window-minutes")),
                    "secondary_used_pct": _opt_float(h.get("x-codex-secondary-used-percent")),
                    "secondary_reset_at": _opt_int(h.get("x-codex-secondary-reset-at")),
                    "secondary_window_mins": _opt_int(h.get("x-codex-secondary-window-minutes")),
                    "safety_buf_hdr": (h.get("x-codex-safety-buffering-enabled") or "").lower() == "true",
                    "safety_buf_model": h.get("x-codex-safety-buffering-faster-model") or "",
                    "turn_state_len": len(h.get("x-codex-turn-state") or ""),
                },
                "served_model": served_model,
                "text": "".join(text_parts).strip(),
                "text_chunks": text_chunks,
                "ttft_ms": ttft_ms,
                "total_ms": total_ms,
                "stream_span_ms": max(0, total_ms - ttft_ms),
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "reasoning_tokens": int(od.get("reasoning_tokens") or 0),
            }
    except urllib.error.HTTPError as e:
        err_body = ""
        err_hdrs = {}
        try:
            eh = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
            if eh.get("x-codex-primary-used-percent") is not None:
                err_hdrs = {
                    "quota_used_pct": _opt_float(eh.get("x-codex-primary-used-percent")),
                    "quota_reset_at": _opt_int(eh.get("x-codex-primary-reset-at")),
                    "quota_window_mins": _opt_int(eh.get("x-codex-primary-window-minutes")),
                    "secondary_used_pct": _opt_float(eh.get("x-codex-secondary-used-percent")),
                    "secondary_reset_at": _opt_int(eh.get("x-codex-secondary-reset-at")),
                    "secondary_window_mins": _opt_int(eh.get("x-codex-secondary-window-minutes")),
                }
            err_body = e.read().decode("utf-8", "replace")[:260]
        except Exception:
            pass
        return {"ok": False, "status_code": e.code, "headers": err_hdrs, "error": f"HTTP {e.code}: {err_body}", "total_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "status_code": 0, "error": str(e), "total_ms": int((time.time() - t0) * 1000)}


def _opt_int(v):
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _opt_float(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _probe_stream(base_url, token, account_id, model):
    nonce = uuid.uuid4().hex[:6]
    prompt = f"[ID:{nonce}] Output integers 1 to 24, one per line. Nothing else."
    res = _call_responses(base_url, token, account_id, model, prompt, effort="low", timeout=45)
    if not res["ok"]:
        return res
    lines = [ln.strip() for ln in res["text"].splitlines() if ln.strip()]
    seq_ok = lines == [str(i) for i in range(1, 25)]
    # 流式是否被憋成整段：输出足够长但只收到 1 个文本分片，或耗时较长却几乎零流式跨度
    buffered = len(res["text"]) >= 25 and (
        res["text_chunks"] <= 1 or (res["total_ms"] >= 2500 and res["stream_span_ms"] < 60 and res["text_chunks"] <= 2)
    )
    res["seq_ok"] = seq_ok
    res["stream_buffered"] = buffered
    return res


def run_exam(base_url, token, account_id, model, rounds=1, exam=EXAM, effort=EXAM_EFFORT, rng=None, workers=EXAM_WORKERS):
    """考 rounds 组题。题目每次随机生成；接口报错的题 ok=None，不算答错。"""
    from concurrent.futures import ThreadPoolExecutor
    qs = [healthbank.make(f, n, rng) for _ in range(rounds) for f, n in exam]

    def one(q):
        r = _call_responses(base_url, token, account_id, model, q["prompt"], effort=effort, timeout=180)
        it = {"family": q["family"], "n": q["n"], "ms": r.get("total_ms")}
        if not r["ok"] or not r.get("completed"):
            return dict(it, ok=None, error=(r.get("error") or "回答没有正常结束")[:120])
        return dict(it, ok=healthbank.grade(r["text"], q["expected"]), reasoning=r["reasoning_tokens"], served=r["served_model"])

    with ThreadPoolExecutor(workers) as p:
        return list(p.map(one, qs))


def _resolve_usage_account(row, label_map):
    """把 usage.jsonl 单行归属到规范账号 ID（__main__ / chatgpt-...）；已删除旧号返回 None 不污染当前账号分桶。"""
    lbl = str(row.get("accountLogLabel") or "").strip()
    prov = str(row.get("provider") or "").strip()
    if not lbl and prov.startswith("openai-"):
        lbl = prov[len("openai-"):].strip()
    if lbl in ("", "main", "__main__"):
        return "__main__" if prov in ("", "openai", "openai-main") else None
    if label_map and lbl in label_map:
        return str(label_map[lbl])
    return None


def _new_proxy_bucket(hours):
    return {
        "out": {"hours": hours, "requests": 0, "matched": 0, "unknown": 0, "swapped": {}, "failed": 0, "limited": 0,
                "with_reasoning": 0, "cutoff": 0, "neighbors": 0},
        "tps_vals": [],
        "recent_tps": [],
        "recent_req": 0,
        "recent_lim": 0,
    }


def _feed_proxy_bucket(b, model, o, is_recent):
    out = b["out"]
    out["requests"] += 1
    if is_recent:
        b["recent_req"] += 1
    st = o.get("status") or 0
    if st == 429:
        out["limited"] += 1
        if is_recent:
            b["recent_lim"] += 1
    elif st >= 500:
        out["failed"] += 1
    sm = o.get("servedModel")
    if st == 200 and not sm:
        out["unknown"] += 1
    elif sm and sm != model:
        out["swapped"][sm] = out["swapped"].get(sm, 0) + 1
    elif sm and st == 200:  # 失败的（499/502…）就算日志带着模型名也不算一致
        out["matched"] += 1
    u = o.get("usage") or {}
    if st == 200:
        out_tok = int(u.get("outputTokens") or u.get("completionTokens") or 0)
        gs, lo = o.get("genStartMs"), o.get("lastOutputMs")
        if gs is not None and lo is not None and (lo - gs) > 500 and out_tok >= 50:
            tps = out_tok / ((lo - gs) / 1000.0)
            b["tps_vals"].append(tps)
            if is_recent:
                b["recent_tps"].append(tps)
    rt = u.get("reasoningOutputTokens")
    if rt:
        out["with_reasoning"] += 1
        out["cutoff"] += rt == CUTOFF_TOKENS
        out["neighbors"] += rt != CUTOFF_TOKENS and abs(rt - CUTOFF_TOKENS) <= 16


def _finish_proxy_bucket(b, recent_hours):
    out = b["out"]
    tps_vals, recent_tps = b["tps_vals"], b["recent_tps"]
    recent_req, recent_lim = b["recent_req"], b["recent_lim"]
    # 一个数值的次数远超左右 32 个相邻值的平均，才叫尖峰
    out["cutoff_spike"] = out["cutoff"] >= 5 and out["cutoff"] >= 5 * max(1.0, out["neighbors"] / 32)
    out["limited_pct"] = round(out["limited"] * 100 / out["requests"], 1) if out["requests"] else 0.0
    out["med_tps"] = round(statistics.median(tps_vals), 1) if tps_vals else None
    out["tps_samples"] = len(tps_vals)
    out["recent_hours"] = recent_hours
    out["recent_requests"] = recent_req
    out["recent_limited"] = recent_lim
    out["recent_limited_pct"] = round(recent_lim * 100 / recent_req, 1) if recent_req else 0.0
    out["recent_med_tps"] = round(statistics.median(recent_tps), 1) if recent_tps else None
    out["recent_tps_samples"] = len(recent_tps)
    return out


def proxy_stats(model, hours=24, path=None, now=None, max_bytes=80_000_000, label_map=None):
    """读代理日志尾部：近 hours 小时请求这个模型的总体与分账号（by_account）路由一致率、429 限流、纯吐字速度（tok/s）与 516 截断。"""
    path = path or PROXY_LOG
    now = now or time.time()
    recent_hours = min(RECENT_HOURS, hours)
    recent_cut = now - recent_hours * 3600
    if label_map is None:
        label_map = _read_opencodex_meta().get("log_label_to_id") or {}
    total_b = _new_proxy_bucket(hours)
    acc_bs = {}
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - max_bytes)
            f.seek(start)
            if start:
                f.readline()  # 半截的首行
            for raw in f:
                try:
                    o = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(o, dict) or o.get("requestedModel") != model:
                    continue
                ts_s = (o.get("timestamp") or 0) / 1000
                if ts_s < now - hours * 3600:
                    continue
                is_recent = ts_s >= recent_cut
                _feed_proxy_bucket(total_b, model, o, is_recent)
                aid = _resolve_usage_account(o, label_map)
                if aid:
                    ab = acc_bs.get(aid)
                    if ab is None:
                        ab = _new_proxy_bucket(hours)
                        acc_bs[aid] = ab
                    _feed_proxy_bucket(ab, model, o, is_recent)
    except OSError:
        return None
    out = _finish_proxy_bucket(total_b, recent_hours)
    out["by_account"] = {aid: _finish_proxy_bucket(ab, recent_hours) for aid, ab in acc_bs.items()}
    return out


def _detect_exam_account(model, started_ms, path=None, label_map=None, pool=None):
    """从本次体检时间段内的代理日志 + 号池状态，确定这组题实际落在了哪个账号上。"""
    path = path or PROXY_LOG
    if label_map is None:
        label_map = _read_opencodex_meta().get("log_label_to_id") or {}
    hits = {}
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - 2_000_000)
            f.seek(start)
            if start:
                f.readline()
            for raw in f:
                try:
                    o = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(o, dict) or o.get("requestedModel") != model:
                    continue
                if (o.get("timestamp") or 0) < started_ms - 2000:
                    continue
                aid = _resolve_usage_account(o, label_map)
                if aid:
                    hits[aid] = hits.get(aid, 0) + 1
    except OSError:
        pass
    picked_id = max(hits.items(), key=lambda x: x[1])[0] if hits else None
    accs = (pool.get("accounts") or []) if isinstance(pool, dict) else []
    if picked_id:
        for a in accs:
            if a.get("id") == picked_id:
                return {"id": picked_id, "label": a.get("label") or picked_id, "email": a.get("email") or "", "egress": a.get("egress") or ""}
        return {"id": picked_id, "label": "main" if picked_id == "__main__" else picked_id, "email": "", "egress": ""}
    for a in accs:
        if a.get("active"):
            aid = a.get("id") or "__main__"
            return {"id": aid, "label": a.get("label") or aid, "email": a.get("email") or "", "egress": a.get("egress") or ""}
    return {"id": "__main__", "label": "main", "email": "", "egress": ""}


def conn_light(stream, exam, proxy=None):
    errs = [i for i in exam if i["ok"] is None]
    if not stream.get("ok"):
        return {"status": "bad", "text": f"代理探测失败：{stream.get('error') or '未知错误'}"[:180]}
    if exam and len(errs) * 2 >= len(exam):
        return {"status": "bad", "text": f"{len(errs)}/{len(exam)} 题没答完：{errs[0].get('error')}"[:180]}
    base = f"首字 {stream['ttft_ms']}ms"
    status = "ok"
    why = []
    if proxy:
        tps = (proxy.get("recent_med_tps") if (proxy.get("recent_tps_samples") or 0) >= TPS_MIN_SAMPLES
               else proxy.get("med_tps") if (proxy.get("tps_samples") or 0) >= TPS_MIN_SAMPLES else None)
        if tps is not None:
            base += f" · 生成 {tps} tok/s"
            if tps < TPS_BAD:
                status = "bad"
                why.append(f"生成速度过慢（{tps} tok/s）")
            elif tps < TPS_WARN:
                status = "warn"
                why.append(f"生成偏慢（{tps} tok/s）")
        rlim = proxy.get("recent_limited") or 0
        rreq = proxy.get("recent_requests") or 0
        rpct = proxy.get("recent_limited_pct") or 0.0
        if rlim >= LIMITED_MIN_HITS and rpct >= LIMITED_WARN_PCT:
            if status == "ok":
                status = "warn"
            why.append(f"近 {proxy.get('recent_hours') or RECENT_HOURS}h 限流 {rlim}/{rreq}（{rpct}%）")
    if stream.get("stream_buffered"):
        if status == "ok":
            status = "warn"
        why.append("流式被憋成整段")
    if stream["ttft_ms"] > 15000:
        if status == "ok":
            status = "warn"
        why.append("首字偏慢")
    if errs:
        if status == "ok":
            status = "warn"
        why.append(f"{len(errs)} 题没答完")
    return {"status": status, "text": base + ("（" + "；".join(why) + "）" if why else "")}


def route_light(model, served, proxy):
    """served：这次检测里上游返回的模型集合。"""
    wrong = sorted(s for s in served if s and s != model)
    if wrong:
        return {"status": "bad", "text": f"请求 {model}，实际返回 {'、'.join(wrong)}"}
    if proxy and proxy["swapped"]:
        n = sum(proxy["swapped"].values())
        return {"status": "bad" if n >= 3 else "warn",
                "text": f"近 {proxy['hours']} 小时 {n}/{proxy['requests']} 次返回 {'、'.join(proxy['swapped'])}"}
    if not any(served) and not (proxy and proxy["matched"]):
        return {"status": "none", "text": "没拿到上游返回的模型"}
    if not proxy:
        return {"status": "ok", "text": "本次一致；读不到代理日志"}
    return {"status": "ok", "text": f"近 {proxy['hours']} 小时 {proxy['matched']}/{proxy['requests']} 次确认一致"
                                    + (f" · {proxy['unknown']} 次未知" if proxy["unknown"] else "")}


def probe_fallback_models(base_url, token, account_id, primary, candidates=None):
    """主模型连不上时，看兜底链前 2 个通不通（不比智力：备用模型没有基线）。"""
    if candidates is None:
        from . import codexreply
        candidates = codexreply._fallback_chain(primary)
    out = []
    for m in list(candidates)[:2]:
        sr = _probe_stream(base_url, token, account_id, m)
        out.append({"model": m, "ok": bool(sr.get("ok")), "served_model": sr.get("served_model"),
                    "ttft_ms": sr.get("ttft_ms"), "error": sr.get("error")})
    return out


def run_local(mode="light", trigger="manual", model=None, home=CODEX_HOME):
    """在 Mac 本机考一次，返回可直接存服务端的 dict；记明实际受检账号，智力灯由服务端按同账号合并历史后判（save）。"""
    env_info = _read_config_info(home)
    model = model or DEFAULT_MODEL
    base_url = env_info["base_url"]
    token, acct = _load_auth(home)
    started_ms = int(time.time() * 1000)
    stream = _probe_stream(base_url, token, account_id=acct, model=model)
    exam = run_exam(base_url, token, acct, model, rounds=ROUNDS.get(mode, 1)) if stream.get("ok") else []
    meta = _read_opencodex_meta()
    pool = collect_pool_local(refresh=False)
    acc = _detect_exam_account(model, started_ms, label_map=meta.get("log_label_to_id") or {}, pool=pool)
    proxy = proxy_stats(model, label_map=meta.get("log_label_to_id") or {})
    px_for_lights = ((proxy or {}).get("by_account") or {}).get(acc["id"]) or proxy
    served = {stream.get("served_model")} | {i.get("served") for i in exam}
    lights = {"conn": conn_light(stream, exam, px_for_lights), "route": route_light(model, served, px_for_lights)}
    hdr = stream.get("headers") or {}
    fallbacks = probe_fallback_models(base_url, token, acct, model) if lights["conn"]["status"] == "bad" else []
    wrong = sorted(s for s in served if s and s != model)
    mean = [i["reasoning"] for i in exam if i.get("reasoning") is not None]
    return {
        "checked_at": int(time.time()),
        "mode": mode,
        "trigger": trigger,
        "model": model,
        "served_model": wrong[0] if wrong else stream.get("served_model"),
        "status": worst(lights),
        "score": 0,
        "summary": summarize(lights),
        "quota_used_pct": hdr.get("quota_used_pct"),
        "quota_reset_at": hdr.get("quota_reset_at"),
        "safety_buf_hdr": hdr.get("safety_buf_hdr"),
        "safety_buf_model": hdr.get("safety_buf_model"),
        "stream_buffered": stream.get("stream_buffered"),
        "ttft_ms": stream.get("ttft_ms"),
        "reasoning_tokens": round(sum(mean) / len(mean)) if mean else None,
        "detail": {"v": VERSION, "account": acc, "lights": lights, "exam": exam, "proxy": proxy, "fallbacks": fallbacks},
    }


def calibrate(rounds=12, model=None, home=CODEX_HOME):
    """重测基线。基线只代表「测的那天」的水平：要在确认没降智的时候测。"""
    model = model or DEFAULT_MODEL
    info = _read_config_info(home)
    token, acct = _load_auth(home)
    items = run_exam(info["base_url"], token, acct, model, rounds=rounds)
    bad = [i for i in items if i["ok"] is None]
    if len(bad) * 10 > len(items):
        raise RuntimeError(f"{len(bad)}/{len(items)} 题没答完，基线没写：{bad[0].get('error')}")
    wrong = {i["served"] for i in items if i.get("served") and i["served"] != model}
    if wrong:
        raise RuntimeError(f"返回的是 {wrong}，基线没写")
    b = dict(healthjudge.build_baseline(items), measured_at=datetime.datetime.now(_BJ).strftime("%Y-%m-%d %H:%M"))
    try:
        with open(healthjudge.BASELINE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[f"{model}/{EXAM_EFFORT}"] = b
    with open(healthjudge.BASELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return b


# ---- 代回进程调度：定时点 + 平台按钮 + 被动异常补检 + 连续变红告警 ----
def due_slot(last_slot, now=None):
    """工作日 09:00 / 12:00 / 15:00 / 18:00，返回当前应跑的槽位标识 'YYYY-MM-DD HH:MM'，否则 None。"""
    from . import workhours
    dt = datetime.datetime.fromtimestamp(now or time.time(), _BJ)
    if not workhours.is_workday(dt.date()):
        return None
    hhmm = dt.strftime("%H:%M")
    passed = [s for s in SCHEDULE_SLOTS if s <= hhmm]
    if not passed:
        return None
    slot = f"{dt:%Y-%m-%d} {passed[-1]}"
    return None if slot == last_slot else slot


def is_passive_anomaly(requested_model, served_model, effort, usage):
    """单轮真实代回的异常信号。一轮有多次请求，思考量是加总的，不能拿来判截断；换模看代理日志。"""
    global _live_dirty
    _live_dirty = True
    u = usage or {}
    sc = u.get("stream_chunks")
    if sc is not None and int(sc) <= 1 and int(u.get("usage_out") or 0) >= 120 and int(u.get("ttft_ms") or 0) >= 8000:
        return f"无流式卡顿（chunks={sc}, ttft={u.get('ttft_ms')}ms）"
    return ""


def _upload_and_alert(odo, log, tell_owner, res):
    """把本机体检结果上报服务端，并根据连续变红/恢复决定是否通知主人。"""
    r = odo("codex-health", "record", "--json-data", json.dumps(res, ensure_ascii=False), timeout=30)
    if r.returncode:
        log(f"上报体检结果失败：{(r.stderr or r.stdout).strip()[:200]}")
        return None
    try:
        saved = json.loads(r.stdout)
    except ValueError:
        return None
    alert_raw = odo("codex-health", "alert-check", timeout=30)
    if not alert_raw.returncode and (alert_raw.stdout or "").strip():
        try:
            al = json.loads(alert_raw.stdout)
            if al.get("notify") and al.get("text"):
                tell_owner(al["text"], flow="codex.health")
        except ValueError:
            pass
    return saved


def alert_check(now=None):
    """每盏灯按受检账号各自判：同账号连续 2 次红才私聊（标明账号与出口），恢复绿灯再说一次。"""
    now = int(now or time.time())
    checks = listing(days=5, limit=12)
    if not checks:
        return {"notify": False}
    latest = checks[0]
    acc_id = _record_account_id(latest)
    same_acc = [c for c in checks if _record_account_id(c) == acc_id][:5]
    acc_info = (latest.get("detail") or {}).get("account") if isinstance(latest.get("detail"), dict) else None
    acc_tag = ""
    if isinstance(acc_info, dict) and acc_info.get("label"):
        eg = acc_info.get("egress") or ""
        acc_tag = f"（{acc_info['label']}" + (f" · {eg}" if eg else "") + "）"
    st = store.get_meta(ALERT_KEY) or {}
    active = dict(st.get("lights") or {})
    msgs, kinds = [], []
    for k, name in LIGHT_NAME.items():
        seq = [((c["detail"].get("lights") or {}).get(k) or {}) for c in same_acc]
        ak = k if acc_id == "__main__" else f"{acc_id}:{k}"
        if len(seq) >= 2 and seq[0].get("status") == seq[1].get("status") == "bad" and not active.get(ak):
            active[ak] = now
            t = f"Codex {name}灯{acc_tag}连续 2 次变红：{seq[0].get('text')}。"
            fbs = [f["model"] for f in (latest["detail"].get("fallbacks") or []) if f.get("ok")]
            if k == "conn" and fbs:
                t += f"备用模型 {'、'.join(fbs)} 能连通。"
            msgs.append(t)
            kinds.append("bad")
        elif seq[0].get("status") == "ok" and active.get(ak):
            active.pop(ak)
            msgs.append(f"Codex {name}灯{acc_tag}已恢复：{seq[0].get('text')}。")
            kinds.append("recovered")
    if not msgs:
        return {"notify": False}
    store.set_meta(ALERT_KEY, {"lights": active, "last_id": latest["id"]})
    if "bad" in kinds:
        msgs.append("明细在平台「运行 → Codex 监控」。")
    return {"notify": True, "kind": "bad" if "bad" in kinds else "recovered", "text": "\n".join(msgs)}


def pool_alert_check(now=None, low_threshold=POOL_LOW_REMAINING_PCT, recover_threshold=POOL_RECOVER_REMAINING_PCT):
    """号池余量与单号健康检查（服务端）：全池剩余 ≤ 20% 私聊提醒一次，回升 ≥ 35% 恢复通知一次；掉登录/异常单号同样去重提醒。"""
    now = int(now or time.time())
    live = store.get_meta(LIVE_KEY) or {}
    pool = live.get("pool")
    if not isinstance(pool, dict) or not (pool.get("accounts") or []):
        return {"notify": False}

    st = dict(store.get_meta(POOL_ALERT_KEY) or {})
    was_low = bool(st.get("low"))
    unhealthy_prev = dict(st.get("unhealthy") or {})
    unhealthy_next = dict(unhealthy_prev)
    msgs, kinds = [], []

    rem = _opt_float(pool.get("pool_remaining_pct"))
    eligible = _opt_int(pool.get("eligible_accounts")) or 0
    accounts = [a for a in (pool.get("accounts") or []) if isinstance(a, dict)]

    def _acc_line(a):
        lbl = a.get("label") or a.get("id") or "未知"
        email = a.get("email") or ""
        eg = a.get("egress") or ""
        head = f"{lbl}（{' · '.join(x for x in (email, eg) if x)}）" if (email or eg) else lbl
        if a.get("paused"):
            st_txt = "已暂停"
        elif a.get("needs_reauth"):
            st_txt = "需重新登录"
        elif a.get("weekly_used_pct") is not None:
            st_txt = f"已用 {round(float(a['weekly_used_pct']))}%"
        else:
            st_txt = a.get("health") or "未读到额度"
        rst = _bj_str(a.get("weekly_reset_at")) if a.get("weekly_reset_at") else ""
        return f"- {head}：{st_txt}" + (f" · 重置 {rst}" if rst else "")

    if eligible > 0 and rem is not None:
        if rem <= float(low_threshold) and not was_low:
            st["low"] = True
            st["alerted_at"] = now
            units = pool.get("remaining_units")
            u_txt = f"（约 {units} 个号）" if units is not None else ""
            lines = [f"Codex 号池总剩余额度不足 {round(low_threshold)}%：当前仅剩 {round(rem, 1)}%{u_txt}（{len(accounts)} 个账号）。"]
            lines += [_acc_line(a) for a in accounts]
            msgs.append("\n".join(lines))
            kinds.append("low")
        elif rem >= float(recover_threshold) and was_low:
            st["low"] = False
            st["recovered_at"] = now
            units = pool.get("remaining_units")
            u_txt = f"（约 {units} 个号）" if units is not None else ""
            msgs.append(f"Codex 号池额度已恢复：当前总剩余 {round(rem, 1)}%{u_txt}。")
            kinds.append("recovered")

    # 非暂停账号掉登录或健康异常提醒（按账号去重）
    seen_ids = set()
    for a in accounts:
        aid = str(a.get("id") or "")
        if not aid or a.get("paused"):
            continue
        seen_ids.add(aid)
        h = str(a.get("health") or "")
        bad_reason = "需要重新登录" if a.get("needs_reauth") else (f"状态异常（{h}）" if h and h.lower() not in ("healthy", "ok") else "")
        if bad_reason and aid not in unhealthy_prev:
            unhealthy_next[aid] = now
            msgs.append(f"Codex 账号 {a.get('label') or aid}（{a.get('email') or '—'}）{bad_reason}，已无法参与号池调度。")
            kinds.append("unhealthy")
        elif not bad_reason and aid in unhealthy_prev:
            unhealthy_next.pop(aid, None)
            msgs.append(f"Codex 账号 {a.get('label') or aid} 已恢复正常。")
            kinds.append("recovered")
    for old_id in list(unhealthy_next):
        if old_id not in seen_ids:
            unhealthy_next.pop(old_id, None)

    st["unhealthy"] = unhealthy_next
    if not msgs:
        if unhealthy_next != unhealthy_prev:
            store.set_meta(POOL_ALERT_KEY, st)
        return {"notify": False}

    store.set_meta(POOL_ALERT_KEY, st)
    if any(k in ("low", "unhealthy") for k in kinds):
        msgs.append("明细在平台「运行 → Codex 监控」。")
    kind = "low" if "low" in kinds else ("unhealthy" if "unhealthy" in kinds else "recovered")
    return {"notify": True, "kind": kind, "text": "\n".join(msgs)}


def _check_pool_alert(odo, tell_owner):
    if not tell_owner:
        return
    r = odo("codex-health", "pool-alert-check", timeout=20)
    if not r.returncode and (r.stdout or "").strip():
        try:
            al = json.loads(r.stdout)
            if al.get("notify") and al.get("text"):
                tell_owner(al["text"], flow="codex.pool")
        except ValueError:
            pass


def _sync_live_passive(odo, log, now=None, tell_owner=None):
    """静默把本机最新额度 + 号池状态 + 代理实时统计推给服务端（0 额外 token；有变化或满心跳间隔才写）。"""
    global _live_dirty, _last_live_push, _last_live_sig
    now = now or time.time()
    if not _live_dirty and now - _last_live_push < LIVE_PUSH_SECS:
        return False
    _live_dirty = False
    snap = collect_live_local()
    px = snap.get("proxy") or {}
    pl = snap.get("pool") or {}
    if snap.get("quota_used_pct") is None and not px and not pl:
        _last_live_push = now
        return False
    pool_sig = tuple(
        (a.get("id"), a.get("weekly_used_pct"), a.get("active"), a.get("paused"), a.get("needs_reauth"), a.get("health"))
        for a in (pl.get("accounts") or [])
    )
    by_acc_sig = tuple(
        sorted((aid, d.get("requests"), d.get("recent_limited"), d.get("recent_med_tps"), d.get("cutoff"))
               for aid, d in (px.get("by_account") or {}).items())
    )
    sig = (
        snap.get("quota_used_pct"), snap.get("quota_reset_at"), snap.get("observed_at"),
        snap.get("secondary_used_pct"), px.get("requests"), px.get("limited"),
        px.get("recent_med_tps"), px.get("cutoff"), pool_sig, by_acc_sig,
    )
    if sig == _last_live_sig and now - _last_live_push < LIVE_HEARTBEAT_SECS:
        return False
    r = odo("codex-health", "live-push", "--json-data", json.dumps(snap, ensure_ascii=False), timeout=20)
    if not r.returncode:
        _last_live_push = now
        _last_live_sig = sig
        if pl:
            _check_pool_alert(odo, tell_owner)
        return True
    log(f"上报实时额度失败：{(r.stderr or r.stdout).strip()[:160]}")
    return False


def poll_and_run(odo, log, tell_owner, load_state, save_state, passive_due=False, allow_auto=True):
    """代回进程 _housekeep 调用：先接「刷新额度」与静默实时同步，再处理体检请求、定时槽或被动异常补检。"""
    # 0. 平台点「刷新额度」（0 考题、1-2 秒完成）
    qr = odo("codex-health", "quota-take", timeout=20)
    if not qr.returncode and (qr.stdout or "").strip() and qr.stdout.strip() != "null":
        try:
            qreq = json.loads(qr.stdout)
        except ValueError:
            qreq = None
        if qreq and qreq.get("id"):
            log("主人点了刷新实时额度：开始探测")
            try:
                snap = probe_quota_local(model=qreq.get("model") or None)
                pr = odo("codex-health", "live-push", "--json-data", json.dumps(snap, ensure_ascii=False), timeout=20)
                if pr.returncode:
                    raise RuntimeError((pr.stderr or pr.stdout).strip()[:160] or "上报失败")
                pl = snap.get("pool") or {}
                if len(pl.get("accounts") or []) >= 2 and pl.get("pool_remaining_pct") is not None:
                    txt = f"号池已刷新（{len(pl['accounts'])} 号）：总剩余 {round(pl['pool_remaining_pct'])}%"
                else:
                    pct = snap.get("quota_used_pct")
                    txt = f"实时额度已更新：{round(pct)}%" if pct is not None else "代理已刷新，上游未返回额度头"
                odo("codex-health", "quota-finish", qreq["id"], "--ok", "--text", txt, timeout=20)
                if pl:
                    _check_pool_alert(odo, tell_owner)
                log(f"实时额度刷新完成：{txt}")
            except Exception as e:
                odo("codex-health", "quota-finish", qreq["id"], "--failed", "--text", f"刷新失败：{e}", timeout=20)
                log(f"实时额度刷新失败：{e}")
            return True

    # 0.5 被动实时同步（每 60s 或每轮代回结束立刻扫本地 rollout + 号池 + 代理日志，0 token）
    try:
        _sync_live_passive(odo, log, tell_owner=tell_owner)
    except Exception as e:
        log(f"被动同步实时额度出错：{e}")

    # 1. 平台手动请求
    r = odo("codex-health", "take", timeout=30)
    if not r.returncode and (r.stdout or "").strip() and r.stdout.strip() != "null":
        try:
            req = json.loads(r.stdout)
        except ValueError:
            req = None
        if req and req.get("id"):
            mode = req.get("mode") or "light"
            log(f"主人点了 Codex 体检（{mode}）：开始检测")
            try:
                res = run_local(mode=mode, trigger="manual", model=req.get("model") or None)
                saved = _upload_and_alert(odo, log, tell_owner, res)
                if not saved:
                    raise RuntimeError("结果没能存到服务端")
                odo("codex-health", "finish", req["id"], "--ok", "--text", saved["summary"], "--record-id", str(saved["id"]), timeout=30)
                log(f"Codex 体检完成：{saved['summary']}")
            except Exception as e:
                odo("codex-health", "finish", req["id"], "--failed", "--text", f"体检出错：{e}", timeout=30)
                log(f"Codex 体检出错：{e}")
            return True

    if not allow_auto:
        return False

    # 2. 工作日定时槽或被动异常触发
    state = load_state()
    hc = state.setdefault("health", {})
    slot = due_slot(hc.get("last_slot"))
    trigger = None
    if slot:
        trigger = "scheduled"
    elif passive_due and time.time() - float(hc.get("last_passive_at") or 0) >= 1800:
        trigger = "passive"
    if not trigger:
        return False

    # 先记下这个点再跑：出错也不在同一个点反复考、白烧额度
    if slot:
        hc["last_slot"] = slot
    else:
        hc["last_passive_at"] = time.time()
    save_state(state)
    log(f"开始 Codex 自动检测（{trigger}）")
    try:
        res = run_local(mode="light", trigger=trigger)
        saved = _upload_and_alert(odo, log, tell_owner, res)
        log(f"Codex 自动检测完成：{(saved or res)['summary']}")
        return True
    except Exception as e:
        log(f"Codex 自动检测出错：{e}")
        return False


def main(args):
    act = args.action
    if act == "status":
        return json.dumps(dashboard(days=args.days), ensure_ascii=False, indent=1)
    if act == "history":
        return json.dumps(listing(days=args.days, limit=args.limit), ensure_ascii=False, indent=1)
    if act == "request":
        return json.dumps(request(mode=args.mode, model=args.model), ensure_ascii=False)
    if act == "take":
        return json.dumps(take(), ensure_ascii=False)
    if act == "finish":
        return json.dumps(finish(args.id, not args.failed, args.text or "", record_id=args.record_id), ensure_ascii=False)
    if act == "record":
        data = json.loads(args.json_data)
        return json.dumps(save(data), ensure_ascii=False)
    if act == "live-push":
        data = json.loads(args.json_data)
        return json.dumps(save_live(data), ensure_ascii=False)
    if act == "quota-request":
        return json.dumps(request_quota(model=args.model), ensure_ascii=False)
    if act == "quota-take":
        return json.dumps(take_quota(), ensure_ascii=False)
    if act == "quota-finish":
        return json.dumps(finish_quota(args.id, not args.failed, args.text or ""), ensure_ascii=False)
    if act == "live-collect":
        return json.dumps(collect_live_local(model=args.model), ensure_ascii=False, indent=1)
    if act == "quota-probe":
        res = probe_quota_local(model=args.model)
        if args.save:
            res = save_live(res)
        return json.dumps(res, ensure_ascii=False, indent=1)
    if act == "alert-check":
        return json.dumps(alert_check(), ensure_ascii=False)
    if act == "pool-alert-check":
        return json.dumps(pool_alert_check(), ensure_ascii=False)
    if act == "run":
        res = run_local(mode=args.mode, trigger="cli", model=args.model)
        if args.save:
            res = save(res)
        return json.dumps(res, ensure_ascii=False, indent=1)
    if act == "calibrate":
        return json.dumps(calibrate(rounds=args.rounds, model=args.model), ensure_ascii=False, indent=1)
    return json.dumps(dashboard(days=args.days), ensure_ascii=False, indent=1)
