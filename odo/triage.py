"""统一事类定性与动作权限矩阵。

复盘运行记录和考题表明，真正造成外部打扰或系统误判的问题，
本质上都是「事件性质（事类）」与「高副作用动作权限」脱节：
  - 入口默认把所有消息当工作任务，闲聊打听一路穿透到建在办、找第三人、标急件、应用内加急；
  - 自动判急没有事类字段，只能靠标题关键词猜，导致通知配置、历史对账、周备货反复误标急件；
  - 发送前补丁不区分「索取/派活」与「认错/撤消/致谢/转达赞赏」，容易误伤正常礼貌收尾。

设计铁律（防止冷漠和误伤）：
  1. 只锁 4 个高副作用杠杆（建在办、向第三人索取/派活、标急件、应用内加急），绝不锁对本人的元气回复；
  2. 给主人发消息（含夸奖转达、反馈、报喜）天然豁免；
  3. 复合消息（如「夸机器人 + 查单/转达」）按最高有效业务类定性，不因带夸奖被降级；
  4. 一次定性（think --kind / --work）在当前轮自动向下游共享，减少重复传参和碰壁重试。
"""
import os
import re

from . import botconfig, store

KINDS = {
    "non_work": f"非工作（闲聊、私人打听、纯夸奖情绪）：照常元气回本人、转赞赏给{botconfig.OWNER_NAME}放行；不建在办、不向第三人索取/派活、不标急件、不加急",
    "ack":      "回执与收尾（二级答复、纠错补充、道谢确认）：推进原在办或短句/表情收尾；不新标急件、不无事由问第三人",
    "query":    "只读查数与分析（库存/价格/对账/复查/筛选/文档检索）：不触发发货时限或 1 天未问人自动判急",
    "ship":     "实物寄送与发货（寄送、补寄、换新、退货入库、物流履约）：适用发货时限与自动盯单",
    "exec":     "其他业务事务（改表回填、退款登记、客户邮件、审批、权限开通、规则配置）",
    "coord":    "跨人协同与追办（调货、问物流渠道、催审批、借货、要原图/原表、分工确认）",
    "dev":      f"能力缺口与系统变更（登记开发需求、验收转交、报{botconfig.OWNER_NAME}拍板）",
}

EVENT_TYPE = "triage.note"
_META_PREFIX = "triage_run:"

# 非工作 / 八卦闲聊词：带否定前缀（「非闲聊」「不是打听」）不算命中，避免说明文字被反杀
CHATTER_RX = re.compile(
    r"(?<!非)(?<!不是)(?<!并非)(?<!不算)(?:闲聊|好奇|八卦|随便问|随口|打听|开玩笑|玩笑|纯聊|私事|与工作无关|和工作无关|跟工作无关)"
)

# 认错、撤消打扰、致谢、单向赞赏转达（不向对方索取信息、不要求干活）
_COURTESY_RX = re.compile(
    r"不用找|不用问|不用再|不用麻烦|搞错|发错|找错|打扰了|打扰啦|不好意思|抱歉|谢谢|谢啦|谢了|感谢|多谢|辛苦啦|辛苦了|"
    r"(?:夸|表扬|赞赏)[^\n]{0,24}(?:好用|给力|太棒|真棒|贴心|细心|靠谱|厉害|专业|超赞|帮大忙|效率高|做得好)"
)
_ASK_DEMAND_RX = re.compile(
    r"[?？]|(?:不|了没)[～~]|麻烦|请(?:你|您|帮忙|看|核|审|发|查|给|转|改|补|拉|开|加|删|确认)|帮(?:我|忙)|能否|能不能|可否|可以[吗嘛]|"
    r"看下|看一下|查下|查一下|核下|核一下|确认下|确认一下|核对|回我|回一句|告诉我|发我|几个|多少|有没有|找过|审批|审一下|建档|接上"
)
# 不带问号、不写「麻烦」的问话和派活（「谢谢啦，那你们各自开发了哪些智能体呀」「打扰啦，老周今天是不是找你聊过」
# 「抱歉打扰，这周五之前把主图给到我哈」都被当成道谢放行过）
_ASK_SOFT_RX = re.compile(
    r"哪|什么|啥|谁|怎么|怎样|如何|是不是|是否|会不会|要不要|对不对|行不行|好不好|多久|多大|几(?:位|点|款|次|号|时|家|件|张|天)|[吗嘛]|"
    r"(?<![那这什多要])么(?=$|[\s，。,.~～！!])|想(?:问|知道|了解|请教|打听)|问(?:下|一下|问|个)|好奇|"
    r"记得|尽快|抓紧|给(?:到)?我(?!的)|补上(?![了啦])|(?<!我)(?<!已经)把[^，。,\n]{1,14}?(?:给|发|补|传|交)(?:给)?(?!给|了|过了|好了|啦|你|您|他|她)"
)
# 看着像问话其实不是的说法，先去掉再认
_NOT_ASK_RX = re.compile(r"没(?:有)?(?:什么|啥)|什么都(?:不|没)|(?:不管|无论)(?:怎么|怎样|如何|谁|什么|哪)|怎么(?:说|样)?都|不知道(?:怎么|该怎么|如何)(?:谢|感谢)|多么")


