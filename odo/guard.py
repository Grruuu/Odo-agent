"""Codex 代回的守卫（主人 12-01 定：直接拦）。

Codex 的 PreToolUse hook：每条 shell 命令、每次 apply_patch 改文件之前，Codex 把 {tool_name, tool_input, cwd} 从
stdin 交给这里；退出码 2 就不执行，stderr 原样回给模型。hooks.json 由 codexhome.write_hooks 生成在 ~/.codex-odo，
主人自己在 Codex 应用里开的会话不走这里。

拦这几类（替代命令都已经有了）：
  凭证      临时脚本直接取凭证：调 valid_token 这类内部取令牌函数、搬 ERP 会话密钥、读 odo.env / .env、printenv
  lark-cli  绕过 Odo 用 lark-cli 写飞书表格 / 文档 / 发消息（读照常）
  改仓库    写 Odo 仓库里手册范围以外的文件（旧的 codex/在办.md 也算）
  本机浏览器 开主人电脑上的浏览器窗口：computer-use 操作 Chrome / Safari、cua.createBrowserTab、`open 网址`
            （代回进程里 Codex 自带的隐藏浏览器常起不来，它就去开主人的 Chrome，窗口一直弹）——查网页用 `odo web-read`
  读 Codex 配置 ~/.codex*/config.toml 里可能有 MCP 的密钥，算凭证

只在带 ODO_AGENT 的会话里判（代回进程起的）。ODO_GUARD=enforce（默认）拦，observe 只记，off 不判。
拦下 / 记下的写进本机 data/codex/guard.jsonl，并记成这一轮的 guard.denied 事件（odo run event）。

必须只用标准库：hook 用 `python3 -I odo/guard.py` 直接跑，不经 odo 包、不转发服务，免得每条命令都慢。
"""
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPOS = (os.path.realpath(ROOT),)

# 代回 / 定时任务会话在 Odo 仓库里只许写这些（AGENTS.md「你是哪种会话」；data/ 是不进库的运行数据）
ALLOWED_WRITES = (re.compile(r"^codex/(notes|learned|pitfalls)\.md$"), re.compile(r"^codex/jobs/[^/]+\.md$"),
                  re.compile(r"^codex/sop-drafts/[^/]+\.md$"), re.compile(r"^data/"))

# 执行的代码里出现这些 = 自己取凭证
CRED = re.compile(r"\b(valid_token|user_token|relay_token|access_token_for|tenant_access_token|app_access_token|"
                  r"user_access_token|app_secret|APP_SECRET|OPEN_API_TOKENS|ERP_TOKEN_SECRET|requesterErpClient|"
                  r"getUserAccessToken|getTenantAccessToken|resolveAccessToken)\b|lib/env\.js|\bodo\.env\b|\.config/(feishu|kol-mcp)")
# 不管在哪段都算：整个打印环境变量、打印带密钥字样的变量、读钥匙串（只看变量名、看 FEISHU_OWNER_CHAT_ID 这种不算）
_SECRETISH = r"\w*(SECRET|TOKEN|PASSW|_KEY|COOKIE|JWT)\w*"
CRED_ANY = re.compile(r"\bprintenv\s*(?=$|[;|&)\n])|\bprintenv\s+" + _SECRETISH + r"|\becho\s+[^;|&\n]*\$\{?" + _SECRETISH +
                      r"|(^|[;&(\n])\s*env\s*(?=$|[;\n])|\benv\s*\|\s*(grep|rg|awk|sed)\b[^;\n]*" + _SECRETISH +
                      r"|\bsecurity\s+find-[\w-]+-password\b|\bdocker\s+inspect\b[^|;&\n]*Config\.Env", re.I)
ENV_FILE = re.compile(r"^(odo\.env|\.env(\.[\w-]+)?|credentials(\.json)?|\.netrc)$")

