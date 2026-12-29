"""思考卡：回话之前先交四行，交不出来就不发。

光在提示里写「请深入思考」，模型读了照样答所问。把它做成发送前必须过的一道门才管用。

    from think_card import PROMPT, problems, needed
    系统提示里带上 PROMPT；模型先交一张卡（字典），再交正文
    if needed(text) and problems(card): 不发，把 problems 还给模型
"""
FIELDS = {
    "need": "他真正要办成什么",
    "block": "下一步会卡在哪",
    "unasked": "他没问、但有依据该告诉他的（没有就写「无」）",
    "say": "这次只说哪一件，其余排着还是不说",
}
ASKING = ("ask_decision", "ask_info")
CHECKED = "要问对方之前先自己找答案：checked 写查过哪儿、为什么还得问"
SHORT = 40   # 「好～谢啦」这种收尾短句不用写卡

PROMPT = ("回话之前先写一张思考卡，JSON，给自己看，不发出去：\n"
          + "\n".join(f"- {k}：{v}" for k, v in FIELDS.items())
          + "\n- intent：result / progress / chat / decline / ask_decision / ask_info / delegate / blocked / correction / group_action 选一个"
          + f"\n- checked：intent 是 {' 或 '.join(ASKING)} 时必填，查过哪儿、为什么还得问"
          + "\n消息里只写 say 那一件。回的是帮忙那一环的人，block 和 unasked 写「无」，只说他那一步。")


def needed(text):
    return len((text or "").strip()) > SHORT


def problems(card):
    card = card or {}
    out = [f"{k} 没写：{v}" for k, v in FIELDS.items() if not str(card.get(k) or "").strip()]
    if card.get("intent") in ASKING and len(str(card.get("checked") or "").strip()) < 8:
        out.append(CHECKED)
    return out
