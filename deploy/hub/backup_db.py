"""更新服务端之前备份库，再按保留规则清旧备份（在服务器宿主机上跑，只用标准库）。

    python3 backup_db.py ./data            # 备份 + 清理（compose.yml 旁边的 data 目录）
    python3 backup_db.py ./data --dry-run  # 不备份不删，只列按规则留哪些、删哪些

库是 WAL 模式：cp 只拷到主文件，漏掉还在 odo.db-wal 里的写入，拷到一半赶上写回还会拷坏。
所以用 SQLite 的 backup 接口，查过完整性才改成正式名字。
"""
import datetime
import os
import re
import sqlite3
import sys

KEEP_LAST = 10   # 最近几份全留
KEEP_DAYS = 14   # 更早的每天留最后一份，留几天（含今天）
NAME = re.compile(r"odo\.db\.bak-(\d{8}T\d{6})", re.ASCII)


def stamp(name):
    """备份名里的时间；不是「odo.db.bak-年月日T时分秒」的（手工起名的、odo.db 本身）返回 None，一律不碰。"""
    m = NAME.fullmatch(name)
    try:
        return m and datetime.datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
    except ValueError:
        return None


def plan(names, today):
    """按规则分成 (留, 删)，都从旧到新。"""
    baks = sorted(n for n in names if stamp(n))
    keep = set(baks[-KEEP_LAST:])
    last = {stamp(n).date(): n for n in baks}  # 从旧到新，后面的盖前面的：每天剩最后一份
    keep.update(n for day, n in last.items() if (today - day).days < KEEP_DAYS)
    return [n for n in baks if n in keep], [n for n in baks if n not in keep]


def backup(data, now):
    """在线备份一份，完整性查过才算数。返回文件名。"""
    name = f"odo.db.bak-{now:%Y%m%dT%H%M%S}"
    tmp = os.path.join(data, ".odo.db.bak.tmp")
    def clean():
        for p in (tmp, tmp + "-journal", tmp + "-wal", tmp + "-shm"):
            if os.path.exists(p):
                os.remove(p)

    clean()  # 上次断在一半留下的
    try:
        src = sqlite3.connect(f"file:{os.path.join(data, 'odo.db')}?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            mode = dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0]  # 备份是单个文件，只读打开时不再生出 -wal / -shm
            bad = [] if mode == "delete" else [f"还是 {mode} 模式"]
            bad += [r[0] for r in dst.execute("PRAGMA integrity_check")]
        finally:
            dst.close()
            src.close()
        if bad != ["ok"]:
            raise sqlite3.DatabaseError("备份没过完整性检查：" + "；".join(bad[:3]))
        os.rename(tmp, os.path.join(data, name))
    finally:
        clean()
    return name


def regular(data):
    return [e.name for e in os.scandir(data) if e.is_file(follow_symlinks=False)]


def size(data, names):
    return f"{sum(os.path.getsize(os.path.join(data, n)) for n in names) / 2**30:.1f}G"


def main(argv):
    dry = "--dry-run" in argv
    data = os.path.expanduser([a for a in argv if not a.startswith("--")][0])
    now = datetime.datetime.now()
    if dry:
        keep, drop = plan(regular(data), now.date())
        for n in keep:
            print("留", n)
        for n in drop:
            print("删", n)
        print(f"留 {len(keep)} 份 {size(data, keep)}，删 {len(drop)} 份 {size(data, drop)}")
        return 0
    if not os.path.exists(os.path.join(data, "odo.db")):
        print("还没有库，不用备份")
        return 0
    try:
        name = backup(data, now)
    except (sqlite3.Error, OSError) as e:
        print(f"库没备份成：{e}", file=sys.stderr)
        return 1
    try:  # 新的一份已经查过是好的，才清旧的；清不掉不影响更新
        keep, drop = plan(regular(data), now.date())
        freed = size(data, drop)
        for n in drop:
            os.remove(os.path.join(data, n))
        print(f"库已备份 {name}，共留 {len(keep)} 份" + (f"，清掉旧的 {len(drop)} 份 {freed}" if drop else ""))
    except OSError as e:
        print(f"库已备份 {name}；旧备份没清完：{e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