def is_chatter(text):
    return bool(CHATTER_RX.search(re.sub(r"\s+", "", text or "")))


def asks(text):
    """这条话里有没有在问对方、要对方给东西或干活"""
    t = _NOT_ASK_RX.sub("", text or "")
    return bool(_ASK_DEMAND_RX.search(t) or _ASK_SOFT_RX.search(t))


def is_courtesy_or_closure(text, intent=None):
    """这条给第三人的消息是不是认错、撤消、致谢或纯单向赞赏（无任何提问/派活/索取）"""
    if intent in ("correction", "decline"):
        return True
    t = (text or "").strip()
    if not t:
        return False
    return bool(_COURTESY_RX.search(t)) and not asks(t)


def validate_kind(kind):
    if kind is None or kind == "":
        return None
    k = str(kind).strip()
    if k not in KINDS:
        raise ValueError("事类 --kind 只能是：" + " / ".join(KINDS))
    return k


def record_run(run_id, kind=None, work=None, intent=None, chat=None):
    """把本轮定性（kind / work / intent）记下来，供同一轮后续的 send / todo / urgent 共享"""
    if not run_id:
        return
    prev = store.get_meta(_META_PREFIX + run_id) or {}
    data = dict(prev)
    if kind:
        data["kind"] = kind
        if kind == "non_work" and not (work or "").strip():
            data.pop("work", None)
    if (work or "").strip():
        data["work"] = work.strip()[:300]
    if intent:
        data["intent"] = intent
    if chat:
        data["chat"] = chat
    data["at"] = store.now()
    store.set_meta(_META_PREFIX + run_id, data)
    try:
        from . import runs
        detail = " | ".join(x for x in (f"kind={data.get('kind')}" if data.get("kind") else "",
                                        f"work={data.get('work')}" if data.get("work") else "") if x)
        if detail:
            runs.event(run_id, EVENT_TYPE, data.get("kind") or "triage", detail=detail)
    except Exception:
        pass


def current(run_id=None):
    rid = run_id if run_id is not None else (store.current_run() or os.environ.get("ODO_RUN") or "")
    if not rid:
        return {}
    return store.get_meta(_META_PREFIX + rid) or {}


def resolve_todo_kind(kind=None, run_id=None, title=None, goal=None):
    """建在办时的有效事类：显式 --kind > 本轮思考卡定性；Codex 定性为 non_work 时拒绝建在办。

    思考卡定的是这一轮（发货要找人调货，多半写 coord），不一定是这件在办：看着是发货、又没在这件上写 --kind 的，
    沿用来的别的事类不算，留空照标题判，不然到了发货时限不会自动判急。"""
    from . import owner, rush
    k = validate_kind(kind)
    if not k:
        k = current(run_id).get("kind")
    if owner.current() == "codex" and k == "non_work":
        raise ValueError(
            "这件事已定性为非工作（non_work：闲聊 / 夸奖 / 私人打听），不建在办；"
            f"直接元气回对方一句收尾就好（夸开发的可以私聊转告{botconfig.OWNER_NAME}）。"
            "真有明确业务事由，请传具体的 --kind（ship / exec / coord / query / dev）。"
        )
    if not kind and k and k != "ship" and rush.looks_ship(title, goal):
        return None
    return k


def check_urgent_allowed(todo_kind=None, run_id=None):
    """标急件前校验：non_work 禁止标急件"""
    from . import owner
    if owner.current() != "codex":
        return
    k = todo_kind or current(run_id).get("kind")
    if k == "non_work":
        raise ValueError("这件事已定性为非工作（non_work），不标急件，也不应用内加急别人。")


def check_app_urgent(reason, run_id=None):
    """odo urgent 应用内加急前校验：non_work 轮次或纯闲聊理由禁止加急同事"""
    from . import owner
    if owner.current() != "codex":
        return
    if current(run_id).get("kind") == "non_work":
        raise ValueError("本轮已定性为非工作（non_work），不能对同事发起应用内加急。")
    if is_chatter(reason):
        raise ValueError(f"加急理由「{(reason or '').strip()[:40]}」像闲聊/打听，不能对同事发起应用内加急。")