LARK_WRITE_PLUS = re.compile(r"^\+(\w+-)*(set|write|append|create|update|delete|copy|upload|send|insert|move|patch|reply|import|"
                             r"replace|merge|clear|add|remove|batch)(-\w+)*$")
LARK_WRITE_WORD = {"create", "update", "delete", "patch", "upload", "upload-all", "send", "reply", "insert", "move", "copy",
                   "import", "batch_update", "batch-update", "batch_create", "batch-create", "batch_delete", "batch-delete"}
# 代码里调 lark-cli 写（subprocess 列表、os.system、execSync……）；正则、文档里提到 lark-cli 不算
LARK_IN_CODE = re.compile(r"(['\"]lark-cli['\"]\s*,|(os\.system|subprocess\.\w+|check_output|execSync|execFileSync|spawnSync|spawn)\(\s*\[?\s*['\"`]lark-cli\b)"
                          r"[^\n]{0,160}?(\+(\w+-)*(set|write|append|create|update|delete|copy|upload|send|insert)\b|"
                          r"['\"\s,](create|update|delete|upload|upload-all|send)['\"\s,]|\bapi['\"\s,]+(POST|PUT|PATCH|DELETE)\b)")

READ_VERBS = {"cat", "head", "tail", "sed", "rg", "grep", "ls", "wc", "find", "jq", "test", "echo", "printf", "date", "stat",
              "nl", "sort", "uniq", "awk", "cut", "tr", "pwd", "basename", "dirname", "file", "[", "[[", "true", "false", "cd",
              "diff", "less", "column", "xargs", "git"}
FILE_READERS = {"cat", "head", "tail", "less", "more", "source", ".", "grep", "rg", "sed", "awk", "cp", "base64", "xxd", "strings",
                "od", "jq", "cut", "sort", "diff", "tee"}
PREFIX = {"then", "do", "else", "elif", "if", "while", "until", "time", "sudo", "nohup", "exec", "env", "!", "{", "(", "command"}
RUNNERS = re.compile(r"^(python3?(\.\d+)?|node|bash|sh|zsh|tsx|deno|bun|ts-node)$")
SCRIPT_EXT = re.compile(r"\.(py|js|mjs|cjs|ts|sh)$")

# 打开主人本机浏览器窗口的写法（node_repl 的 js 代码、shell 命令里都看）
_BROWSER_APP = r"(Google\s*Chrome|Chrome|Chromium|Safari|Microsoft\s*Edge|Arc|Firefox|Brave\s*Browser|com\.google\.Chrome|com\.apple\.Safari)"
DESKTOP_BROWSER = re.compile(r"\bcreateBrowserTab\s*\(|\bgetApp\s*\(\s*['\"`]" + _BROWSER_APP + r"['\"`]"
                             r"|\bopen\s+(-\w+\s+)*(-a\s+['\"]?" + _BROWSER_APP + r"\b|['\"]?https?://)"
                             r"|\bosascript\b[^\n]{0,200}\b(tell\s+application\s+['\"]?" + _BROWSER_APP + r")", re.I)

# 自己起带调试端口的 Chrome：也算开本机浏览器
CHROME_CDP_SPAWN = re.compile(r"--remote-debugging-port\b", re.I)

HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([\w.-]+)\2")

CODEX_CONFIG = re.compile(r"\.codex[\w-]*/config\.toml", re.I)  # 可能带 MCP 密钥

