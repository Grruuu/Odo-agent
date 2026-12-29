"""工具权限分级（主人 11-27，参考 Managed Agents 的工具权限策略 P0）。

以前什么能做、要不要先问，全写在手册里，靠模型自觉；现在每条 odo 命令登记一个档，每类会话只开它该用的档，
在服务端执行命令前判一次（hubclient.run_cli）。

档：
  read      只读：查数、翻会话、看在办
  write     改 Odo 自己的东西：在办、能力、开发需求、表情、Typing、日报
  send      对人说话：发消息、卡片、加急、改已发的消息
  business  改业务系统：飞书表、替人发邮件、接入的业务系统
  confirm   改了收不回的：撤回消息……（只登记，先不额外拦）

会话类型（ODO_AGENT，代回进程按对话类型给）：
  reply / todo / job / handoff            私聊（不分系统，主人 12-02）、在办、定时、转交：全开（照手册，写操作该先问的照问）
  test                                    测试：只开 read / write / send（发也只发主人，手册管）
没带 ODO_AGENT 的（Claude 开发会话、主人自己跑）不判。

观察期：服务端上 ODO_POLICY 不是 enforce 时只记 tool.denied、照常执行。跑几天看记录没误拦，再改成 enforce。

按人（这个人 + 这项能力）：私聊的那一轮知道在替谁办（ODO_SUBJECT），
改业务系统的命令带 --user 时，只该用他本人的身份（加上主人本人）。他在那个系统有没有账号、有没有授权、这次点没点确认，
由各系统自己判：飞书用他本人的授权，接入的业务系统按它自己的账号和确认流程。
ODO_POLICY_PERSON=enforce 才拦，默认只记 tool.denied（detail 带 person:），看几天没误拦再开。
"""
import os

TIERS = ("read", "write", "send", "business", "confirm")

# 子命令单独定档的；没列的子命令按命令的默认档。
# 自己加了带子命令的命令（接业务系统的那种），在这里登记：命令 → (只读的子命令, 只读的档, 其余子命令的档)
SUB = {
    "todo": ({"list", "show", "stats", "stale", "urgent-report"}, "read", "write"),
    "ability": ({"list", "show"}, "read", "write"),
    "decision": ({"list"}, "read", "write"),
    "leave": ({"status"}, "read", "write"),  # set / clear 只记他自己说的休假
    "dev": ({"list", "show"}, "read", "write"),
    "later": ({"list"}, "read", "send"),
    "review": ({"list", "due", "fetch"}, "read", "send"),
    "takeover": ({"list"}, "read", "write"),
    "usermail": ({"list", "read", "search", "thread", "show", "history", "folders", "labels", "triage", "attachment-url"}, "read", "business"),
    "run": ({"list", "show", "sent", "sessions", "stats"}, "read", "write"),
    "codex-health": ({"status", "history"}, "read", "write"),
    "meeting": ({"rooms", "list", "status"}, "read", "business"),
    "lark": ({"commands", "read", "status", "list"}, "read", "business"),  # run：用提的人本人的身份跑 lark-cli 的表格命令，改和删先发确认卡
    "roster": ({"list"}, "read", "write"),  # 智能体名单：记一位，发出去的名单卡跟着改
}
# 子命令自己另定一档的（不是读、也不是这个命令的默认档）
SUB_TIER = {("dev", "card"): "send",   # 开发进度卡：对人发卡片、改卡片
            ("todo", "card"): "send",   # 任务卡：给提的人发卡片、改卡片
            ("takeover", "set"): "send",   # 加接管：给主人发确认卡，他本人点了才生效
            ("takeover", "clear"): "send"}   # 撤接管：同样只给主人发确认卡

TOOL_TIER = {
    # 只读
    **{c: "read" for c in ("digest", "history", "who", "emoji-usage", "pending", "picked-up", "reply-closed", "discover-check", "reports",
                           "knowledge", "knowledge-read", "user-search", "user-scan",
                           "workday", "codex-memory", "codex-audit", "teach-audit", "tone-check", "doctor", "msg-image", "msg-file", "chat-pack", "doc-media", "drive-file", "doc-export",
                           "usermail-attachment", "web-read", "make-docx", "query-result-show",
                           "bitable-write", "bitable-read", "bitable-workflows", "bitable-workflow-status", "watch-probe", "msg-info", "chat-bots", "bot-search")},
    # 改 Odo 自己的东西
    **{c: "write" for c in ("thinking", "react", "ack", "done", "think", "report", "handoff", "sync", "add-chat", "doc-publish")},
    # 对人说话
    **{c: "send" for c in ("roster-post", "send-note", "send-card", "send-text", "send-raw", "send-image", "send-file", "send-choice", "choice",
                           "edit-note", "card-restyle", "urgent", "chat-rename", "chat-create", "bot-line", "chat-avatar", "query", "query-result", "mail-connect", "auth-card", "secret-card", "task-create")},
    # 改业务系统
    **{c: "business" for c in ("confirm-all", "bitable-update", "bitable-add", "bitable-delete", "bitable-split", "bitable-workflow-create", "bitable-workflow-update", "bitable-workflow-disable", "sheet-fill", "sheet-write", "sheet-update", "sheet-copy-col", "sheet-copy", "base-build", "chat-todo")},
    # 收不回的
    "recall": "confirm",
}

