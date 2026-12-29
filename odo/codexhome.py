"""机器人自己的 Codex 目录 ~/.codex-<slug>：代回跑的对话存这里，不出现在主人的 Codex 应用里。

登录、配置、技能、插件还是用 ~/.codex 那一份（软链接，主人改了这边马上跟着变）；
对话、记忆、运行库各存各的。hooks.json 不共享：这里只挂代回的守卫（odo/guard.py），
主人自己的 Codex 不受影响。Codex 只跑「信任过」的 hook（app-server 不认 --dangerously-bypass-hook-trust），
信任记在 config.toml 的 [hooks.state."<hooks.json 路径>:pre_tool_use:0:0"] trusted_hash；config.toml 是共享的，
这一条只对 ~/.codex-<slug>/hooks.json 有效，主人自己的 Codex 用不到。代回启动时 trust_hooks 自动补上（守卫内容变了 hash 会变）。代回跑 codex 时带 CODEX_HOME=HOME（codexreply._run_codex）。
"""
import json
import os

from . import botconfig
import re
import sys

USER_HOME = os.path.expanduser("~/.codex")
HOME = os.path.expanduser(os.environ.get("ODO_CODEX_HOME") or f"~/.codex-{botconfig.SLUG}")
# 专业 Agent（只读、只办一类事的子 Agent）自己的 Codex 目录：和代回共用一个目录会带上代回的记忆、全局 AGENTS.md 和全部 MCP，
# 查一次小事也要几十万输入 token。登录、配置照样软链接，对话、记忆各存各的
AGENT_HOME = os.path.expanduser(os.environ.get("ODO_AGENT_CODEX_HOME") or f"~/.codex-{botconfig.SLUG}-agents")
GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard.py")
# 全局规则用机器人自己的短版，不链主人的 ~/.codex/AGENTS.md（那份讲开发、提交、部署，每次调模型都带着）
AGENTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "codex-home", "AGENTS.md")
SHARED = ("auth.json", "auth.json.lock", "auth.lock", "config.toml", "opencodex-catalog.json",
          "skills", "agents", "rules", "plugins", "mcp", "computer-use", "vendor_imports", ".tmp")


def ensure(home=None, src=None):
    """建好目录、补上缺的软链接。返回被换成独立文件的共享项：登录会两边各刷各的，要人看，这里不动它"""
    home, src = home or HOME, src or USER_HOME
    os.makedirs(home, mode=0o700, exist_ok=True)
    split = []
    for name in SHARED:
        s, d = os.path.join(src, name), os.path.join(home, name)
        if os.path.islink(d):
            continue
        if os.path.exists(d):
            split.append(name)
        elif os.path.exists(s):
            os.symlink(s, d)
    if not link_agents(home):
        split.append("AGENTS.md")
    write_hooks(home)
    return split


def link_agents(home=None, target=None):
    """~/.codex-<slug>/AGENTS.md 链到机器人自己的短版；以前链到 ~/.codex 的换掉。是独立文件（有人手改过）就不动，返回 False"""
    d, target = os.path.join(home or HOME, "AGENTS.md"), target or AGENTS
    if os.path.islink(d):
        if os.readlink(d) == target:
            return True
        os.remove(d)
    elif os.path.exists(d):
        return False
    os.symlink(target, d)
    return True


def hooks_config(python=None, guard=None):
    cmd = f'"{python or sys.executable}" -I "{guard or GUARD}"'
    return {"hooks": {"PreToolUse": [{"name": "odo-guard", "matcher": "*",
                                      "hooks": [{"type": "command", "command": cmd, "timeout": 15}]}]}}


def write_hooks(home=None):
    """生成代回自己的 hooks.json（以前是软链到 ~/.codex 的，先拆掉链接）。内容没变不重写"""
    path = os.path.join(home or HOME, "hooks.json")
    text = json.dumps(hooks_config(), ensure_ascii=False, indent=2) + "\n"
    if os.path.islink(path):
        os.remove(path)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return path
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _guard_hook(conn, deadline, cwd):
    r = conn.request("hooks/list", {"cwds": [cwd]}, deadline)
    for e in r.get("data") or []:
        for h in e.get("hooks") or []:
            if "guard.py" in (h.get("command") or "") and h.get("eventName") in ("preToolUse", "pre_tool_use", None):
                return h
    return None