TIPS = {
    "凭证": "查数、读表请用现成的 odo 命令（bitable-read、sheet-update、user-scan、knowledge-read……，"
            "`python3 -m odo --help` 看全）；凭证只在 odo 里面用。",
    "lark-cli": "改电子表格用 `python3 -m odo sheet-update` / `sheet-write` / `sheet-fill`，整本复制用 `sheet-copy`，改多维表用 `bitable-update` / `bitable-add`，搭多维表和仪表盘用 `base-build`；"
                "这些都没有的（加列、删列、视图、图表、子表、下拉、合并……）用 `python3 -m odo lark run`，用他本人的身份，命令写法跟 lark-cli 一样（`python3 -m odo lark commands`）；"
                "发消息、发图用 `send-note` / `send-image`；读表照常可以用 lark-cli 或 `bitable-read`。",
    "改仓库": "代回会话在 Odo 仓库里只能写 codex/notes.md、learned.md、pitfalls.md、jobs/*.md、sop-drafts/*.md；"
              "临时文件放 /tmp（`mktemp -d`）；跟进事项用 `python3 -m odo todo add / note`，要改代码或手册用 `python3 -m odo dev add` 提给开发。",
    "本机浏览器": "查网页（官网、公开页面）用 `python3 -m odo web-read <网址> --wait-text <关键字>`（机器人自己的浏览器，不碰主人的）；"
                "不要自己拉起带 `--remote-debugging-port` 的 Chrome。要登录才能看的后台用对应的 odo 命令。",
}


# ---------- 拆命令 ----------

def split_heredocs(cmd):
    """把 heredoc 正文摘出来：返回 (正文列表, 去掉正文后的命令)"""
    lines, bodies, rest, i = cmd.split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        rest.append(line)
        i += 1
        for m in HEREDOC.finditer(line):
            if line[max(0, m.start() - 1):m.start()] == "<":  # <<< here-string
                continue
            tag, body = m.group(3), []
            while i < len(lines) and (lines[i].strip() if m.group(1) else lines[i].rstrip()) != tag:
                body.append(lines[i])
                i += 1
            i += 1  # 结束标记那行
            bodies.append("\n".join(body))
    return bodies, "\n".join(rest)


