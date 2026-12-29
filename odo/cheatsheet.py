"""常用命令用法速查：新开对话时放进开场，省得每次先 --help。

不附的话 Codex 每轮都要先跑一遍 `--help`，一大半是下面这二十来条。用法直接从命令行定义（__main__.build_parser）生成，
命令改了参数，这里跟着变，不用另外维护。
"""
import re

# 每条新对话都附的；下面 SCENES 是这次说到了才附的（翻得最多的 --help 大半不在原来那份里）
CORE = ("digest", "send-note", "send-choice", "think", "ack", "edit-note", "msg-info", "later", "who",
        "todo show", "todo list", "todo note", "todo add", "todo done", "todo drop", "todo reopen",
        "decision list", "decision add", "dev list", "dev show", "dev add", "dev plus",
        "bitable-read", "web-read")
# （场景名, 消息里说到什么算, 附哪几条命令）。接了自己的业务系统，把它的常用命令照这个格式加一行
SCENES = (
    ("改表、填表", r"表格|多维表|协作表|登记|回填|填(?:到|进|上|表)|导出|(?i:excel)|/base/|/sheets/|tbl\w{8}",
     ("bitable-update", "bitable-write", "query", "sheet-update", "doc-export")),
    ("邮件", r"邮件|邮箱|回信|(?i:mail)", ("usermail list",)),
    ("资料、图片、文件", r"文档|资料|知识库|素材|原图|图片|海报|文件|附件|云盘|(?i:pdf|brief)|/wiki/|/docx/|/file/",
     ("knowledge", "knowledge-read", "doc-media", "drive-file", "send-file", "send-image")),
    ("翻聊天记录", r"聊天记录|群里说|私聊(?:里|说)|之前(?:说|聊|发)过|翻(?:一?下|记录)", ("user-search", "user-scan")),
    ("急件", r"加急|很急|紧急|急件|催一?下", ("urgent",)),
)
COMMANDS = CORE + tuple(c for _, _, cs in SCENES for c in cs)
# 光看参数名猜不出怎么写的，补一句
NOTES = {
    "todo note": "--next 写北京时间「12-29 10:00」或 +3h、+2d；--urgent-ask 是急件去问别人的那条 om_…；--watch 等谁在哪个群说话「oc_群|ou_人」，等某个系统的单子变「系统|单号」",
    "decision list": "--who 名字、open_id、群 chat_id 空格分开",
    "bitable-update": "--file 是 JSON [{\"record_id\": \"rec…\", \"fields\": {\"字段\": 值}}]，- 表示标准输入",
    "send-choice": "--option 写「按钮 :: 选了会怎样」",
}
# 参数只在少数场合用、占地方的不列；要用时再 --help
SKIP = {"--uuid", "--style-ok", "--settle", "--notice", "--pipeline", "--pipeline-ctx", "--offer-autofill", "--table-name",
        "--urgent-ask",
        "--in-thread", "--drive-token", "--drive-size", "--drive-type", "--drive-count", "--template", "--notify-url", "--user-name"}   # --in-thread 只在群里要回话题时用，写在群聊手册；流水线工具自己带的、卡上显示的表名，Codex 用不到；--urgent-ask 只在急件提示里用，那里写了完整用法
# 按命令跳过（避免误伤同名参数：todo list 仍保留 --all / --logs，todo show 超长时会在返回里提示 --all；think 的 --kind/--work 已写在 THINK_NUDGE 里，todo add/note 默认继承）
SKIP_CMD = {"send-note": {"--separate", "--dropped"},   # 被拦时提示里写了怎么用（onemessage.py）
            "todo show": {"--all", "--logs"}, "todo add": {"--kind"}, "todo note": {"--kind"}, "think": {"--kind", "--work", "--must-self", "--past"},
            "todo drop": {"--close-children"}, "web-read": {"--stop", "--screenshot"},
            "dev plus": {"--same", "--more", "--title"}}   # 只有待验收的才用，没带时返回里写了怎么选
MAX_CHOICES = 110  # 意图 10 种要列全，写错会被退回
ONCE = {"--mood", "--intent", "--to-type"}   # 几条发送命令都有的，取值只在 send-note 那行列一次
_cache = {}


def _sub(parser):
    import argparse
    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


def _arg(a, short=False):
    flag = a.option_strings[-1] if a.option_strings else ""
    if a.nargs == 0:
        val = ""
    elif a.choices and not (short and flag in ONCE):
        val = "|".join(str(c) for c in a.choices)
        val = val if len(val) <= MAX_CHOICES else "…"
    else:
        val = "…" if flag else f"<{a.metavar or a.dest}>"
    s = f"{flag} {val}".strip()
    multi = type(a).__name__ == "_AppendAction"
    if multi:
        s += "(可重复)"
    return s if (a.required or (not flag and a.nargs not in ("?", "*"))) else f"[{s}]"


def usage(name, parser):
    for part in name.split():
        parser = _sub(parser).get(part)
        if parser is None:
            return None
    skip = SKIP | SKIP_CMD.get(name, set())
    acts = [a for a in parser._actions if a.dest != "help" and not (set(a.option_strings) & skip)]
    acts.sort(key=lambda a: (bool(a.option_strings), not a.required))
    return re.sub(r"\s+", " ", f"{name} " + " ".join(_arg(a, name != "send-note") for a in acts)).strip()


def scenes(about):
    """这次说到了哪几样：[(名字, 命令)]"""
    return [(name, cmds) for name, pat, cmds in SCENES if re.search(pat, about or "")]


def _rows(names):
    if "parser" not in _cache:
        from .__main__ import build_parser
        _cache["parser"] = build_parser()
    out = []
    for n in names:
        u = _cache.setdefault(n, usage(n, _cache["parser"]))
        if u:
            out.append(f"- {u}" + (f"　{NOTES[n]}" if n in NOTES else ""))
    return out


def lines(about=None):
    """about：这次的消息、在办。说到改表、邮件、找资料这些才附那几条；不给就全附"""
    out = ["常用命令用法（前面都是 python3 -m odo，[ ] 里可不写；照这个写就行，不用先 --help，这里没列的命令和参数再看 --help）：",
           "几件一起看就一次写全，别一件跑一次：todo show 12 15 18、digest --person A --person B、knowledge --query A --query B。"]
    out += _rows(CORE)
    for name, cmds in [(n, cs) for n, _, cs in SCENES] if about is None else scenes(about):
        out += [f"{name}："] + _rows(cmds)
    return out
