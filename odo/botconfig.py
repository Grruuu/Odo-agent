"""机器人自己的设定：名字、签名、主人、状态尾标。全部来自仓库根目录的 odo.config.json（或环境变量 ODO_CONFIG 指的文件）。

代码里不写死任何一个具体机器人的名字和形象。没有配置文件时用中性的默认值，能跑但没有个性，
`python3 -m odo doctor` 会提示先按 SETUP_FOR_AI.md 配好。
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.environ.get("ODO_CONFIG") or os.path.join(ROOT, "odo.config.json")

DEFAULTS = {
    "bot": {
        "name": "Odo",                 # 对外的名字
        "slug": "odo",                 # 英文小写短名：~/.codex-<slug>、对话名、技能前缀、launchd 标识都用它
        "signature": "",               # 卡片底部灰字，空就用「名字」
        "intro": "",                   # 被问「你是谁」时的第一句，空就用「我是 <名字>」
        "tagline": "查东西、跑流程、盯进度、找人问事，丢给我就行。我是 AI，办事用的是你自己的权限",
        "manual_url": "",              # 个人说明书（飞书文档链接），没有就留空
        "lang_en_intro": "",           # 对说英文的同事的自我介绍，空就用 "I'm <name>"
    },
    "runtime": {
        # Codex 的模型请求走的本机代理（如 OpenCodex 的 "127.0.0.1:10100"，要和 ~/.codex/config.toml 的 openai_base_url 一致）；
        # 空字符串 = 不走代理，直连 Codex 自己的登录。环境变量 ODO_CODEX_PROXY 优先。
        "model_proxy": "",
        # 代回时关掉的 Codex MCP / 插件（名字照 ~/.codex/config.toml 里写的）：用不到的关掉，省上下文
        "disable_mcp": [],
        "disable_plugins": [],
        # 试装时只理这几个人（open_id）：别人发的消息、群里的消息都当没收到，不存、不回、不贴表情。空 = 谁都理
        "only_from": [],
    },
    "privacy": {
        # 只计数、不摘正文的私聊：名字里含这些字，或 chat_id 等于其中一个（带教审计 teach-audit 用）
        "count_only": [],
        # 去哪些目录找「不能发给别人的项目源码」（codeleak.py）；空 = 本仓库的上一级目录。环境变量 ODO_SOURCE_ROOTS 优先
        "source_roots": [],
    },
    # 替某人去找别的同事之前，先经他点头（consent.py）。格式见 consent.py 开头
    "contact_consent": {},
    # 不主动去找的人，改找谁（nocontact.py）。格式见 nocontact.py 开头
    "no_contact": {},
    "owner": {
        "name": "主人",                # 机器人的主人怎么称呼（提示里「交给 XX」）
        "timezone": "",                # 主人不在北京时间的填时区名，如 "America/Los_Angeles"：他说的「明早 9 点」按他那边算。空 = 北京时间
    },
    "style": {
        # 状态尾标：发消息时 --mood <key> 在末尾加一个符号。默认不开（{}）。
        # 例：{"done": ["✅", "办完了"], "waiting": ["⏳", "在等对方"]}
        "moods": {},
        "mood_cooldown_hours": 3,      # 同一个会话这么久里已经带过一次尾标，这次就不带
    },
}


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(base.get(k), dict) and isinstance(v, dict) else v
    return out


def load(path=None):
    path = path or PATH
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = {}
    return _merge(DEFAULTS, {k: v for k, v in raw.items() if not k.startswith("_")})


def exists(path=None):
    return os.path.exists(path or PATH)


CFG = load()
BOT = CFG["bot"]
NAME = BOT["name"] or "Odo"
SLUG = re.sub(r"[^a-z0-9-]", "", (BOT["slug"] or NAME).lower()) or "odo"
OWNER_NAME = CFG["owner"]["name"] or "主人"
OWNER_TZ = str(CFG["owner"].get("timezone") or "").strip()
MOODS = {k: tuple(v) for k, v in (CFG["style"]["moods"] or {}).items()}
PRIVATE_CHATS = tuple(str(x) for x in (CFG["privacy"].get("count_only") or ()))
MOOD_GAP = int(float(CFG["style"].get("mood_cooldown_hours") or 0) * 3600)
ONLY_FROM = tuple(str(x) for x in (CFG["runtime"].get("only_from") or ()))
THREAD_PREFIX = f"{SLUG}--"      # 代回起的 Codex 对话名：<slug>--回复--某人
SKILL_PREFIX = f"{SLUG}-"        # 已收录能力编译成的技能：.agents/skills/<slug>-<能力>/
MODEL_PROXY = (os.environ.get("ODO_CODEX_PROXY") if "ODO_CODEX_PROXY" in os.environ else CFG["runtime"].get("model_proxy")) or ""
DISABLE_MCP = tuple(CFG["runtime"].get("disable_mcp") or ())
DISABLE_PLUGINS = tuple(CFG["runtime"].get("disable_plugins") or ())
