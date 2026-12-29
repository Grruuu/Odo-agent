"""项目源码只发给主人，发给别人一律拦（主人 12-21：别人能让 Odo 写 skill 包转发给别的 Agent，担心它把项目代码也发出去）。

在本机、命令转给服务端之前查（__main__.main）：项目仓库只在本机有，服务端上没有，那边查不了，直接放过。
看的是「内容是不是我们仓库里的」，不是「像不像代码」：专门给对方写的小脚本、公式、接口调用示例，仓库里没有，照常能发。

  文件  路径在项目仓库里的源码、手册文档；内容跟仓库源码对得上的（改了扩展名、打进压缩包、写进 Word 都看）
  文字  消息、卡片、邮件、在线文档里贴了好几行仓库源码的

对方说的脚本在仓库里找不到出处就放行；git 查不成时，源码后缀的文件拦下，文字放行。

去哪些目录找项目源码（source_roots）：环境变量 ODO_SOURCE_ROOTS（多个用系统的路径分隔符隔开）优先，
其次 odo.config.json 的 privacy.source_roots（列表），都没配就是本仓库的上一级目录（各项目并排放在一起的那一层）。
每个目录下一层的子目录各算一个项目，`references/` 下再多看一层（放外部源码的地方）；systems.json 登记的系统仓库总是算。
"""
import concurrent.futures
import glob
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import zipfile

from .botconfig import OWNER_NAME

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def source_roots():
    """去哪些目录找项目源码：ODO_SOURCE_ROOTS > odo.config.json 的 privacy.source_roots > 本仓库的上一级目录"""
    from . import botconfig
    env = os.environ.get("ODO_SOURCE_ROOTS")
    roots = env.split(os.pathsep) if env else (botconfig.CFG.get("privacy") or {}).get("source_roots") or [os.path.dirname(ROOT)]
    return [os.path.expanduser(str(r).strip()) for r in ([roots] if isinstance(roots, str) else roots) if str(r).strip()]


SRC = {"py", "js", "mjs", "cjs", "jsx", "ts", "tsx", "vue", "svelte", "sh", "bash", "zsh", "sql", "rb", "erb", "go", "rs", "java", "kt",
       "swift", "php", "c", "h", "cpp", "cs", "lua", "ps1", "bat", "css", "scss", "ipynb", "patch", "diff", "tf", "prisma"}
