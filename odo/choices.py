"""带按钮的选择卡片。

已经确定的几个选项做成按钮，点一下就选。点击经长连接收到 card.action.trigger，
卡片更新成「已选：…」，结果写进 choice_cards，发起的流程用 get_choice / wait_choice 取，
或者发卡片时给 notify_url，选完会 POST 过去。

    from odo import send_choice_card, wait_choice
    m = send_choice_card("oc_xxx", "确认重发？", "原单在仓库异常……",
                         ["确认重发", "先不重发"], identity="<签名>",
                         flow="crm.sample_resend")
    r = wait_choice(m["message_id"], timeout=3600)   # {"status": "chosen", "label": "确认重发", ...}
"""
import copy
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from . import callname, feishu, store
from .send import build_card, first_contact, send_message

CN = timezone(timedelta(hours=8))
CALLBACK_GAP = float(os.environ.get("ODO_CARD_GAP", "1.5"))   # 点击回调的「已选」卡片飞书稍后才贴上，先等一下再改卡，免得把进度盖掉

CHOSEN_TEMPLATE = "grey"


def _norm_options(options):
    out = []
    for i, o in enumerate(options):
        if isinstance(o, str):
            o = {"label": o}
        label = o["label"]
        d = {"label": label, "value": o.get("value", label), "type": o.get("type")}
        d.update({k: o[k] for k in ("note", "recommended") if o.get(k)})
        out.append(d)
    return out


NOTE_SEP = "::"
ROW_ID = "odo_optrow_"      # 带后果的选项：分界线和一整行都用这个开头，选完一起去掉
PICK = "选这个"


def parse_options(items, recommend=None):
    """命令行的 --option「按钮 :: 选了会怎样」拆开；recommend 是建议第几个（从 1 数），那一行标「建议」"""
    out = []
    for i, s in enumerate(items):
        label, _, note = s.partition(NOTE_SEP)
        o = {"label": label.strip(), "note": note.strip()}
        if recommend == i + 1:
            o["recommended"] = True
        out.append(o)
    if recommend is not None and not 1 <= recommend <= len(out):
        raise ValueError(f"--recommend 从 1 数，这张卡只有 {len(out)} 个选项")
    return out


def _button(o, i, text, kind):
    return {
        "tag": "button",
        "element_id": f"odo_opt_{i}",
        "text": {"tag": "plain_text", "content": text},
        "type": kind,
        "width": "fill",
        "size": "medium",
        "behaviors": [{"type": "callback", "value": {"odo": "choice", "i": i}}],
    }


def _option_rows(options):
    """带后果的选项一行一个：左边「选项 + 选了会怎样」，右边按钮，每个选项上面一条分界线
    （主人 12-22：后果写在按钮下面「感觉奇奇怪怪的」，分不清是哪个按钮的，要分界线）"""
    out = []
    for i, o in enumerate(options):
        tag = " <text_tag color='blue'>建议</text_tag>" if o.get("recommended") else ""
        note = f"\n<font color='grey'>{o['note']}</font>" if o.get("note") else ""
        out.append({"tag": "hr", "element_id": f"{ROW_ID}{i}_l"})
        out.append({"tag": "column_set", "element_id": f"{ROW_ID}{i}", "flex_mode": "none", "horizontal_spacing": "12px", "columns": [
            {"tag": "column", "width": "weighted", "weight": 4, "vertical_align": "center",
             "elements": [{"tag": "markdown", "content": f"**{o['label']}**{tag}{note}"}]},
            {"tag": "column", "width": "weighted", "weight": 1, "vertical_align": "center",
             "elements": [_button(o, i, PICK, "primary_filled" if o.get("recommended") else "default")]}]})
    return out


def _buttons(options):
    if any(o.get("note") or o.get("recommended") for o in options):
        return _option_rows(options)
    short = len(options) <= 3 and all(len(o["label"]) <= 8 for o in options)
    btns = [_button(o, i, o["label"], o.get("type") or "default") for i, o in enumerate(options)]
    if short and len(btns) > 1:
        return [{"tag": "column_set", "horizontal_spacing": "8px", "columns": [
            {"tag": "column", "width": "weighted", "weight": 1, "elements": [b]} for b in btns]}]
    return btns


_LABEL = re.compile(r"^\*\*([^*\n]{1,8})\*\*[:：]\s*(.+)$")
_WHERE = re.compile(r"哪里|^建什么$|^要(做|找|查|看)什么$|^做什么$")


