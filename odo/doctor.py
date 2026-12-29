"""装配体检：一项一项查，全绿才算装好。给帮人装配的 Claude / Codex 用，每做完一步跑一次。

    python3 -m odo doctor              查一遍（只读）
    python3 -m odo doctor --fix        顺手建好 Codex 目录、写守卫 hook 并信任它、生成存口令用的钥匙、收进自带的能力
    python3 -m odo doctor --send-test  再给主人发一条自检消息（会真的发）

退出码：0 全过；1 有没过的（✗）。⚠ 是可选项没配，不算失败。
"""
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import urllib.request

from . import botconfig

OK, BAD, WARN = "✓", "✗", "⚠"


def _port_ok(hostport, timeout=3):
    host, _, port = hostport.rpartition(":")
    try:
        with socket.create_connection((host or "127.0.0.1", int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def codex_bin():
    from .codexreply import CODEX
    if os.path.exists(CODEX):
        return CODEX
    return shutil.which("codex")


def ensure_vault_key(env_file):
    """没有 ODO_VAULT_KEY 就生成一把，写进凭证文件。已经有的绝不动：换了钥匙，以前存的口令就解不开了。
    返回 "ok"（环境里有）、"file"（文件里有、这个终端还没读到）、"new"（刚写进去）、"none"（没有凭证文件，写不了）"""
    if len(os.environ.get("ODO_VAULT_KEY") or "") >= 32:
        return "ok"
    if not os.path.exists(env_file):
        return "none"
    with open(env_file, encoding="utf-8") as f:
        text = f.read()
    if any(line.strip().split("=", 1)[0].replace("export ", "").strip() == "ODO_VAULT_KEY" for line in text.splitlines()):
        return "file"
    with open(env_file, "a", encoding="utf-8") as f:
        f.write(("" if not text or text.endswith("\n") else "\n") + f"ODO_VAULT_KEY={secrets.token_hex(32)}\n")
    os.chmod(env_file, 0o600)
    return "new"


def extras(hub):
    """可选项：表格的通用口子、在原信上回复、复制整张表、签名里的 SVG 图标。没配只提示，不算没装好"""
    from . import config, larkrun
    if hub:
        return [(WARN, "表格的通用口子", "双机模式：lark-cli、resvg_py、ODO_SCOPES_L2 都在服务端装、在服务端配（SETUP_FOR_AI.md「表格的通用口子」）")]
    lack = [] if config.L2_ON else ["没开通第二批用户权限"]
    try:
        larkrun._bin()
    except larkrun.LarkError:
        lack.append("没装 lark-cli")
    out = [(WARN, "表格的通用口子", "、".join(lack) + "：要用照 SETUP_FOR_AI.md「表格的通用口子」配") if lack else
           (OK, "表格的通用口子", "权限开了，lark-cli 找得到")]
    if config.L2_ON:
        try:
            import resvg_py  # noqa: F401
        except ImportError:
            out.append((WARN, "邮件签名图标", "没装 resvg_py：签名里的 SVG 小图标会去掉（python3 -m pip install --user resvg_py）"))
    return out


def checks(fix=False, send_test=False):
    """逐项返回 (状态, 名目, 说明)"""
    out = []

    def add(ok, name, note=""):
        out.append((ok, name, note))

    # 1. 配置
    if botconfig.exists():
        try:
            with open(botconfig.PATH, encoding="utf-8") as f:
                json.load(f)
            add(OK, "odo.config.json", f"名字 {botconfig.NAME}，slug {botconfig.SLUG}，主人 {botconfig.OWNER_NAME}")
        except ValueError as e:
            add(BAD, "odo.config.json", f"不是合法 JSON：{e}")
    else:
        add(BAD, "odo.config.json", "还没有：照 odo.config.example.json 生成一份（SETUP_FOR_AI.md 第 2 步）")
    from . import identity
    if botconfig.OWNER_TZ:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(botconfig.OWNER_TZ)
            add(OK, "主人的时区", botconfig.OWNER_TZ)
        except Exception:
            add(BAD, "主人的时区", f"不认识「{botconfig.OWNER_TZ}」：owner.timezone 要填 America/Los_Angeles 这种写法")
    if botconfig.MOODS:
        add(OK, "状态尾标", "、".join(f"{k}{v[0]}" for k, v in botconfig.MOODS.items()))
    persona = os.path.join(botconfig.ROOT, "docs", "persona.md")
    if os.path.exists(persona) and "（在这里写" in open(persona, encoding="utf-8").read():
        add(BAD, "docs/persona.md", "人设模板里还有没填的「（在这里写…）」")
    else:
        add(OK, "docs/persona.md", identity.WHO)

    try:
        import lark_oapi  # noqa: F401
        add(OK, "Python 依赖", "lark-oapi 已装")
    except ImportError:
        add(BAD, "Python 依赖", "缺 lark-oapi：python3 -m pip install --user -r requirements.txt")

    # 2. 凭证
    hub = os.environ.get("ODO_HUB_URL")
    need = ["FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_OWNER_OPEN_ID", "FEISHU_OWNER_CHAT_ID"]
    if hub:
        need = ["ODO_HUB_URL", "ODO_HUB_TOKEN"]
    miss = [k for k in need if not os.environ.get(k)]
    env_file = os.path.expanduser(f"~/.config/feishu/{botconfig.SLUG}.env")
    if miss:
        add(BAD, "环境变量", f"缺 {'、'.join(miss)}（写在 {env_file}，再 source 一下）")
    else:
        add(OK, "环境变量", "双机模式：命令转给 " + hub if hub else "单机模式")
    if not os.path.exists(env_file):
        add(WARN, "凭证文件", f"{env_file} 不存在：launchd 起的服务读不到凭证")

    # 3. 飞书
    if not hub and not miss:
        try:
            from .feishu import client
            bot = client().bot_info()
            add(OK, "飞书应用", f"机器人「{bot.get('app_name') or bot.get('bot_name') or '?'}」能拿到令牌")
        except Exception as e:  # noqa: BLE001
            add(BAD, "飞书应用", f"拿不到机器人信息：{e}（App ID / Secret 不对，或应用还没发版、没开机器人能力）")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{os.environ.get('ODO_PORT', '8765')}/api/health", timeout=3) as r:
            h = json.load(r)
        ln = h.get("listener") or {}
        if ln.get("connected"):
            add(OK, "后台服务", "在跑，飞书长连接已连上")
        else:
            add(BAD, "后台服务", f"在跑，但长连接没连上：{ln.get('error') or '看 serve 日志'}（开放平台要选「长连接接收事件」并发版）")
    except OSError:
        add(WARN if hub else BAD, "后台服务", f"本机 127.0.0.1:{os.environ.get('ODO_PORT', '8765')} 没响应：`python3 -m odo serve` 没在跑（双机模式下在服务器上跑，可忽略）")

    # 4. Codex
    cx = codex_bin()
    if cx:
        add(OK, "Codex 命令行", cx)
    else:
        add(BAD, "Codex 命令行", "找不到：装 ChatGPT 桌面版（自带 codex）或 `npm i -g @openai/codex`，别处的设 ODO_CODEX_BIN")
    proxy = botconfig.MODEL_PROXY
    if proxy:
        add(OK if _port_ok(proxy) else BAD, "模型代理", f"{proxy} {'能连上' if _port_ok(proxy) else '连不上：代理没起，或 runtime.model_proxy 写错'}")
    else:
        add(WARN, "模型代理", "没配：Codex 用自己的登录直连（用 OpenCodex 的话填 runtime.model_proxy）")
    from . import codexhome
    if fix and cx:
        split = codexhome.ensure()
        trust = codexhome.trust_hooks(cx)
        add(OK if trust == "trusted" else BAD, "守卫 hook", trust + (f"；这几项不是软链接：{split}" if split else ""))
    else:
        hooks = os.path.join(codexhome.HOME, "hooks.json")
        if os.path.exists(hooks):
            add(OK, "Codex 目录", f"{codexhome.HOME}（守卫是否已信任，跑 --fix 会确认）")
        else:
            add(BAD, "Codex 目录", f"{codexhome.HOME} 还没建：跑 `python3 -m odo doctor --fix`")
    auth = os.path.join(codexhome.USER_HOME, "auth.json")
    if not os.path.exists(auth) and not proxy:
        add(BAD, "Codex 登录", f"{auth} 不存在：先在终端跑一次 `codex login`")

    # 5. 护栏
    from . import style
    bad = style.check("好问题！为您核验如下：经过全面梳理，相关事项已形成闭环。")
    add(OK if bad else BAD, "说话检查", f"拦下了 {len(bad)} 处 AI 腔" if bad else "没拦住明显的 AI 腔，style.py 可能被改坏了")
    from . import systems, groups
    for name, load in (("odo/systems.json", systems.all_systems), ("odo/groups.json", groups.all_groups)):
        try:
            n = len(load() or {})
            add(OK, name, f"登记了 {n} 个" if n else "空的（还没接业务系统 / 没登记群，正常）")
        except Exception as e:  # noqa: BLE001
            add(BAD, name, f"读不了：{e}")

    from . import secretcard
    if secretcard.KINDS:   # 收账号密码的卡（secret-card）要用；双机模式下钥匙在服务端
        made = ensure_vault_key(env_file) if fix and not hub else ""
        key_ok = len(os.environ.get("ODO_VAULT_KEY") or "") >= 32
        try:
            import cryptography  # noqa: F401
            lib = True
        except ImportError:
            lib = False
        if key_ok and lib:
            add(OK, "口令保险箱", f"能收 {len(secretcard.KINDS)} 种口令，钥匙已配")
        elif lib and made in ("new", "file"):
            add(OK, "口令保险箱", f"钥匙{'刚生成，' if made == 'new' else ''}在 {env_file} 里，重启后台服务后生效（别改别删，换了以前存的就解不开）")
        else:
            why = "、".join(x for x in ("" if lib else "缺 cryptography（pip install cryptography）",
                                        "" if key_ok else "没配 ODO_VAULT_KEY（跑 doctor --fix 自动生成）") if x)
            own = set(secretcard.KINDS) - set(secretcard.BUILTIN)   # 自己登记了要收的口令，才算没装好
            add(BAD if own and not hub else WARN, "口令保险箱", f"发不了密码卡：{why}" + ("（双机模式看服务端的配置）" if hub else ""))

    if fix:   # 自带的通用能力：双机模式会自动转到服务端执行
        r = subprocess.run([sys.executable, "-m", "odo", "ability", "seed"], cwd=botconfig.ROOT, capture_output=True, text=True)
        add(OK if not r.returncode else BAD, "自带的能力", (r.stdout or r.stderr).strip().split("\n")[-1])

    # 6. 可选
    out += extras(hub)

    # 7. 自检消息
    if send_test:
        to = os.environ.get("FEISHU_OWNER_CHAT_ID")
        if not to:
            add(BAD, "自检消息", "没配 FEISHU_OWNER_CHAT_ID")
        else:
            try:
                from . import send
                send.send_note(to, f"{botconfig.NAME} 装好了，这是一条自检消息。", "odo.doctor")
                add(OK, "自检消息", "发给主人了，去飞书看一眼")
            except Exception as e:  # noqa: BLE001
                add(BAD, "自检消息", f"没发出去：{e}（错误里会写缺哪个权限，照着在开放平台开通再发版）")
    return out


def main(a):
    rows = checks(fix=getattr(a, "fix", False), send_test=getattr(a, "send_test", False))
    w = max(len(r[1]) for r in rows)
    for ok, name, note in rows:
        print(f"{ok} {name.ljust(w)}  {note}")
    bad = sum(1 for r in rows if r[0] == BAD)
    print(f"\n{'全部通过' if not bad else f'{bad} 项没过'}")
    return 1 if bad else 0


def add_parser(sub):
    s = sub.add_parser("doctor", help="装配体检：配置、凭证、飞书、后台服务、Codex、守卫、说话检查，一项项看")
    s.add_argument("--fix", action="store_true", help="顺手建好 Codex 目录、写守卫 hook 并信任它、生成存口令用的钥匙、收进自带的能力")
    s.add_argument("--send-test", action="store_true", help="给主人发一条自检消息（会真的发）")


if __name__ == "__main__":
    sys.exit(main(None))