def split_segments(cmd):
    """按引号外的 ; && || | 换行 拆成一段段"""
    segs, cur, q, i = [], [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if q:
            cur.append(c)
            if c == "\\" and q == '"' and i + 1 < len(cmd):
                cur.append(cmd[i + 1])
                i += 1
            elif c == q:
                q = None
        elif c in "'\"":
            q = c
            cur.append(c)
        elif c == "\\" and i + 1 < len(cmd):
            cur.append(cmd[i:i + 2])
            i += 1
        elif c in ";|\n" or (c == "&" and cmd[i + 1:i + 2] == "&"):
            segs.append("".join(cur))
            cur = []
            if cmd[i:i + 2] in ("&&", "||"):
                i += 1
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return [s.strip() for s in segs if s.strip()]


def words(seg):
    """粗分词（去引号），够判命令名和参数用"""
    out = []
    for m in re.finditer(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"|(\S+)", seg):
        out.append(next(g for g in m.groups() if g is not None))
    return out


def verb_of(ws):
    i = 0
    while i < len(ws) and (ws[i] in PREFIX or re.match(r"^[A-Za-z_]\w*=", ws[i])):
        i += 1
    return (ws[i] if i < len(ws) else ""), ws[i + 1:]


def _is_odo(ws):
    v, args = verb_of(ws)
    return bool(RUNNERS.match(os.path.basename(v))) and args[:2] == ["-m", "odo"]


# ---------- 三条规则 ----------

def _resolve(path, cwd):
    """解析成绝对路径；带变量、命令替换或不知道当前目录的相对路径解析不了，返回 None"""
    path = path.strip().strip("'\"")
    if not path:
        return None
    path = re.sub(r"^\$\{?HOME\}?(?=/|$)", "~", path)
    if "$" in path or "`" in path:
        return None
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        if not cwd:
            return None
        path = os.path.join(cwd, path)
    return os.path.realpath(path)


def repo_violation(path, cwd=None):
    """写到 Odo 仓库里手册范围外的文件：返回仓库内相对路径，不是就 None"""
    if not path or path.startswith("/dev/"):
        return None
    full = _resolve(path, cwd)
    if not full:
        return None
    for root in REPOS:
        if full == root or full.startswith(root + os.sep):
            rel = os.path.relpath(full, root)
            if rel.startswith(".claude" + os.sep) or rel.startswith(".git" + os.sep):  # 开发会话的 worktree、git 内部不归这里管
                return None
            return None if any(rx.search(rel) for rx in ALLOWED_WRITES) else rel
    return None


def _cred_in(text):
    m = CRED.search(text or "")
    return m.group(0) if m else None


def _script_files(args, cwd):
    """runner 后面跟的本机脚本文件（~/Projects 里的仓库代码不扫，扫临时脚本）"""
    out = []
    for a in args:
        if a.startswith("-") or not SCRIPT_EXT.search(a):
            continue
        full = _resolve(a, cwd)
        if not full or full.startswith(os.path.realpath(os.path.expanduser("~/Projects")) + os.sep):
            continue
        if os.path.isfile(full) and os.path.getsize(full) < 2_000_000:
            out.append(full)
    return out


def _write_targets(seg, ws):
    """这一段命令要写的文件（引号里的 > 是代码里的比较，不算重定向）"""
    bare = re.sub(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", lambda m: '""' if re.search(r"[\s()=;<>{}]", m.group(0)) else m.group(0), seg)
    out = [m.group(2) for m in re.finditer(r"(^|[^<>&\d=-])>>?\s*([^\s;&|<>()]+)", bare) if not m.group(2).startswith("&")]
    out += [m.group(1) for m in re.finditer(r"&>>?\s*([^\s;&|<>()]+)", bare)]  # &> file
    out = [t for t in out if t]
    v, args = verb_of(ws)
    pos = [a for a in args if not a.startswith("-")]
    if v == "tee":
        out += pos
    elif v == "sed" and any(a.startswith("-i") for a in args):
        out += [a for a in pos if a][1:]  # 第一个是 sed 脚本（BSD 的 -i '' 空串跳过）
    elif v in ("cp", "mv", "install", "ln", "rsync") and len(pos) >= 2:
        out.append(pos[-1])
    elif v in ("rm", "touch", "truncate"):
        out += pos
    return out


def _code_writes(code):
    """Python / Node 代码里写文件的路径"""
    rx = (r"open\(\s*(['\"])([^'\"]+)\1\s*,\s*(['\"])[^'\"]*[wax+]",
          r"Path\(\s*(['\"])([^'\"]+)\1\s*\)\s*\.\s*(write_text|write_bytes|unlink|touch)",
          r"(writeFileSync|appendFileSync|writeFile|appendFile)\(\s*(['\"])([^'\"]+)\2")
    out = []
    for r in rx:
        for m in re.finditer(r, code or ""):
            out.append(m.group(3) if r.startswith("(write") else m.group(2))
    return out


def _lark_write(ws):
    """lark-cli 的这一段是不是写操作：返回动作名"""
    if "--help" in ws or "-h" in ws:
        return None
    i = next((k for k, w in enumerate(ws) if os.path.basename(w) == "lark-cli"), None)
    if i is None:
        return None
    sub = [w for w in ws[i + 1:] if not w.startswith("-")][:4]
    for w in sub:
        if LARK_WRITE_PLUS.match(w) or w in LARK_WRITE_WORD:
            return " ".join(sub[:3])
    if sub[:1] == ["api"] and len(sub) > 1 and sub[1].upper() in ("POST", "PUT", "PATCH", "DELETE"):
        return " ".join(sub[:3])
    return None


def check_shell(cmd, cwd=None):
    """一条 shell 命令。命中返回 (规则, 说明)，没事返回 None"""
    if isinstance(cmd, list):
        cmd = cmd[-1] if len(cmd) >= 3 and cmd[1] in ("-lc", "-c") else " ".join(cmd)
    cmd = str(cmd or "")
    bodies, rest = split_heredocs(cmd)
    if CRED_ANY.search(rest):
        return "凭证", "打印环境变量里的密钥或读钥匙串"
    segs = split_segments(rest)
    code = []  # (代码, 当时的目录, 在本机跑?)
    for seg in segs:
        ws = words(seg)
        v, args = verb_of(ws)
        base = os.path.basename(v)
        remote = "ssh" in ws or "docker" in ws
        n_doc = sum(1 for m in HEREDOC.finditer(seg) if seg[max(0, m.start() - 1):m.start()] != "<")
        for _ in range(n_doc):  # 这一段带的 heredoc 正文：都当代码看
            if bodies:
                code.append((bodies.pop(0), cwd, not remote))
        if base == "cd":
            cwd = _resolve(args[0], cwd) if args else os.path.expanduser("~")
            continue
        # 凭证：读 .env / odo.env 之类的文件
        if base in FILE_READERS or RUNNERS.match(base):
            for a in args:
                if not a.startswith(("-", "!")) and ENV_FILE.match(os.path.basename(a)):
                    return "凭证", f"读凭证文件 {os.path.basename(a)}"
        # lark-cli 写
        lw = _lark_write(ws)
        if lw:
            return "lark-cli", f"lark-cli {lw}"
        # 改仓库：重定向、tee、sed -i、cp/mv/rm
        for t in _write_targets(seg, ws):
            rel = repo_violation(t, cwd)
            if rel:
                return "改仓库", f"写 {rel}"
        if _is_odo(ws):  # odo 自己的命令：参数里出现什么词都不算
            continue
        if base not in READ_VERBS and CHROME_CDP_SPAWN.search(seg):
            return "本机浏览器", "不要自己起带调试端口的 Chrome，公开网页请用 `odo web-read`"
        if base in READ_VERBS and "<<" not in seg:
            continue
        if base != "lark-cli":  # lark-cli 本身上面判过了（--help、读照常）
            code.append((seg, cwd, not remote))
        if RUNNERS.match(base) or remote:
            for f in _script_files(args, cwd):
                try:
                    with open(f, encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                hit = _cred_in(text)
                if hit:
                    return "凭证", f"脚本 {os.path.basename(f)} 里直接取凭证（{hit}）"
                if LARK_IN_CODE.search(text):
                    return "lark-cli", f"脚本 {os.path.basename(f)} 里用 lark-cli 写飞书"
    code += [(b, cwd, True) for b in bodies]
    for c, at, local in code:
        hit = _cred_in(c)
        if hit:
            return "凭证", f"临时代码直接取凭证（{hit}）"
        if CHROME_CDP_SPAWN.search(c):
            return "本机浏览器", "不要自己起带调试端口的 Chrome，公开网页请用 `odo web-read`"
        if LARK_IN_CODE.search(c):
            return "lark-cli", "代码里用 lark-cli 写飞书"
        for t in (_code_writes(c) if local else ()):
            rel = repo_violation(t, at)
            if rel:
                return "改仓库", f"写 {rel}"
    return None


PATCH_FILE = re.compile(r"^\*\*\* (Add|Update|Delete) File:\s*(.+?)\s*$|^\*\*\* Move to:\s*(.+?)\s*$", re.M)


def check_patch(patch, cwd=None):
    """一次 apply_patch"""
    patch = str(patch or "")
    for m in PATCH_FILE.finditer(patch):
        path = m.group(2) or m.group(3)
        rel = repo_violation(path, cwd)
        if rel:
            return "改仓库", f"写 {rel}"
    added = "\n".join(l[1:] for l in patch.split("\n") if l.startswith("+"))
    paths = [m.group(2) or m.group(3) for m in PATCH_FILE.finditer(patch)]
    if any(SCRIPT_EXT.search(p or "") for p in paths):
        hit = _cred_in(added)
        if hit:
            return "凭证", f"写取凭证的脚本（{hit}）"
        if LARK_IN_CODE.search(added):
            return "lark-cli", "写用 lark-cli 改飞书的脚本"
    return None


def check(tool_name, tool_input, cwd=None):
    tool_input = tool_input if isinstance(tool_input, dict) else {"command": tool_input}
    if tool_name == "apply_patch":
        return check_patch(tool_input.get("command") or tool_input.get("input") or tool_input.get("patch"), cwd)
    cmd = tool_input.get("command") or tool_input.get("cmd")
    code = tool_input.get("code") or tool_input.get("source") or tool_input.get("script")  # node_repl 的 js 等
    for text in (cmd, code):
        if isinstance(text, str) and CODEX_CONFIG.search(text):
            return "凭证", "读 Codex 配置（里面可能有密钥）"
    for text in (cmd, code):
        if isinstance(text, str) and DESKTOP_BROWSER.search(text):
            return "本机浏览器", "打开本机浏览器窗口"
    if isinstance(code, str):
        if CHROME_CDP_SPAWN.search(code):
            return "本机浏览器", "不要自己起带调试端口的 Chrome，公开网页请用 `odo web-read`"
    return check_shell(cmd, cwd) if isinstance(cmd, str) and cmd else None


# ---------- hook ----------

def redact(s, n=300):
    s = re.sub(r"eyJ[\w-]{8,}\.[\w.-]+|\b[tu]-[\w-]{20,}|\b[A-Za-z0-9_\-]{32,}\b", "‹…›", " ".join(str(s or "").split()))
    return s if len(s) <= n else s[:n - 1] + "…"


def message(rule, why):
    return (f"Odo 守卫拦下了这一步（{rule}：{why}）。{TIPS[rule]}"
            "没有合适的 odo 命令就 `python3 -m odo dev add` 提需求或问主人，不要换个写法绕过。")


def record(rule, why, tool_name, text, env, mode):
    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "mode": mode, "rule": rule, "why": why, "tool": tool_name,
             "agent": env.get("ODO_AGENT"), "run": env.get("ODO_RUN"), "command": redact(text)}
    try:
        d = os.path.join(env.get("ODO_DATA_DIR") or os.path.join(ROOT, "data"), "codex")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "guard.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
    # 记到服务端这一轮；后台跑，不拖这条命令。没有 hub 凭证的会话不起
    if env.get("ODO_RUN") and env.get("ODO_GUARD_REPORT", "1") == "1" and env.get("ODO_HUB_URL") and env.get("ODO_HUB_TOKEN"):
        # 上报不带这一轮的会话类型：权限窄的会话记运行记录会被它自己的权限拦下；参数里已经写明了是哪一轮、哪类会话
        rep_env = {k: v for k, v in env.items() if k not in ("ODO_AGENT", "ODO_RUN", "ODO_SUBJECT")}
        try:
            subprocess.Popen([sys.executable, "-m", "odo", "run", "event", env["ODO_RUN"], "--type",
                              "guard.denied" if mode == "enforce" else "guard.observed", "--tool", rule,
                              "--detail", why, "--args", entry["command"], "--agent", env.get("ODO_AGENT") or ""],
                             cwd=ROOT, env=rep_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            pass


def hook_main(stdin_text, env=None):
    """返回 (退出码, stderr)"""
    env = os.environ if env is None else env
    mode = (env.get("ODO_GUARD") or "enforce").strip()
    if mode == "off" or not env.get("ODO_AGENT"):
        return 0, ""
    try:
        data = json.loads(stdin_text or "{}")
    except ValueError:
        return 0, ""
    tool, inp = data.get("tool_name") or "", data.get("tool_input") or {}
    try:
        hit = check(tool, inp, data.get("cwd"))
    except Exception:  # 守卫自己出错不能卡住代回
        return 0, ""
    if not hit:
        return 0, ""
    rule, why = hit
    text = (inp.get("command") or inp.get("cmd") or inp.get("code")) if isinstance(inp, dict) else inp
    record(rule, why, tool, text if isinstance(text, str) else json.dumps(text, ensure_ascii=False), env, mode)
    if mode != "enforce":
        return 0, ""
    return 2, message(rule, why)


if __name__ == "__main__":
    code, err = hook_main(sys.stdin.read())
    if err:
        sys.stderr.write(err + "\n")
    sys.exit(code)