def tidy_lines(text):
    """按钮卡正文照写表确认卡排：
    「**改哪里**：…」这类直接写内容，「**为什么…**：」「**原因**：」写灰字，其余「**会议**：…」写成灰色字段名 + 值"""
    out = []
    for line in text.split("\n"):
        m = _LABEL.match(line.strip())
        if not m:
            out.append(line)
            continue
        label, val = m.group(1), m.group(2).strip()
        if _WHERE.search(label):
            out.append(val)
        elif label.startswith("为什么") or label == "原因":
            out.append(f"<font color='grey'>{val}</font>")
        else:
            out.append(f"<font color='grey'>{label}</font>　{val}")
    return "\n".join(out)


def header_tag(text, color):
    """标题栏右边的小状态标签（待确认 / 办理中 / 已办好，主人 12-07）"""
    return [{"tag": "text_tag", "text": {"tag": "plain_text", "content": text}, "color": color}]


def send_choice_card(to, title, body, options, identity, flow, to_type="chat_id", template="blue",
                     allowed=None, notify_url=None, uuid=None, reply_to=None, tag=None, multi=False, in_thread=False):
    """发一张带选项按钮的卡片。options 是字符串列表，或 {label, value, type, note, recommended} 列表
    （note：选了会怎样，跟选项写在同一行；recommended：标「建议」）。

    allowed：只有这些 open_id 点了才算（群里用）；默认谁点都算。
    multi：多人报名 / 表态卡——群里每人都能各自点击（允许改选），按钮不消失、卡片实时列出各自选择。
    """
    if not identity:
        raise ValueError("卡片必须写明这次 Odo 的身份（identity）")
    opts = _norm_options(options)
    if not opts:
        raise ValueError("至少要有一个选项")
    if multi and len(opts) >= 2 and not any(o.get("type") for o in opts):
        opts[0]["type"] = "primary"
    if multi and tag is None:
        tag = ("报名中", "blue")
    parts = [tidy_lines(p) if isinstance(p, str) else p for p in ([body] if isinstance(body, str) else list(body))]
    card = build_card(title, parts + _buttons(opts), identity if first_contact(to) else None, template)  # 灰字只在第一次找这个人时带
    if tag and card.get("header"):
        card["header"]["text_tag_list"] = header_tag(*tag)
    data = send_message(to, "interactive", card, identity=identity, flow=flow, to_type=to_type, uuid=uuid,
                        reply_to=reply_to, asks=not multi, in_thread=in_thread)
    # 同一个发送 uuid 重试时飞书会返回原 message_id，保留第一次的卡片和点击结果。
    store.db().execute(
        """INSERT INTO choice_cards(message_id, chat_id, flow, question, options, card, allowed,
             notify_url, status, created_at, multi) VALUES(?,?,?,?,?,?,?,?, 'open', ?, ?) ON CONFLICT(message_id) DO NOTHING""",
        (data["message_id"], data.get("chat_id"), flow, title, json.dumps(opts, ensure_ascii=False),
         json.dumps(card, ensure_ascii=False), json.dumps(allowed) if allowed else None, notify_url, store.now(), 1 if multi else 0))
    store.db().commit()
    return data