def set_trust(config_path, key, digest):
    """在 config.toml 里写 / 改这一条 hook 的信任（只动这一个表）"""
    try:
        with open(config_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        text = ""
    head = f'[hooks.state."{key}"]'
    line = f'trusted_hash = "{digest}"'
    if head in text:
        i = text.index(head) + len(head)
        j = text.find("\n[", i)
        block = text[i:j if j >= 0 else len(text)]
        new = re.sub(r'(?m)^trusted_hash\s*=.*$', line, block) if "trusted_hash" in block else block.rstrip("\n") + "\n" + line + "\n"
        text = text[:i] + new + (text[j:] if j >= 0 else "")
    else:
        text = text.rstrip("\n") + f"\n\n# 代回的守卫（odo/guard.py）：只对机器人自己的 Codex 目录里的 hooks.json 有效，由 odo 自动维护\n{head}\n{line}\n"
    with open(config_path, "w", encoding="utf-8") as f:
        f.write(text)


def trust_hooks(codex, home=None, cwd=None, timeout=60):
    """确认守卫 hook 是信任状态，不是就写上信任。返回 trusted / missing / 出错原因"""
    import time
    from . import codexapp
    home = home or HOME
    cwd = cwd or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    conn = codexapp._Conn([codex, *(agent_args(home) if home == AGENT_HOME else args(home)), "app-server"], dict(os.environ, CODEX_HOME=home), cwd)
    try:
        deadline = time.time() + timeout
        conn.request("initialize", {"clientInfo": codexapp.CLIENT}, deadline)
        conn.send({"method": "initialized"})
        h = _guard_hook(conn, deadline, cwd)
        if not h:
            return "missing"
        if h.get("trustStatus") == "trusted":
            return "trusted"
        set_trust(os.path.realpath(os.path.join(home, "config.toml")), h["key"], h["currentHash"])
        h = _guard_hook(conn, deadline, cwd)
        return (h or {}).get("trustStatus") or "missing"
    except Exception as e:  # noqa: BLE001  起不来不能挡住代回
        return f"error: {e}"
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


# 代回用不到的 MCP / 插件，启动时关掉：技能清单每次调模型都带着，config.toml 仍和主人共享，只在起 codex 时覆盖。
OFF_MCP = botconfig.DISABLE_MCP          # odo.config.json 的 runtime.disable_mcp
OFF_PLUGINS = botconfig.DISABLE_PLUGINS  # odo.config.json 的 runtime.disable_plugins
# Codex 自带、代回用不到的功能：说明每次调模型都带着。
# goals：create_goal / get_goal / update_goal 代回从不调用。
# memories：Codex 自带的记忆，每条新对话开头塞上万字、后台整理也占额度，内容没人审；
# 值得留的由 memory-distill 从对话里整理成能力（codexmemory.py）。主人自己的 Codex 照开
OFF_FEATURES = ("goals", "memories")
# ~/.agents/skills 是主人个人开发和 lark-cli 技能（lark-cli 守卫也让改用 odo 命令）；机器人自己的在仓库 .agents/skills，~/.codex/skills 的照留
PERSONAL_SKILLS = os.path.expanduser("~/.agents/skills")


def _off_skills(src=None):
    base, out = src or PERSONAL_SKILLS, []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        p = os.path.join(base, n, "SKILL.md")
        if os.path.isfile(p):
            out.append(p)
    return out


def _toml_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def proxy_base_url():
    """代回的模型请求走哪个地址：环境变量 ODO_CODEX_BASE_URL（完整地址）优先，其次 ODO_CODEX_PROXY，
    再其次 odo.config.json 的 runtime.model_proxy（如本机代理 "127.0.0.1:10100"）。空 / none / direct / off = 不指定，
    照 ~/.codex/config.toml 和 Codex 自己的登录走。显式指定是为了和主人桌面端走哪条线解耦"""
    url = (os.environ.get("ODO_CODEX_BASE_URL") or "").strip()
    if url:
        return url.rstrip("/")
    proxy = (os.environ["ODO_CODEX_PROXY"] if "ODO_CODEX_PROXY" in os.environ else botconfig.MODEL_PROXY or "").strip()
    if not proxy or proxy.lower() in ("none", "direct", "off"):
        return ""
    if proxy.startswith(("http://", "https://")):
        return proxy.rstrip("/")
    return f"http://{proxy}/v1"


def args(home=None, skills_src=None, user_config=None):
    """codex 的启动参数：自带插件市场的路径必须在本目录下，写成 ~/.codex 的会被整个忽略（cua_repl、codex_app、computer-history、event-stream 都来自它）；
    配了模型代理就显式指定（proxy_base_url）；再关掉代回用不到的 MCP、插件、功能、个人技能"""
    out = ["-c", f'marketplaces.openai-bundled.source="{home or HOME}/.tmp/bundled-marketplaces/openai-bundled"']
    base_url = proxy_base_url()
    if base_url:
        out += ["-c", f"openai_base_url={_toml_str(base_url)}",
                "-c", f"experimental_realtime_ws_base_url={_toml_str(base_url)}"]
    for name in OFF_MCP:
        out += ["-c", f"mcp_servers.{name}.enabled=false"]
    for name in OFF_PLUGINS:
        out += ["-c", f"plugins.{name}.enabled=false"]
    for name in OFF_FEATURES:
        out += ["-c", f"features.{name}=false"]
    # skills.config 是数组，-c 会整个替换：主人 config.toml 里本来关掉的也要带上
    paths = _kept_off_skills(user_config) + [p for p in _off_skills(skills_src)]
    paths = list(dict.fromkeys(paths))
    if paths:
        out += ["-c", "skills.config=[" + ",".join("{path=" + _toml_str(p) + ",enabled=false}" for p in paths) + "]"]
    return out


def _kept_off_skills(user_config=None):
    """主人 config.toml 里 [[skills.config]] enabled = false 的路径"""
    try:
        text = open(user_config or os.path.join(USER_HOME, "config.toml"), encoding="utf-8").read()
    except OSError:
        return []
    out = []
    for block in re.findall(r"(?ms)^\[\[skills\.config\]\]\s*\n(.*?)(?=^\[|\Z)", text):
        m = re.search(r'(?m)^path\s*=\s*"([^"]+)"', block)
        if m and re.search(r"(?m)^enabled\s*=\s*false", block):
            out.append(m.group(1))
    return out


# ---- 专业 Agent ----
# 只留跑命令要用的 node_repl（Codex 在它里面调 exec_command，守卫照样拦）；别的 MCP 全关：只读的专业 Agent 不该碰业务 MCP，也省额度
AGENT_KEEP_MCP = ("node_repl",)
AGENT_OFF_FEATURES = ("chronicle",)


def ensure_agent(home=None, src=None):
    """建好专业 Agent 的目录：共享项软链接，守卫 hooks.json 照写；不链 AGENTS.md（代回的全局规矩讲怎么回人，跟它无关）"""
    home, src = home or AGENT_HOME, src or USER_HOME
    os.makedirs(home, mode=0o700, exist_ok=True)
    split = []
    for name in SHARED:
        s, d = os.path.join(src, name), os.path.join(home, name)
        if os.path.islink(d):
            continue
        if os.path.exists(d):
            split.append(name)
        elif os.path.exists(s):
            os.symlink(s, d)
    a = os.path.join(home, "AGENTS.md")
    if os.path.islink(a):
        os.remove(a)
    write_hooks(home)
    return split


def mcp_names(user_config=None):
    """config.toml 里配了的 MCP 名字（顶层的 [mcp_servers.名字]）"""
    try:
        with open(user_config or os.path.join(USER_HOME, "config.toml"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []
    return list(dict.fromkeys(re.findall(r"(?m)^\[mcp_servers\.([\w-]+)\]\s*$", text)))


def agent_args(home=None, user_config=None, skills_src=None):
    """专业 Agent 起 codex 的参数：在代回那套之上，关掉除 node_repl 外的全部 MCP，不读仓库里的 AGENTS.md（那份多半讲开发和发版）"""
    out = args(home or AGENT_HOME, skills_src=skills_src, user_config=user_config)
    for name in mcp_names(user_config):
        if name not in AGENT_KEEP_MCP and name not in OFF_MCP:
            out += ["-c", f"mcp_servers.{name}.enabled=false"]
    for name in AGENT_OFF_FEATURES:
        out += ["-c", f"features.{name}=false"]
    out += ["-c", "project_doc_max_bytes=0"]
    return out
