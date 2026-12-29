"""这次是哪个会话在用 Odo。

同一段对话会被分成好几个 Claude Code 会话同时跑，都在盯同一个人，于是 Odo 给同一个人一件事回两遍。每次发消息、挂 Typing 都记下是哪个会话，另一个会话再来回同一条就拦下。

取值顺序：ODO_OWNER（服务转发时带过来，或者手动指定）→ Claude Code 的会话 ID（每个会话、包括分出来的都不一样）。
都没有（人在终端里手动跑、CRM 后端走 /hub/send）就是 None，不参与拦截。
"""
import contextlib
import os
import re
import threading

_OK = re.compile(r"^[A-Za-z0-9_.:@-]{1,80}$")


SIDE_CODEX = "codex-app:"

# 服务端进程里直接算转发来的命令时（hubclient.run_inproc），这一个线程算谁在用：起子进程时这件事靠环境变量 ODO_OWNER
_acting = threading.local()


@contextlib.contextmanager
def acting_as(v):
    """这个线程里 current() 返回 v（None 也算：不读服务进程自己的环境变量）"""
    prev = getattr(_acting, "box", None)
    _acting.box = (v if valid(v) else None,)
    try:
        yield
    finally:
        _acting.box = prev


def current():
    box = getattr(_acting, "box", None)
    if box is not None:
        return box[0]
    for key in ("ODO_OWNER", "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
        v = (os.environ.get(key) or "").strip()
        if v and _OK.match(v):
            return v
    # Codex 应用里别的对话（不是代回进程、没带 ODO_OWNER=codex）：它直接 send-note 给同事，
    # 没人管口径，语气和代回的完全两样
    v = (os.environ.get("CODEX_THREAD_ID") or "").strip()
    if v and _OK.match(SIDE_CODEX + v):
        return SIDE_CODEX + v
    return None


def valid(v):
    return isinstance(v, str) and bool(_OK.match(v))


_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def is_claude(v=None):
    """是不是 Claude Code 会话在用 Odo：桌面版会话 ID 是 local_…，命令行版是 UUID。
    Codex 代回带 ODO_OWNER=codex；人在终端里手动跑、CRM 后端没有 owner——都不算。"""
    v = current() if v is None else v
    return bool(v) and (v.startswith("local_") or bool(_UUID.match(v)))


def is_side(v=None):
    """不是 Odo 代回（ODO_OWNER=codex）的会话：Claude Code 会话，或 Codex 应用里别的对话。
    它们对同事要说的话都交给代回的 Codex 发（odo handoff），口径和节奏才一致。"""
    v = current() if v is None else v
    return is_claude(v) or bool(v) and v.startswith(SIDE_CODEX)