AGENT_TIERS = {
    "reply": set(TIERS), "todo": set(TIERS), "job": set(TIERS), "handoff": set(TIERS),
    "test": {"read", "write", "send"},
    "review": {"read", "write", "send"},
}

# 对话名里的类型 → 会话类型（codexreply.thread_name 的 kind）
KIND_AGENT = {"回复": "reply", "群聊": "reply", "派活": "reply", "发掘": "reply", "在办": "todo",
              "定时": "job", "转交": "handoff", "测试": "test", "开发需求": "reply", "复核": "review"}


def agent_for(kind):
    """对话类型 → 会话类型：先看 agents/*.md 的 kinds，没写的用内置表"""
    from . import agents
    m = agents.kind_map()
    return m.get(kind or "") or KIND_AGENT.get(kind or "", "reply")


def allowed_tiers(agent):
    from . import agents
    t = agents.tiers(agent) if agent else None
    return t if t is not None else AGENT_TIERS.get(agent, set(TIERS))


def tool_of(argv):
    """argv → (工具名, 档)。带子命令的工具名写成「todo add」"""
    if not argv:
        return "", "read"
    cmd = argv[0]
    flags = {a.split("=")[0] for a in argv[1:] if a.startswith("-")}
    if cmd == "later":       # later [chat_id] 是只读查看队列；--send-now / --cancel 才算发/改队列
        return "later", "send" if {"--send-now", "--cancel"} & flags else "read"
    if cmd in SUB:
        reads, read_tier, other = SUB[cmd]
        sub = next((a for a in argv[1:] if not a.startswith("-")), "")
        return (f"{cmd} {sub}".strip(), SUB_TIER.get((cmd, sub)) or (read_tier if sub in reads or not sub else other))
    return cmd, TOOL_TIER.get(cmd, "write")


def check(agent, argv):
    """返回 (工具名, 档, 允许?, 原因)。没有会话类型的不判"""
    tool, tier = tool_of(argv)
    if not agent:
        return tool, tier, True, ""
    allowed = allowed_tiers(agent)
    if tier in allowed:
        return tool, tier, True, ""
    names = {"business": "改业务系统（飞书表、邮件、接入的业务系统）", "send": "对人说话", "confirm": "收不回的操作", "write": "改 Odo 的记录"}
    return tool, tier, False, f"{agent} 会话不能{names.get(tier, tier)}：{tool}"


def _opt_arg(argv, name):
    """命令行里这个参数的值；写了几遍以最后一个为准，跟 argparse 实际执行的一致"""
    got = None
    for i, a in enumerate(argv or []):
        if a == name and i + 1 < len(argv):
            got = argv[i + 1]
        elif a.startswith(name + "="):
            got = a.split("=", 1)[1]
    return got


def _user_arg(argv):
    return _opt_arg(argv, "--user")


PERSON_SCOPED = {"msg-image", "chat-pack"}  # 只读，但按 --user 的权限取数：替谁办就只能用谁。自己加的这类命令登记在这里


def person_check(argv, subject, also=()):
    """返回 (工具名, 档, 允许?, 原因)：改业务系统用的身份是不是这轮在替他办的人。没带 subject（在办、定时、群里）不判"""
    tool, tier = tool_of(argv)
    who = _user_arg(argv)
    if tool in OWN_ONLY:   # 看这件事是谁的，strict_check 已经判过
        return tool, tier, True, ""
    if not subject or (tier != "business" and tool not in PERSON_SCOPED) or not who or who == subject or who in set(also or ()):
        return tool, tier, True, ""
    return tool, tier, False, f"person: {tool} 用了 {who} 的身份，这轮在替 {subject} 办（替谁办用谁的权限）"


# 一律真拦的（不管观察期）：命令 → （私聊、群里、在办和定时）各自拦下时的说法。
# 一个令牌能看到所有人数据的命令（客户、收入这类）登记在这里，例：
#   STRICT = {"crm": ("客户数据只能查他自己名下的", "群里不查客户数据，请他私聊问", "客户数据要用负责人本人的 open_id 查")}
STRICT = {}