def move_to_thread(message_id, root):
    """把一张还没点的卡原样挪进 root 那条的话题，返回新卡的 message_id；他已经点过了返回 None，原卡不动。
    先把原卡占住（再点不算），新卡发不出去就放回来。原卡由调用方记好账再撤。"""
    from .send import send_message
    c = store.db()
    row = c.execute("SELECT * FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
    n = c.execute("UPDATE choice_cards SET status='superseded' WHERE message_id=? AND status='open'", (message_id,)).rowcount
    c.commit()
    if not n:
        return None
    try:
        s = c.execute("SELECT receive_id, receive_id_type, identity FROM sends WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1",
                      (message_id,)).fetchone()
        data = send_message(s["receive_id"], "interactive", json.loads(row["card"]), identity=s["identity"], flow=row["flow"],
                            to_type=s["receive_id_type"], reply_to=root, asks=True, in_thread=True)
    except BaseException:
        c.execute("UPDATE choice_cards SET status='open' WHERE message_id=? AND status='superseded'", (message_id,))
        c.commit()
        raise
    c.execute("""INSERT INTO choice_cards(message_id, chat_id, flow, question, options, card, allowed, notify_url, status, created_at, multi)
                 VALUES(?,?,?,?,?,?,?,?, 'open', ?, ?) ON CONFLICT(message_id) DO NOTHING""",
              (data["message_id"], data.get("chat_id"), row["flow"], row["question"], row["options"], row["card"], row["allowed"],
               row["notify_url"], store.now(), row["multi"]))
    c.commit()
    return data["message_id"]


COPY_OF = "card_copy_of:"     # 副本 message_id → 原卡
COPIES = "card_copies:"       # 原卡 message_id → [副本…]


def original(message_id):
    """点的是「再发一遍」的副本就换回原卡，别的原样返回"""
    return store.get_meta(COPY_OF + message_id) or message_id if message_id else message_id


def linked(message_id):
    """跟这张卡显示同一份内容的其他卡（原卡和它的副本），改卡时一起改"""
    orig = original(message_id)
    return [m for m in [orig, *(store.get_meta(COPIES + orig) or [])] if m != message_id]


def _has_buttons(card):
    """卡上有 Odo 的选项按钮，而且每个都还带着回调值。飞书拉回来的消息（同步进 messages.content 的）
    按钮只剩 element_id、没有 behaviors，拿它再发一张，点了回调里 value 是空的、什么也不发生。"""
    found = []

    def walk(x):
        if isinstance(x, dict):
            if x.get("tag") == "button" and str(x.get("element_id", "")).startswith("odo_opt_"):
                found.append(any(isinstance(b, dict) and b.get("type") == "callback" and b.get("value")
                                 for b in x.get("behaviors") or []))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(card)
    return bool(found) and all(found)


class CardAgainError(ValueError):
    pass


NO_AGAIN = ()   # 只认私发的原卡、不能再发副本的确认卡：登记它们的 flow 前缀（删除这类只该本人看到的）。空着就是都能再发


def check_again(message_id, to):
    """card_again 发之前的检查：能再发返回 choice_cards 那一行，不能抛 CardAgainError"""
    from .send import _targets
    mid = original(message_id)
    row = store.db().execute("SELECT * FROM choice_cards WHERE message_id=?", (mid,)).fetchone()
    if not row:
        raise CardAgainError(f"{message_id} 不是 Odo 的确认卡，没法再发一遍")
    if row["status"] != "open":
        raise CardAgainError(f"这张卡已经点过了（{row['chosen_label']}），不用再请他点")
    if (row["flow"] or "").startswith(NO_AGAIN):
        raise CardAgainError("这张确认卡只认私发的原卡，不能再发一遍")
    if row["chat_id"] and row["chat_id"] not in _targets(to):
        raise CardAgainError("原卡不在这个会话里，副本只能发回原卡所在的会话")
    return row


def _just_above(mid, chat_id, gap=1):
    """原卡或它最近一张副本之后，这个会话里只多了不超过 gap 条消息（就是刚发的那句话）"""
    if not chat_id:
        return False
    ids = [mid, *(store.get_meta(COPIES + mid) or [])]
    last = store.db().execute(f"SELECT MAX(rowid) m FROM messages WHERE message_id IN ({','.join('?' * len(ids))})", ids).fetchone()
    if not last or last["m"] is None:
        return False
    n = store.db().execute("SELECT COUNT(*) n FROM messages WHERE chat_id=? AND rowid>?", (chat_id, last["m"])).fetchone()["n"]
    return n <= gap


def card_again(message_id, to, to_type="chat_id", flow=None):
    """把一张还没点的确认卡原样再发一张，跟在「点一下原卡」那句话后面（主人 12-08：
    「点原卡这种情况很多，大概率他们找不到原卡，可以把原卡附着一起发出来」）。
    副本上点等于点原卡：选择、权限、结果都记在原卡上，之后改卡两张一起改（feishu.update_card）。"""
    from .send import _send_message
    row = check_again(message_id, to)
    mid = row["message_id"]
    if _just_above(mid, row["chat_id"]):
        # 原卡（或上一张副本）就在那句话正上方：不再附一张一样的（主人 12-10）
        return {"message_id": None, "skipped": "原卡就在上面"}
    card = json.loads(row["card"])
    cur = store.db().execute("SELECT content FROM messages WHERE message_id=?", (mid,)).fetchone()
    try:   # 原卡还没点、中间改过字的（例如补了一行），照现在的样子发
        now = json.loads(cur["content"]) if cur and cur["content"] else None
    except ValueError:
        now = None
    if isinstance(now, dict) and _has_buttons(now) and not store._card_fallback(cur["content"]):
        card = now
    data = _send_message(to, "interactive", card, flow=f"{flow or row['flow']}.again", to_type=to_type, asks=True)
    copy = data["message_id"]
    store.set_meta(COPY_OF + copy, mid)
    store.set_meta(COPIES + mid, [*(store.get_meta(COPIES + mid) or []), copy])
    return data


def _strip_buttons(elements):
    out = []
    for e in elements:
        if e.get("tag") == "button" and str(e.get("element_id", "")).startswith("odo_opt_"):
            continue
        if str(e.get("element_id", "")).startswith(ROW_ID):
            continue
        if e.get("tag") == "column_set" and all(
                any(str(x.get("element_id", "")).startswith("odo_opt_") for x in c.get("elements", []))
                for c in e.get("columns", [])):
            continue
        out.append(e)
    return out


def chosen_card(card, label, who):
    """把卡片改成已选状态：去掉按钮，在身份灰字前加一行「已选：…」。"""
    card = copy.deepcopy(card)
    els = _strip_buttons(card.get("body", {}).get("elements", []))
    line = {"tag": "markdown", "content": f"**已选：{label}**" + (f"\n<font color='grey'>{who}</font>" if who else "")}
    # 标准卡片最后两个是 hr + 身份灰字
    if len(els) >= 2 and els[-2].get("tag") == "hr":
        els = els[:-2] + [line] + els[-2:]
    else:
        els.append(line)
    card["body"]["elements"] = els
    return card


def multi_card(card, opts, votes):
    """多人报名 / 表态卡：保留按钮不变，在身份灰字前实时列出各选项人数和名单。"""
    card = copy.deepcopy(card)
    els = list(card.get("body", {}).get("elements", []))
    by_idx = {i: [] for i in range(len(opts))}
    for v in votes:
        idx = v["chosen_index"]
        if idx in by_idx:
            by_idx[idx].append(_vote_name(v["operator"]))
    lines = []
    for i, o in enumerate(opts):
        names = by_idx.get(i) or []
        if names:
            lines.append(f"**{o['label']}（{len(names)}）**：{'、'.join(names)}")
    if lines:
        block = [{"tag": "hr"}, {"tag": "markdown", "content": "\n".join(lines)}]
        if (len(els) >= 2 and els[-2].get("tag") == "hr"
                and "<font color='grey'>" in str(els[-1].get("content", ""))):
            els = els[:-2] + block + els[-2:]
        else:
            els += block
    card["body"]["elements"] = els
    return card


def progress_card(message_id, lines, template=None, title=None, hide=(), tag=None):
    """选完之后把办的进度、结果写回这张卡（主人 12-07：卡片能说清的不再另发一条）。
    去掉按钮和 hide 里那几句（「点下面的确认执行才会提交」这种已经过时的提示），在身份灰字前放 lines；
    template / title 给了就换标题栏颜色、标题（办好了绿色、改成「已提交…」）。"""
    row = store.db().execute("SELECT card, operator, chosen_at FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
    if not row:
        return None
    card = copy.deepcopy(json.loads(row["card"]))
    els = [e for e in _strip_buttons(card.get("body", {}).get("elements", []))
           if not any(h in str(e.get("content", "")) for h in hide)]
    # lines：字符串连成一段 markdown；dict（分隔线、分栏）原样放
    block, buf = [], []
    for x in lines:
        if isinstance(x, dict):
            if buf:
                block.append({"tag": "markdown", "content": "\n".join(buf)})
                buf = []
            block.append(x)
        elif x:
            buf.append(x)
    if buf:
        block.append({"tag": "markdown", "content": "\n".join(buf)})
    if len(els) >= 2 and els[-2].get("tag") == "hr" and "<font color='grey'>" in str(els[-1].get("content", "")):
        els = els[:-2] + block + els[-2:]
    else:
        els += block
    card["body"]["elements"] = els
    if card.get("header"):
        if template:
            card["header"]["template"] = template
        if title:
            card["header"]["title"]["content"] = title
        if tag:
            card["header"]["text_tag_list"] = header_tag(*tag)
    return card


def chooser(message_id):
    """「小禾 · 12-07 16:40」：谁点的、什么时候（北京时间）。叫法照 callname，不写全名（主人 12-28）"""
    row = store.db().execute("SELECT operator, chosen_at FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
    if not row or not row["operator"]:
        return ""
    return f"{callname.of(row['operator'])} · {datetime.fromtimestamp(row['chosen_at'], CN).strftime('%m-%d %H:%M')}"


def update_progress(message_id, lines, flow, template=None, title=None, hide=(), tag=None):
    """progress_card 改好的卡片推给飞书（改卡不提醒对方，他正看着这张卡）。改不了不影响办事本身"""
    from .send import edit_card
    card = progress_card(message_id, lines, template, title, hide, tag)
    if not card:
        return False
    try:
        edit_card(message_id, card, flow, clicked=True)
    except Exception:  # noqa: BLE001  edit_card 已把失败记进 sends
        logging.getLogger("odo").exception("改进度卡失败 %s", message_id)
        return False
    return True


WAIT_TAG = ("待确认", "blue")


def label_line(label, value):
    """结果里的一行，和确认卡正文同一个样子：灰色名目 + 内容"""
    return f"<font color='grey'>{label}</font>　{value}"


def result_block(lines, foot=None):
    """办完的结果统一排在原卡正文下面：分隔线 → 结果（一段，名目行和正文同样式）→ 一行灰色小字（谁确认的）"""
    text = "\n".join(x for x in lines if x)
    out = [{"tag": "hr"}]
    if text:
        out.append({"tag": "markdown", "content": text})
    if foot:
        out.append({"tag": "markdown", "content": f"<font color='grey'>{foot}</font>", "text_size": "notation"})
    return out
_TEMPLATE = {"green": "green", "red": "red", "orange": "orange", "grey": "grey"}


def done_title(question):
    """问句标题办完了改成陈述：「给 X 发跟进邮件？」→「给 X 发跟进邮件」，「本周需求，确认一下」→「本周需求」"""
    t = re.sub(r"[？?]\s*$", "", question or "")
    return re.sub(r"[，,]\s*确认一下.*$", "", t).strip()


def card_result(message_id, flow, tag, lines, gap=True, hide=(), title=None):
    """点完卡片后的结果写回这张卡（主人 12-07：卡片能说清的不再另发一条）：标题栏换状态标签、去按钮，正文末尾写结果和谁点的。
    返回改没改成；改不成的由调用方另发一条。gap：等点击回调的「已选」卡片先贴上，免得被它盖掉"""
    if gap:
        time.sleep(CALLBACK_GAP)
    body = result_block(lines, foot=chooser(message_id))
    if title is None:
        row = store.db().execute("SELECT question FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
        title = done_title(row["question"]) if row else None
    return update_progress(message_id, body, flow, template=_TEMPLATE.get(tag[1]), hide=hide, tag=tag, title=title or None)


def _callback_response(card, flow, label, value, who, toast):
    response = {"toast": toast}
    response["card"] = {"type": "raw", "data": chosen_card(card, label, who)}
    return response


def _name(open_id):
    """通讯录里的全名：给业务系统的回执、在办记名用。卡片上给人看的叫法用 callname.of"""
    u = store.user(open_id) if open_id else None
    return (u or {}).get("name") or open_id


def _vote_name(open_id):
    """多人报名卡优先查本地名录，查不到再补查一次飞书通讯录，避免群卡片里露出原始 open_id。"""
    if not open_id:
        return open_id
    u = store.user(open_id)
    if (u or {}).get("name"):
        return u["name"]
    try:
        r = store.db().execute("SELECT name FROM people WHERE open_id=?", (open_id,)).fetchone()
        if r and r["name"]:
            return r["name"]
    except Exception:
        pass
    if str(open_id).startswith("ou_"):
        try:
            info = feishu.client().user(open_id)
            if isinstance(info, dict) and isinstance(info.get("name"), str) and info["name"]:
                avatar = info.get("avatar")
                store.upsert_user(open_id, name=info["name"], en_name=info.get("en_name"),
                                  avatar=avatar.get("avatar_72") if isinstance(avatar, dict) else None,
                                  source="contact")
                return info["name"]
        except Exception:
            pass
    return open_id


def _is_multi(row):
    try:
        return bool(row["multi"])
    except (KeyError, IndexError):
        return False


def _votes(mid):
    return [dict(r) for r in store.db().execute(
        "SELECT operator, chosen_index, chosen_label, chosen_value, chosen_at FROM choice_votes WHERE message_id=? ORDER BY chosen_at ASC, operator ASC",
        (mid,)).fetchall()]


def _handle_multi(db, row, mid, clicked, card, opts, i, opt, operator, log):
    allowed = json.loads(row["allowed"]) if row["allowed"] else None
    if allowed and operator not in allowed:
        log("denied")
        names = "、".join(callname.of(x) for x in allowed)
        return {"toast": {"type": "warning", "content": f"这个选择需要 {names} 来点"}}
    t = store.now()
    existing = db.execute("SELECT chosen_index, chosen_label FROM choice_votes WHERE message_id=? AND operator=?",
                          (mid, operator)).fetchone()
    same = bool(existing and existing["chosen_index"] == i)
    if same:
        log("already")
        toast = {"type": "info", "content": f"你已经选过：{opt['label']}"}
    else:
        with store.tx():
            db.execute("""INSERT INTO choice_votes(message_id, operator, chosen_index, chosen_label, chosen_value, chosen_at)
                          VALUES(?,?,?,?,?,?)
                          ON CONFLICT(message_id, operator) DO UPDATE SET
                            chosen_index=excluded.chosen_index, chosen_label=excluded.chosen_label,
                            chosen_value=excluded.chosen_value, chosen_at=excluded.chosen_at""",
                       (mid, operator, i, opt["label"], json.dumps(opt["value"], ensure_ascii=False), t))
            log("voted")
        toast = {"type": "success", "content": f"已改为：{opt['label']}" if existing else f"已登记：{opt['label']}"}
    updated = multi_card(card, opts, _votes(mid))
    db.execute("UPDATE messages SET content=? WHERE message_id=?", (json.dumps(updated, ensure_ascii=False), mid))
    db.commit()
    if linked(clicked):
        threading.Thread(target=_sync_linked, args=(clicked, updated), daemon=True).start()
    if not same and row["notify_url"]:
        threading.Thread(target=_notify, args=(row["notify_url"], get_choice(mid)), daemon=True).start()
    return {"toast": toast, "card": {"type": "raw", "data": updated}}


def confirm_said(message_id, operator, i, said):
    """他一句话把一批都确认了（confirmall.py）：跟他本人点了这张的第 i 个按钮走同一条路，办完才返回"""
    handle_action({"action": {"value": {"odo": "choice", "i": i, "said": said}}, "operator": {"open_id": operator},
                   "context": {"open_message_id": message_id}}, inline=True)


def handle_action(event, inline=False):
    """处理 card.action.trigger（dict 形式的 event），返回回调响应 dict。必须 3 秒内返回。
    inline：不是点击回调（confirm_said），没有回调响应替它改卡，自己改；后面的事当场办完，不另起线程"""
    action = event.get("action") or {}
    value = action.get("value") or {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {}
    operator = (event.get("operator") or {}).get("open_id")
    context = event.get("context") or {}
    clicked = context.get("open_message_id")
    mid = original(clicked)   # 点的是副本也记在原卡上（card_again）
    db = store.db()

    def log(result):
        db.execute("INSERT INTO card_actions(message_id, operator, value, result, at) VALUES(?,?,?,?,?)",
                   (mid, operator, json.dumps(value, ensure_ascii=False), result, store.now()))

    if value.get("odo") == "secret_card":  # 安全配置卡片（secretcard.py）：口令只交给它，不进 card_actions
        from . import secretcard
        log("secret_card")
        return secretcard.handle_action(event, mid, operator)
    if value.get("odo") == "task_card":  # 任务卡（taskcard.py）：点一步办一步，原卡换成下一步的选项
        from . import taskcard
        log("task_card")
        db.commit()
        return taskcard.handle_action(value, mid, operator)
    # 自己的业务卡不用选择卡那套按钮的（表单、一张卡上逐条点……）：按钮的回调值带 {"odo": "<名字>"}，在这里照上面两个的样子接到自己的模块
    if value.get("odo") != "choice":
        log("unknown")
        return {}
    row = db.execute("SELECT * FROM choice_cards WHERE message_id=?", (mid,)).fetchone()
    if not row:
        log("unknown")
        return {"toast": {"type": "warning", "content": "这张卡片已失效"}}
    opts = json.loads(row["options"])
    card = json.loads(row["card"])
    if _is_multi(row):
        i = value.get("i")
        if not isinstance(i, int) or not 0 <= i < len(opts):
            log("unknown")
            return {"toast": {"type": "error", "content": "选项无效"}}
        return _handle_multi(db, row, mid, clicked, card, opts, i, opts[i], operator, log)
    if row["status"] == "chosen":
        log("already")
        return _callback_response(card, row["flow"], row["chosen_label"], json.loads(row["chosen_value"]),
                                  callname.of(row["operator"]), {"type": "info", "content": f"已经选过：{row['chosen_label']}"})
    allowed = json.loads(row["allowed"]) if row["allowed"] else None
    if allowed and operator not in allowed:
        log("denied")
        names = "、".join(callname.of(x) for x in allowed)
        return {"toast": {"type": "warning", "content": f"这个选择需要 {names} 来点"}}
    i = value.get("i")
    if not isinstance(i, int) or not 0 <= i < len(opts):
        log("unknown")
        return {"toast": {"type": "error", "content": "选项无效"}}
    opt = opts[i]
    t = store.now()
    # 状态和成功回调一起可见，读回执时不会读到只落了一半的结果。
    with store.tx():
        cur = db.execute("""UPDATE choice_cards SET status='chosen', chosen_index=?, chosen_label=?, chosen_value=?,
                              operator=?, chosen_at=? WHERE message_id=? AND status='open'""",
                         (i, opt["label"], json.dumps(opt["value"], ensure_ascii=False), operator, t, mid))
        if cur.rowcount:
            log("chosen")
    if cur.rowcount == 0:  # 并发点击
        return handle_action(event, inline)
    who = f"{callname.of(operator)} · {datetime.fromtimestamp(t, CN).strftime('%m-%d %H:%M')}"  # 对外一律北京时间
    response = _callback_response(card, row["flow"], opt["label"], opt["value"], who,
                                  {"type": "success", "content": f"已选：{opt['label']}"})
    if "card" in response:
        db.execute("UPDATE messages SET content=? WHERE message_id=?",
                   (json.dumps(response["card"]["data"], ensure_ascii=False), mid))
        db.commit()
        if inline:
            try:
                feishu.client().update_card(mid, response["card"]["data"], mirror=False)
            except Exception:   # 卡没改成不耽误办事，办完还会再改一次
                logging.getLogger("odo").exception("整批确认改卡失败 %s", mid)
        if linked(clicked):   # 另一张（原卡或副本）也改成选过的样子；回调响应只改点的那张
            threading.Thread(target=_sync_linked, args=(clicked, response["card"]["data"]), daemon=True).start()
    if row["notify_url"]:
        threading.Thread(target=_notify, args=(row["notify_url"], get_choice(mid)), daemon=True).start()
    if inline:
        _after_chosen(mid)
    else:
        threading.Thread(target=_after_chosen, args=(mid,), daemon=True).start()
    return response


def _sync_linked(clicked, card):
    time.sleep(1)   # 等回调响应先落到点的那张
    for m in linked(clicked):
        try:
            feishu.client().update_card(m, card, mirror=False)
        except Exception:
            logging.getLogger("odo").exception("同步副本卡片失败 %s", m)


def _after_chosen(message_id):
    """选完后交给等着这张卡片的 Odo 内部流程：以用户身份写多维表格的确认卡片、前台卡片。各自按 flow 认领，不是自己的就不动。"""
    from . import drain, frontdesk, larkrun, mailsign, meetings, pending, sheetupdate, silentgroup, userbitable, usermail, userworkflow
    with drain.hold():   # 停机等点了确认正在办的做完：办到一半被发版重启打断，卡片会一直停在「办理中」
        # 自己的业务卡（走选择卡按钮的确认卡）：模块里写 on_choice(message_id)，按 flow 认领，加进这个元组
        _dispatch(message_id, (userbitable.on_choice, larkrun.on_choice, userworkflow.on_choice, frontdesk.on_choice, usermail.on_choice, mailsign.on_choice,
                               meetings.on_choice, sheetupdate.on_choice, pending.on_choice, silentgroup.on_choice))


def _dispatch(message_id, handlers):
    for handler in handlers:
        try:
            handler(message_id)
        except Exception:
            logging.getLogger("odo").exception("处理选择卡片结果失败 %s", message_id)


def _notify(url, payload):
    try:
        requests.post(url, json=payload, timeout=10)
    except Exception:
        pass


class ReceiptError(ValueError):
    """现有记录不足以出具可核验的回执。"""


def _receipt_body(row, opts, allowed):
    card = json.loads(row["card"])  # 发送成功时保存的原卡，messages.content 在点击后会被替换
    sent = store.db().execute(
        """SELECT msg_type, flow, chat_id, receive_id_type, receive_id, content, identity FROM sends
           WHERE message_id=? AND error IS NULL ORDER BY id LIMIT 1""", (row["message_id"],)).fetchone()
    if sent and json.loads(sent["content"]) != card:
        raise ReceiptError("登记的原卡与首次成功发送的内容不符")
    if card.get("header", {}).get("title") != {"tag": "plain_text", "content": row["question"]}:
        raise ReceiptError("发送时的卡片标题与选择记录不符")
    elements = card["body"]["elements"]
    # build_card 仅在选项按钮之后附加 hr + 身份灰字。正文自己的灰字、分隔线不在这里删。
    if (len(elements) >= 2 and elements[-2]["tag"] == "hr" and elements[-1]["tag"] == "markdown"
            and elements[-1]["content"].startswith("<font color='grey'>") and elements[-1]["content"].endswith("</font>")):
        if sent and elements[-1]["content"] != f"<font color='grey'>{sent['identity']}</font>":
            raise ReceiptError("原卡落款与发送身份不符")
        elements = elements[:-2]
    if not all(isinstance(opt["label"], str) for opt in opts):
        raise ReceiptError("选项缺少文字标签")
    buttons = _buttons(opts)
    if not buttons or elements[-len(buttons):] != buttons:
        raise ReceiptError("原卡按钮与登记的选项不符")
    body = elements[:-len(buttons)]
    return "\n".join(e["content"] for e in body if e["tag"] == "markdown")


def _receipt(row):
    opts = json.loads(row["options"])
    allowed = json.loads(row["allowed"]) if row["allowed"] else []
    if not isinstance(allowed, list) or not all(isinstance(x, str) for x in allowed):
        raise ReceiptError("允许点击人的记录格式无效")
    receipt = {
        "allowed": allowed, "body_text": _receipt_body(row, opts, allowed),
        "option_labels": [opt["label"] for opt in opts], "option_values": [opt["value"] for opt in opts],
        "operator_union_id": _receipt_union_id(row, opts, allowed) if row["status"] == "chosen" else None,
    }
    return receipt


def _receipt_union_id(row, opts, allowed):
    i, operator = row["chosen_index"], row["operator"]
    if not operator or (allowed and operator not in allowed):
        raise ReceiptError("选择结果缺少有效点击人")
    if (not isinstance(i, int) or not 0 <= i < len(opts) or opts[i]["label"] != row["chosen_label"]
            or json.dumps(opts[i]["value"], ensure_ascii=False) != row["chosen_value"]):
        raise ReceiptError("选择结果与登记的选项不符")
    action = store.db().execute(
        """SELECT 1 FROM card_actions WHERE message_id=? AND operator=? AND result='chosen' AND at>=?
           AND json_extract(value,'$.odo')='choice' AND json_type(value,'$.i')='integer'
           AND json_extract(value,'$.i')=? LIMIT 1""",
        (row["message_id"], operator, row["chosen_at"], i)).fetchone()
    if not action:
        raise ReceiptError("缺少对应点击人和选项的成功回调")
    try:
        user = feishu.client().user(operator)
    except (RuntimeError, requests.RequestException) as e:
        raise ReceiptError("无法读取点击人的飞书通讯录记录") from e
    union_id = user.get("union_id")
    if user.get("open_id", operator) != operator or not isinstance(union_id, str) or not union_id.strip():
        raise ReceiptError("飞书通讯录未返回对应点击人的 union_id")
    return union_id


def get_choice(message_id, *, receipt=False):
    row = store.db().execute("SELECT * FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
    if not row:
        return None
    out = {"message_id": message_id, "chat_id": row["chat_id"], "flow": row["flow"],
           "question": row["question"], "status": row["status"]}
    if _is_multi(row):
        opts = json.loads(row["options"])
        votes = _votes(message_id)
        counts = {o["label"]: 0 for o in opts}
        by_option = {o["label"]: [] for o in opts}
        items = []
        for v in votes:
            name = _vote_name(v["operator"])
            counts[v["chosen_label"]] = counts.get(v["chosen_label"], 0) + 1
            by_option.setdefault(v["chosen_label"], []).append(name)
            items.append({
                "operator": v["operator"], "operator_name": name,
                "index": v["chosen_index"], "label": v["chosen_label"],
                "value": json.loads(v["chosen_value"]), "chosen_at": v["chosen_at"],
                "at_bj": datetime.fromtimestamp(v["chosen_at"], CN).strftime("%m-%d %H:%M"),
            })
        out.update(multi=True, total=len(items), counts=counts, by_option=by_option, votes=items)
        return out
    if receipt:
        out.update(_receipt(row))
    if row["status"] == "chosen":
        out.update(index=row["chosen_index"], label=row["chosen_label"], value=json.loads(row["chosen_value"]),
                   operator=row["operator"], operator_name=_name(row["operator"]), chosen_at=row["chosen_at"])
    return out


SEEN = "choice_seen:"


def mark_seen(choice):
    """代回的 Codex 用 odo choice 读到了点击结果，就记下来：这张卡不用再靠在办叫醒它（todos._wake_clicked）。
    开发会话来查不算——它查了，Codex 并不知道"""
    from . import owner
    if choice and choice["status"] == "chosen" and owner.current() == "codex" and not seen(choice["message_id"]):
        store.set_meta(SEEN + choice["message_id"], store.now())


def seen(message_id):
    return bool(store.get_meta(SEEN + message_id))


CODEX_CARD = "choice_codex:"


def mark_codex(sent):
    """代回的 Codex 用 odo send-choice 发的卡记一笔：点了却没记进在办、当轮也没读到的，靠它认出来补建在办（todos._adopt_clicked）。
    Odo 内部流程发的确认卡（改表、发邮件、业务写操作……）有自己的 on_choice，不记；开发会话发的也不记"""
    from . import owner
    mid = (sent or {}).get("message_id")
    if mid and owner.current() == "codex":
        store.set_meta(CODEX_CARD + mid, store.now())


def from_codex(message_id):
    return bool(store.get_meta(CODEX_CARD + message_id))


def wait_choice(message_id, timeout=3600, interval=2, *, receipt=False):
    """等到有人点了按钮（或超时），返回 get_choice 的结果。"""
    end = time.time() + timeout
    while True:
        r = get_choice(message_id, receipt=receipt)
        if r is None or r["status"] == "chosen" or time.time() >= end:
            return r
        time.sleep(interval)
