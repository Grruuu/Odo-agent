"""Odo 消息语义层（轻量意图标记 + 零误伤硬闸门）。

--intent / --confirmed-by 记在思考卡里，方便复盘和按场景对照语气；
这里只拦真正零误伤的硬边界：
1. 跨系统发错群（目标群在 systems.json 里归属某系统，而 flow 属于另一个系统）；
2. 坏消息 / 卡点（blocked）和认错 / 改口（correction）不带感叹号。

关联追问、替运营找常规对接人、是否带「替某某问」（一周最多两次）等依赖上下文的判断，
留在提示词与人工/双模型复核里处理，不做一刀切硬拦。
"""
import re

from . import style

INTENTS = {
    "result":       "报结果（办完了、查到了、出号了）：结论放首句，可用一个「！」表达轻快",
    "progress":     "报进度（还在等、还没结果）：现在走到哪、Odo 接着盯什么，别停在「还没有」",
    "chat":         "打招呼、问 Odo 是谁、道谢闲聊：一两句，问身份照 identity.INTRO 答完附说明书",
    "decline":      "办不了（没权限、要本人做、还没这个功能）：先说办不了，再说他现在怎么办、Odo 能接哪一段",
    "ask_decision": "请一级用户拍板：给 2–3 个清晰选项（确定选项优先用 send-choice 按钮卡）",
    "ask_info":     "追问信息：同一件事缺的 2–3 个关联信息可以一次问清，别把不相关的几件事混成连环追问",
    "delegate":     "替运营找第三方（物流/PMC/审批/设计等）：她托的事直接去找该管的人，回她一句在找谁；她指定的做法要换、要多花钱才先问她；一周内带「帮 X 问」最多两次",
    "blocked":      "报卡点或出错：稳稳说清原因和接下来谁做什么，不用「！」",
    "correction":   "改口或认错：只说哪里变了、现在怎么处理，不用「！」",
    "group_action": "群内办事：照群里平时说法发，短句不加客套，核对群归属不发错群",
}

_NO_EXCL_INTENTS = {"blocked", "correction"}


def count_questions(text):
    """统计正文里的独立问句数（忽略链接里的 ?，连续问号算 1 个）。"""
    plain = style.qmark(style._plain(text or ""))
    return len(re.findall(r"[?？]+", plain))


def _check_group_system(to, flow):
    """若目标群已在 systems.json 明确归属某系统，而 flow 属于另一系统，拦截防发错群。"""
    if not to or not str(to).startswith("oc_") or not flow:
        return None
    try:
        from . import systems
        group_sys = systems.by_group(to)
        flow_sys = systems.by_flow(flow)
    except Exception:
        return None
    if not group_sys or not flow_sys or group_sys == flow_sys:
        return None
    meta = systems.get(group_sys) or {}
    return f"目标群属于 {meta.get('label', group_sys)} 系统，但 flow 是「{flow}」——先核对有没有发错群"


def validate_send(text, intent=None, flow=None, to=None, think_card=None, footnote=None, confirmed_by=None):
    """按零误伤边界做发前校验，返回问题列表（空列表表示通过）。"""
    del footnote, confirmed_by  # 保留参数签名兼容调用方，不做一刀切硬拦
    problems = []
    plain = style._plain(text or "")

    # 1. 跨系统发错群防线（无论是否传 intent 都查）
    grp_err = _check_group_system(to, flow)
    if grp_err:
        problems.append(grp_err)

    # 未显式传 intent 时，尝试从最近的思考卡继承
    eff_intent = intent or (think_card or {}).get("intent")
    if not eff_intent:
        return problems
    if eff_intent not in INTENTS:
        problems.append(f"未知的 --intent「{eff_intent}」，可选：{' / '.join(INTENTS)}")
        return problems

    # 2. 要问对方之前先自己找过答案（主人 12-02：同事答过的事 Odo 又去问）
    if eff_intent in ("ask_decision", "ask_info") and think_card is not None and not (think_card.get("checked") or "").strip():
        from . import think
        problems.append("思考卡没写 --checked。" + think.CHECKED_HINT)

    # 3. 坏消息 / 认错不带感叹号（与 persona.md / wording.md 一致）
    if eff_intent in _NO_EXCL_INTENTS and re.search(r"[！!]", plain):
        label = {"blocked": "报卡点/出错", "correction": "改口/认错"}[eff_intent]
        problems.append(f"{label}不用感叹号（语气放稳）")

    return problems
