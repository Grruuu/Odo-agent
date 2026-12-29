"""接了哪些业务系统（怎么接见 docs/ADD_SYSTEM_FOR_AI.md）。

清单在 systems.json（不含密钥）：
  label / desc     叫法和一句话说明
  repo             系统仓库（本机路径，Codex 去那里读 AGENTS.md、系统手册、odo/jobs）
  handbook         系统手册：相对 repo，或 ~ 开头的绝对路径
  flow             Odo 替这个系统发消息用的 flow 前缀（crm. / oms.），据此认出「Odo 替哪个系统找过他」
  groups           归这个系统的群 chat_id
  source / branch  （可选）repo 是给 Codex 读的只读副本：系统的开发目录常停在别的分支上（多个会话共用），
                   Codex 要读的是已提交的 branch。代回进程每分钟把副本（git worktree，分离 HEAD）跟到 branch 最新
"""
import json
import os
import subprocess

FILE = os.environ.get("ODO_SYSTEMS_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "systems.json")
_cache = {}


def all_systems():
    try:
        mtime = os.path.getmtime(FILE)
    except OSError:
        return {}
    if _cache.get("mtime") != mtime:
        with open(FILE, encoding="utf-8") as f:
            _cache.update(mtime=mtime, data=json.load(f))
    return _cache["data"]


def get(key):
    return all_systems().get(key or "")


def by_flow(flow):
    """flow 前缀属于哪个系统：oms.support → oms；odo.* 等通用的返回 None"""
    head = (flow or "").split(".")[0]
    for k, s in all_systems().items():
        if s.get("flow") == head:
            return k
    return None


def is_business_flow(flow):
    """Odo 替某个系统主动找人（催审批、问进度、报更新……）；<前缀>.reply 只是回话，不算"""
    k = by_flow(flow)
    return bool(k) and flow != f"{get(k)['flow']}.reply"


def by_group(chat_id):
    for k, s in all_systems().items():
        if chat_id in (s.get("groups") or []):
            return k
    return None


def repo(key):
    s = get(key) or {}
    return os.path.expanduser(s["repo"]) if s.get("repo") else None


def tool(key, name):
    """这个系统登记的工具脚本的绝对路径（systems.json 的 tools）；没登记返回 None。
    只为某一个系统服务的命令写在它自己的仓库里，这里只登记怎么调到它"""
    s = get(key) or {}
    rel = (s.get("tools") or {}).get(name)
    r = repo(key)
    return os.path.join(r, rel) if rel and r else None


def handbook(key):
    """系统手册的绝对路径（不管在不在）"""
    s = get(key) or {}
    h = s.get("handbook")
    if not h:
        return None
    if h.startswith("~") or h.startswith("/"):
        return os.path.expanduser(h)
    r = repo(key)
    return os.path.join(r, h) if r else None


def job_dirs():
    """各系统仓库里的定时任务目录 [(系统, 目录)]，有才列"""
    out = []
    for k in all_systems():
        r = repo(k)
        d = os.path.join(r, "odo", "jobs") if r else None
        if d and os.path.isdir(d):
            out.append((k, d))
    return out


def refresh_checkouts(log=None):
    """把 source/branch 型系统的只读副本跟到 branch 最新；没有就建（git worktree add --detach）。返回改动过的系统"""
    changed = []
    for k, s in all_systems().items():
        if not (s.get("source") and s.get("branch") and s.get("repo")):
            continue
        src, wt, br = os.path.expanduser(s["source"]), os.path.expanduser(s["repo"]), s["branch"]
        try:
            want = subprocess.run(["git", "-C", src, "rev-parse", br], capture_output=True, text=True, timeout=20).stdout.strip()
            if not want:
                continue
            if not os.path.isdir(wt):
                os.makedirs(os.path.dirname(wt), exist_ok=True)
                r = subprocess.run(["git", "-C", src, "worktree", "add", "--detach", wt, br], capture_output=True, text=True, timeout=60)
            else:
                have = subprocess.run(["git", "-C", wt, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20).stdout.strip()
                if have == want:
                    continue
                r = subprocess.run(["git", "-C", wt, "checkout", "--detach", "-q", want], capture_output=True, text=True, timeout=60)
            if r.returncode:
                if log:
                    log(f"{k} 的只读副本没跟上 {br}：{(r.stderr or r.stdout).strip()[:200]}")
                continue
            changed.append(k)
        except (OSError, subprocess.TimeoutExpired) as e:
            if log:
                log(f"{k} 的只读副本没跟上：{e}")
    return changed