# 仓库里的这些是素材、成品，不是代码和手册，照常发
MEDIA = {"png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "mp4", "mov", "mp3", "wav", "pdf", "xlsx", "xls", "csv", "docx", "doc", "pptx", "ttf", "otf"}
ARCHIVE_MAX = 40 * 1024 * 1024   # 压缩包里单个文件超过这么大的不读内容（素材、视频）
TEXT_MAX = 3 * 1024 * 1024
LINES_MAX = 80                  # 一次最多拿这么多行去仓库里搜
HITS = 3                         # 对上几行算是仓库源码：一两行撞上（常见写法、报错那一行）不算
GREP_TIMEOUT = 20

# 除了「对人说话」档的命令，这些也会把字和附件送出去
ALSO = {"usermail", "doc-publish", "lark"}   # 自己加了会往外送字、送附件的命令（发信、发帖、写在线文档……），登记到这里
TEXT_FILES = {"--body-file", "--text-file", "--content-file", "--description-file", "--card-file", "--file"}

_WORD = re.compile(r"^(async\s+)?(def|class|function|return|if|elif|else|for|while|with|try|except|raise|const|let|var|export|await|public|private|"
                   r"SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|WHERE|JOIN)\b")
_SYNTAX = re.compile(r"[A-Za-z_$][\w$]*\s*(\(|=|\+=|=>)|[{};]\s*$|\w\.\w+\(")
_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_SKIP = re.compile(r"^(import\s|from\s+\S+\s+import\b|#|//|/?\*|https?://|python3? -m )")


def _ext(name):
    base = os.path.basename(name or "").lower()
    return "sh" if base == "dockerfile" else base.rsplit(".", 1)[-1] if "." in base else ""


def _git_common(d):
    """同一个仓库的 worktree 共用一份 .git：只搜一份"""
    dot = os.path.join(d, ".git")
    if not os.path.isfile(dot):
        return os.path.realpath(dot)
    with open(dot, encoding="utf-8") as f:
        return os.path.realpath(os.path.join(d, f.read().partition("gitdir:")[2].strip())).split("/worktrees/")[0]


def repos():
    """本机的项目源码目录：登记过的系统、source_roots() 各目录下的（没建 git 的也算）、它们的 references/ 里的外部源码"""
    from . import systems
    if not os.path.exists(os.path.join(ROOT, ".git")):   # 服务端上跑的那份：没有仓库可对
        return []
    found = [ROOT, *(systems.repo(k) for k in systems.all_systems())]
    found += [p for home in source_roots() for pat in ("*", "references/*") for p in sorted(glob.glob(os.path.join(home, pat)))]
    out = {}
    for d in found:
        if not d or not os.path.isdir(d) or os.path.basename(d) in ("references", "_archive"):
            continue
        try:
            out.setdefault(_git_common(d) if os.path.exists(os.path.join(d, ".git")) else os.path.realpath(d), os.path.realpath(d))
        except OSError:
            continue
    return list(out.values())


def code_lines(text):
    """文字里像代码、又够长够特别的行（去重）；导入、注释、网址、命令行不算"""
    out = {}
    for raw in (text or "").splitlines():
        s = raw.strip().strip("`").strip()
        if not 20 <= len(s) <= 400 or _SKIP.match(s) or len(_CJK.findall(s)) * 2 > len(s):
            continue
        if _WORD.match(s) or _SYNTAX.search(s):
            out.setdefault(s, None)
    lines = list(out)
    if len(lines) > LINES_MAX:
        step = len(lines) / LINES_MAX
        lines = [lines[int(i * step)] for i in range(LINES_MAX)]
    return lines


def _grep(repo, lines):
    plain = [] if os.path.exists(os.path.join(repo, ".git")) else ["--no-index"]
    p = subprocess.run(["git", "grep", *plain, "-hIF", "-f", "-", "--", *(f"*.{e}" for e in sorted(SRC)), ":!*/node_modules/*", ":!node_modules/*"],
                       cwd=repo, input="\n".join(lines) + "\n", capture_output=True, text=True, errors="replace", timeout=GREP_TIMEOUT)
    if p.returncode not in (0, 1):
        raise OSError(p.stderr.strip()[:200])
    return sum(1 for x in lines if x in p.stdout)


def matched(lines, where=None, need=HITS):
    """哪个仓库的源码里有这些行里的 need 行以上，返回仓库名；没有返回空。一个仓库都没查成就抛错"""
    where = repos() if where is None else where
    if not lines or not where:
        return ""
    ok, err = False, None
    ex = concurrent.futures.ThreadPoolExecutor(6)
    try:
        jobs = {ex.submit(_grep, r, lines): r for r in where}
        for f in concurrent.futures.as_completed(jobs):
            try:
                n = f.result()
            except (OSError, subprocess.SubprocessError) as e:
                err = e
                continue
            ok = True
            if n >= need:
                return os.path.basename(jobs[f])
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    if not ok:
        raise OSError(str(err))
    return ""


def _is_ours(text, where, small=False):
    """small：源码后缀的短文件，行数不够 HITS 的过半对上就算"""
    lines = code_lines(text)
    if not small and len(lines) < HITS or not lines:
        return ""
    return matched(lines, where, min(HITS, (len(lines) + 1) // 2) if small else HITS)


def _decode(data):
    return "" if b"\0" in data[:4096] else data.decode("utf-8", "replace")


def _visible(name, text):
    """网页报告、看板是用仓库里的模板生成的，脚本和样式跟仓库一样很正常：只看页面上显示的字"""
    if _ext(name) not in ("html", "htm", "svg"):
        return text
    import html
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "\n", text)
    return html.unescape(re.sub(r"(?s)<[^>]*>", "", text))


def _members(data):
    """压缩包里的文件：(名字, 取内容的函数)；不是压缩包返回 None。带密码、读不出来的内容给 None"""
    bio = io.BytesIO(data)
    if zipfile.is_zipfile(bio):
        z = zipfile.ZipFile(bio)

        def read(i):
            try:
                return z.read(i) if i.file_size <= ARCHIVE_MAX else b""
            except (RuntimeError, NotImplementedError, zipfile.BadZipFile, OSError, ValueError):
                return None
        return [(i.filename, lambda i=i: read(i)) for i in z.infolist() if not i.is_dir()]
    try:
        t = tarfile.open(fileobj=io.BytesIO(data))
    except (tarfile.TarError, OSError, EOFError):
        return None
    return [(m.name, lambda m=m: t.extractfile(m).read() if m.size <= ARCHIVE_MAX else b"") for m in t.getmembers() if m.isfile()]


def _check_data(name, data, where, depth=0):
    ext = _ext(name)
    if ext in MEDIA - {"docx", "svg", "csv"} and not data[:4096].isascii():
        return ""
    inner = _members(data) if depth < 3 else None
    if inner is not None:
        if any(n == "word/document.xml" for n, _ in inner):
            xml = next(get() for n, get in inner if n == "word/document.xml") or b""
            import html
            text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</w:p>|<w:br/>", "\n", xml.decode("utf-8", "replace"))))
            repo = _is_ours(text, where)
            return f"{name} 里贴了 {repo} 的源码" if repo else ""
        for n, get in inner:
            body = get()
            if body is None:
                if _ext(n) in SRC:
                    return f"{name} 带密码，里面有源码文件 {os.path.basename(n)}，看不了内容"
                continue
            why = _check_data(n, body, where, depth + 1)
            if why:
                return f"{name} 里的 {why}" if not why.startswith(name) else why
        return ""
    text = _visible(name, _decode(data[:TEXT_MAX]))
    try:
        repo = _is_ours(text, where, small=ext in SRC)
    except OSError:
        return f"{name} 是源码文件，这会儿核不了是不是项目里的" if ext in SRC else ""
    return f"{name} 是 {repo} 的源码" if repo else ""


def _tracked(path):
    """在 git 仓库里、已经提交进去的文件（没建 git 的项目目录只看源码后缀），返回仓库名"""
    d = os.path.dirname(path)
    try:
        p = subprocess.run(["git", "-C", d, "ls-files", "--error-unmatch", "--", os.path.basename(path)], capture_output=True, text=True, timeout=10)
        if p.returncode:
            inside = subprocess.run(["git", "-C", d, "rev-parse"], capture_output=True, timeout=10).returncode == 0
            if inside or _ext(path) not in SRC:
                return ""
            for home in (os.path.realpath(r) + os.sep for r in source_roots()):
                if path.startswith(home):
                    return path[len(home):].split(os.sep)[0]
            return ""
        top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10).stdout.strip()
        return os.path.basename(top) or "项目"
    except (OSError, subprocess.SubprocessError):
        return ""


def check_file(path, name=None, where=None):
    """要发的文件是不是项目源码、仓库里的文档；是就返回一句原因"""
    where = repos() if where is None else where
    path = os.path.realpath(os.path.expanduser(path))
    if not where or not os.path.isfile(path):
        return ""
    base = os.path.basename(path)
    if _ext(base) not in MEDIA:
        repo = _tracked(path)
        if repo:
            return f"{base} 是 {repo} 仓库里的文件"
    with open(path, "rb") as f:
        data = f.read()
    # 显示的文件名可以随便起：按原文件名和显示名各看一遍
    return _check_data(base, data, where) or (_check_data(name, data, where) if name and _ext(name) != _ext(base) else "")


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def flatten(text):
    """卡片、富文本的 JSON 取里面的字，换行还原；不是 JSON 原样"""
    if (text or "").lstrip()[:1] in ("{", "["):
        try:
            return "\n".join(_strings(json.loads(text)))
        except ValueError:
            pass
    return text or ""


def check_text(text, where=None):
    try:
        repo = _is_ours(flatten(text), repos() if where is None else where)
    except OSError:
        return ""
    return f"贴了 {repo} 的源码" if repo else ""


def _options(argv):
    """[(参数名, 值)]；位置参数的名字是空的"""
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            opt, eq, val = a.partition("=")
            if not eq and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 1
                val = argv[i]
            out.append((opt, val))
        else:
            out.append(("", a))
        i += 1
    return out


def _to_owner(opts):
    me = {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}
    to = [v for o, v in opts if o == "--to"]
    return bool(to) and set(to) <= me


def find(argv):
    """这条命令会不会把项目源码送给主人以外的人；会就返回原因"""
    from . import owner, policy
    if not argv or not owner.current():   # 主人自己在终端里手动发的不管
        return ""
    if policy.tool_of(argv)[1] != "send" and not (argv[0] in ALSO and policy.tool_of(argv)[1] != "read"):
        return ""
    opts = _options(argv[1:])
    if _to_owner(opts):
        return ""
    where = repos()
    if not where:
        return ""
    names = [v for o, v in opts if o in ("--attach-name", "--name")]
    files = [v for o, v in opts if o == "--attach"]
    for d in [os.path.expanduser(v) for v in files if os.path.isdir(os.path.expanduser(v))]:   # 整个文件夹（multifile.py）：里面的一个个看
        for root, _, fs in os.walk(d):
            for f in fs:
                why = check_file(os.path.join(root, f), None, where)
                if why:
                    return why
    for i, path in enumerate(files):
        why = check_file(path, names[i] if i < len(names) else None, where)
        if why:
            return why
    texts = []
    for o, v in opts:
        if o in TEXT_FILES:
            if v == "-":
                v = sys.stdin.read()
                sys.stdin = io.StringIO(v)   # 后面转发时还要读
                texts.append(v)
            else:
                try:
                    with open(os.path.expanduser(v), encoding="utf-8") as f:
                        texts.append(f.read())
                except (OSError, UnicodeDecodeError):
                    pass
        elif o != "--attach":
            texts.append(v)
    return check_text("\n".join(flatten(t) for t in texts), where)


def message(why):
    return (f"没发：{why}。项目源码、仓库里的手册和文档只发给{OWNER_NAME}，不发给别人，换个格式、分几次发也不行。"
            "对方要的是结果就直接给结果；要接口怎么调、怎么用，另写一份给他看的说明；"
            f"非要源码的，回他「代码得{OWNER_NAME}来定，我转给他」，再私聊{OWNER_NAME}写清谁要、要哪段、做什么用。")


def gate(argv):
    """拦下就打印原因、退出码 5"""
    from . import guard
    try:
        why = find(argv)
    except Exception as e:   # 检查自己出错不能让 Odo 发不出话；源码后缀的附件宁可先扣下
        src = [os.path.basename(v) for o, v in _options(argv[1:]) if o == "--attach" and _ext(v) in SRC]
        guard.record("源码外发", f"检查出错：{type(e).__name__}: {e}", "odo", argv[0], os.environ, "observe")
        why = f"{src[0]} 是源码文件，这会儿核不了是不是项目里的" if src else ""
    if not why:
        return
    guard.record("源码外发", why, "odo", " ".join(argv[:1] + [f"{o} {v}" for o, v in _options(argv[1:]) if o in ("--to", "--attach", "--flow")]),
                 os.environ, "enforce")
    print(message(why), file=sys.stderr)
    sys.exit(5)