# 授权只用在授权人自己的事上的命令：命令 → （哪家的授权，没授权时发哪张卡的命令），例：
#   OWN_ONLY = {"crm call": ("CRM", "crm auth-card")}
OWN_ONLY = {}
# 私聊里只能用对方本人的身份、一律真拦的命令（工具名照 tool_of 的写法，如「crm run」）
# 群里、在办、定时由 larkrun.check_said 核对 --message 是不是本人发的
SELF_ONLY = {"lark read", "lark run"}


def own_check(argv, agent, subject, case):
    """OWN_ONLY 里的授权只用在授权人自己的事上：
    本人来问的用本人的；别人回话、在办、定时里接着办他的事，带 --todo <在办号>，那条得是他的、还没结；群里不查。
    case(编号) 返回 {"open_id", "name", "open"}，没有这条返回 None。返回拦下的原因，空的就是放行"""
    name, card = OWN_ONLY[tool_of(argv)[0]]
    sp = f" {name} " if name.isascii() else name
    who = _user_arg(argv)
    if who and who == subject:
        return ""
    if agent == "reply" and not subject:
        return f"群里不查{sp.rstrip()}，请他私聊问；是在办他自己的事，等那条在办到点再查"
    tid = str(_opt_arg(argv, "--todo") or "").lstrip("#")
    if not tid.isdigit():
        return (f"{name} 的授权只用在授权人自己的事上。正在办他自己的在办，就带上 --todo <编号>；"
                f"别人来问的用别人自己的授权（没有就 {card}）；别人的事要他动手，先在他名下另开一条在办")
    t = case(int(tid)) if case else None
    if not t:
        return f"没有在办 #{tid}"
    if not t["open"]:
        return f"在办 #{tid} 已经结了，不能再凭它用他的{sp}授权"
    if not who or t["open_id"] != who:
        return f"在办 #{tid} 是{t['name'] or '别人'}的事，不能用另一个人的{sp}授权。要授权人动手的，先在他名下另开一条在办"
    return ""


def strict_check(argv, agent, subject, owner="", case=None):
    """STRICT 里的命令一个令牌能看到所有人的数据，不管观察期一律真拦：
    私聊只能查对方本人的，主人的身份（不限范围）也不能借；群里（回复类、不带 subject）不查；在办、定时不能用主人的身份。
    返回 (工具名, 档, 允许?, 原因)"""
    tool, tier = tool_of(argv)
    if tool in OWN_ONLY and not {"-h", "--help"} & set(argv):
        why = own_check(argv, agent, subject, case)
        return tool, tier, not why, f"person: {why}" if why else ""
    if tool in SELF_ONLY and subject and not {"-h", "--help"} & set(argv) and _user_arg(argv) != subject:
        return tool, tier, False, f"person: {tool} 只能用 {subject} 本人的身份（这轮在替他办），不能用别人的"
    if tool not in STRICT or {"-h", "--help"} & set(argv):
        return tool, tier, True, ""
    only, group, own = STRICT[tool]
    who = _user_arg(argv)
    if subject:
        ok, why = who == subject, f"这轮在替 {subject} 办，{only}"
    elif agent == "reply":
        ok, why = False, group
    else:
        ok, why = who != owner, own
    return tool, tier, ok, "" if ok else f"person: {why}"


def person_enforcing():
    return (os.environ.get("ODO_POLICY_PERSON") or "observe").strip() == "enforce"


def dry_ok(argv):
    """试跑（ODO_DRY_RUN）能不能执行这条：只放行只读。试跑标记带不到服务端，只能在本机转发之前拦"""
    if {"-h", "--help"} & set(argv or []):
        return True
    return tool_of(argv)[1] == "read"


NIGHT_OK = {"todo", "ability", "decision"}  # 夜里除了只读，只放行记在办、记能力、记决定


def night_ok(argv):
    """夜里跑的在办（ODO_NIGHT）能不能执行这条：对人说话、表情、卡片、邮件、转交都不行"""
    tool, tier = tool_of(argv)
    return tier == "read" or tool.split(" ")[0] in NIGHT_OK


def enforcing(agent=None):
    """ODO_POLICY=enforce 全拦；ODO_POLICY=enforce:assistant,review,test 仅按会话类型拦截"""
    val = (os.environ.get("ODO_POLICY") or "observe").strip()
    if agent:  # agents/<类型>.md 写了 enforce: true 的（专业 Agent），不管观察期一律真拦
        from . import agents
        if str(agents.setting(agent, "enforce") or "").lower() in ("true", "1", "yes"):
            return True
    if val == "enforce":
        return True
    if val.startswith("enforce:"):
        targets = {x.strip() for x in val.split(":", 1)[1].split(",") if x.strip()}
        return bool(agent and agent in targets)
    return False
