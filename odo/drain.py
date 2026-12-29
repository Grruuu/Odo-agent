"""停机先收尾（主人 12-01）：发版重启时，odo-hub 主进程是容器 1 号进程、没处理 SIGTERM，10 秒后被强杀，
正在发的消息已经到了飞书、发送记录却没存下来，Codex 以为没发成又发了一条。

收到 SIGTERM 后：新转来的命令回 503（hubclient 等服务起来自动重试，没执行过，不会重复），
手上会写、会发的命令和发送做完（最多 DRAIN_MAX 秒）再退出。只读的、--wait 等人点按钮的不等。

写表命令带 --wait 也先读表、能直接写的当场就写，写不了才发卡等人点：等到写完或卡发出去再退出，之后等人点的那段不等
（不然刚登记完的写表会被发版打断，一直停在 pending）。
"""
import contextlib
import os
import threading
import time

DRAIN_MAX = 25   # 秒；compose 的 stop_grace_period 要比它长
TABLE_CMDS = ("bitable-update", "bitable-add", "bitable-delete", "bitable-split", "sheet-update", "lark")   # 记录在 user_writes / sheet_updates / lark_runs 的写表命令
TABLE_START = 4      # 秒；命令刚到、写表记录可能还没落库，这段时间里先等着
TABLE_RECENT = 300   # 秒；只等近几分钟的写表记录，早就断在那里的不等
TABLE_BACK = 1.5     # 秒；写完了，留点时间让结果回到客户端
_cond = threading.Condition()
_busy = 0
_tables = {}         # 带 --wait 的写表命令：记号 → 开始时间
_draining = False


class Draining(Exception):
    """正在停机，这条没执行"""


def draining():
    return _draining


@contextlib.contextmanager
def hold(reject=False):
    """占着一件手上的事；reject：已经在停机就不接（查和占在同一把锁里，不会漏）"""
    global _busy
    with _cond:
        if reject and _draining:
            raise Draining()
        _busy += 1
    try:
        yield
    finally:
        with _cond:
            _busy -= 1
            _cond.notify_all()


def worth_waiting(argv):
    """这条命令停机时要不要等它做完"""
    from . import policy
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return False
    if any(a == "--wait" or a.startswith("--wait=") for a in argv):
        return False
    return policy.tool_of(argv)[1] != "read"


@contextlib.contextmanager
def table_write(argv):
    """记着手上带 --wait 的写表命令（不带 --wait 的由 hold 占着）"""
    if not isinstance(argv, list) or not argv or argv[0] not in TABLE_CMDS:
        yield
        return
    key = object()
    with _cond:
        _tables[key] = time.monotonic()
    try:
        yield
    finally:
        with _cond:
            _tables.pop(key, None)
            _cond.notify_all()


def _writing_tables():
    """近几分钟的写表记录里，还没写完、确认卡也没发出去的有几条（点了确认正在写的也算）"""
    from . import sheetupdate, store
    since, n = store.now() - TABLE_RECENT, 0
    for conn, table in ((store.db, "user_writes"), (store.db, "lark_runs"), (sheetupdate._db, "sheet_updates")):
        try:
            n += conn().execute(f"SELECT COUNT(*) FROM {table} WHERE status IN ('pending','running') "
                                "AND MAX(created_at, COALESCE(confirmed_at, 0))>=?", (since,)).fetchone()[0]
        except Exception:   # 查不了就不为它拖着停机
            pass
    return n


def wait_tables(end):
    """等写表的落定，返回到点还没落定的件数；end 是 time.monotonic() 的时刻"""
    while True:
        with _cond:
            young = sum(1 for t in _tables.values() if time.monotonic() - t < TABLE_START)
        left = _writing_tables() or young
        if not left or time.monotonic() >= end:
            break
        time.sleep(0.2)
    back = min(end, time.monotonic() + TABLE_BACK)
    with _cond:
        while _tables and time.monotonic() < back:
            _cond.wait(max(0.01, back - time.monotonic()))
    return left


def begin():
    global _draining
    with _cond:
        _draining = True


def wait(timeout=DRAIN_MAX):
    """等手上的事做完，返回还剩几件"""
    end = time.monotonic() + timeout
    with _cond:
        while _busy and time.monotonic() < end:
            _cond.wait(end - time.monotonic())
        return _busy


def _stop():
    end = time.monotonic() + DRAIN_MAX
    left = wait()
    left += wait_tables(end)
    print(f"停机：还剩 {left} 件没做完" if left else "停机：手上的都做完了", flush=True)
    time.sleep(0.5)   # 让最后一条的结果回到客户端
    os._exit(0)


def install():
    import signal

    def on_term(*_):   # 信号处理里不能等锁，另起线程
        threading.Thread(target=lambda: (begin(), _stop()), daemon=True).start()
    signal.signal(signal.SIGTERM, on_term)
