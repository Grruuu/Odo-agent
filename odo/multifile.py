"""send-file 一次给多个附件或整个文件夹：直接发文件，不打压缩包。

    python3 -m odo send-file --to … --attach a.jpg --attach b.jpg --flow …          # 5 个以内：一个一条，点开就能看
    python3 -m odo send-file --to … --attach 素材目录/ --name "新品素材" --flow …      # 更多、或带子文件夹：放进飞书云盘文件夹，发一个链接

起因：send-file 原来一次只收一个附件，Codex 只好自己压成 zip，12 月 19 个包里大半只装了 1–9 个文件，对方要先下载再解压。
飞书不让机器人发「文件夹」消息，所以多的走云盘文件夹：只给收件人开查看权限，目录结构照旧（权限和收回照 bigfile.py）。
在命令入口拆（__main__.main，转给服务端之前），每个文件照样各走一遍 send-file，防重复、复核、转交、源码检查都不变。
代回的轮次发压缩包要说明是谁要的（--zip-asked）：对方自己开口要压缩包才发。
"""
import json
import os
import subprocess
import sys

MAX_LOOSE = 5      # 这么多以内一个一条；再多就刷屏了，放云盘文件夹
MAX_FILES = 200
ARCHIVES = (".zip", ".7z", ".rar", ".tar", ".tgz", ".gz")
SHORTCUTS = (".inetloc", ".webloc", ".fileloc", ".url", ".lnk", ".command")
SKIP = {"thumbs.db", "desktop.ini"}


def split(argv):
    """send-file 的参数拆成（附件, 显示名, --zip-asked, --reply-to, --uuid, 其余原样）"""
    got = {"--attach": [], "--name": None, "--zip-asked": None, "--reply-to": None, "--uuid": None}
    rest, i = [], 1
    while i < len(argv):
        opt, eq, val = argv[i].partition("=")
        if opt in got:
            if not eq:
                i += 1
                val = argv[i] if i < len(argv) else ""
            if opt == "--attach":
                got[opt].append(os.path.expanduser(val))
            else:
                got[opt] = val
        else:
            rest.append(argv[i])
        i += 1
    return got["--attach"], got["--name"], got["--zip-asked"], got["--reply-to"], got["--uuid"], rest


def collect(paths):
    """附件和文件夹摊成 [(相对路径, 本机路径)]；同名的在前面加序号"""
    out, used = [], set()

    def add(rel, p):
        if rel in used:
            d, b = os.path.split(rel)
            rel = os.path.join(d, f"{len(out) + 1}-{b}")
        used.add(rel)
        out.append((rel, p))
    for p in paths:
        if not os.path.isdir(p):
            if not os.path.isfile(p):
                raise ValueError(f"没有这个文件：{p}")
            add(os.path.basename(p), p)
            continue
        top = "" if len(paths) == 1 else os.path.basename(os.path.normpath(p))
        for d, dirs, files in os.walk(p):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for f in sorted(files):
                if not f.startswith(".") and f.lower() not in SKIP:
                    add(os.path.normpath(os.path.join(top, os.path.relpath(d, p), f)), os.path.join(d, f))
    if not out:
        raise ValueError("文件夹是空的，没有要发的文件")
    if len(out) > MAX_FILES:
        raise ValueError(f"一次最多发 {MAX_FILES} 个文件，这里有 {len(out)} 个")
    return out


def refuse(names, zip_asked, env=None):
    """代回的轮次：对方没要压缩包就不发压缩包、快捷方式；返回原因，不拦返回空"""
    if not (os.environ if env is None else env).get("ODO_RUN"):
        return ""
    for n in names:
        low = n.lower()
        if low.endswith(SHORTCUTS):
            return (f"没发：{n} 是快捷方式。共享盘的位置直接在消息里写成链接 [名字](smb://文件服务器/…)，"
                    "发出去会自动变成点一下就打开那个文件夹的网址")
        if low.endswith(ARCHIVES) and not zip_asked:
            return (f"没发：{n} 是压缩包，对方要先下载再解压。直接 send-file --attach 文件1 --attach 文件2，或 --attach 整个文件夹："
                    f"{MAX_LOOSE} 个以内一个一条，多的自动放进飞书云盘文件夹、发一个链接。对方自己开口要压缩包的，加 --zip-asked <他那条 om_…>")
    return ""


def _run(argv):
    p = subprocess.run([sys.executable, "-m", "odo", *argv], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        d = json.loads(p.stdout or "")
    except ValueError:
        d = {}
    return p.returncode, d if isinstance(d, dict) else {}, (p.stderr or "").strip()


def _loose(files, reply_to, uuid, zip_asked, rest, run):
    """一个一条，只有第一条引用对方那条；断在哪个就停在哪个，说清还差哪几个"""
    sent = []
    for i, (rel, path) in enumerate(files):
        argv = ["send-file", "--attach", path, "--name", rel, *rest]
        if reply_to and i == 0:
            argv += ["--reply-to", reply_to]
        if uuid:
            argv += ["--uuid", uuid if i == 0 else f"{uuid[:44]}-{i}"]
        if zip_asked:
            argv += ["--zip-asked", zip_asked]
        code, d, err = run(argv)
        if code:
            return code, {"files": sent, "not_sent": [r for r, _ in files[i:]]}, err
        sent.append({"file": rel, **{k: d[k] for k in ("message_id", "chat_id", "recalled_old", "queued", "review", "note") if k in d}})
    out = {"files": sent}
    for k in ("message_id", "chat_id", "note"):
        if sent[-1].get(k):
            out[k] = sent[-1][k]
    return 0, out, ""


def main(argv, run=_run):
    """返回退出码；不归这里管（只有一个文件、大文件已经传好云盘）返回 None"""
    if not argv or argv[0] != "send-file" or any(x in ("-h", "--help") for x in argv):
        return None
    paths, name, zip_asked, reply_to, uuid, rest = split(argv)
    if not paths:
        return None
    why = refuse([name or "", *(os.path.basename(os.path.normpath(p)) for p in paths)], zip_asked)
    if why:
        print(why, file=sys.stderr)
        return 1
    if len(paths) == 1 and not os.path.isdir(paths[0]):
        return None
    try:
        files = collect(paths)
        why = refuse([r for r, _ in files], zip_asked)
        if why:
            print(why, file=sys.stderr)
            return 1
        if len(files) <= MAX_LOOSE and not any(os.sep in r for r, _ in files):
            code, out, err = _loose(files, reply_to, uuid, zip_asked, rest, run)
        else:
            from . import bigfile
            title = name or os.path.basename(os.path.normpath(paths[0] if os.path.isdir(paths[0]) else os.path.dirname(os.path.abspath(paths[0]))))
            token = bigfile.upload_folder(files, title)
            code, out, err = run(["send-file", "--drive-token", token, "--drive-type", "folder", "--name", title, "--drive-count", str(len(files)), *rest,
                                  *(["--reply-to", reply_to] if reply_to else []), *(["--uuid", uuid] if uuid else [])])
            out = {**out, "folder": title, "count": len(files)}
    except Exception as e:
        print(f"没发：{e}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if err:
        print(err, file=sys.stderr)
    return code
