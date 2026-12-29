"""安全配置卡片：管理员本人在密码框里填机器人要用的口令，核对能用后加密存。

口令不该贴进聊天里：要谁给口令，就给他本人私发这张卡。

    python3 -m odo secret-card --to ou_xxx --key my_token [--reply-to om_xxx] [--body …]
    python3 -m odo secret-card --status --key my_token        # 只看存没存、谁什么时候存的

- 卡片只能发给本人私聊（open_id），别人点了不算；口令走卡片表单回调，不进 card_actions、聊天记录和日志。
- 存之前先拿口令真取一次数核对（check），核对不过不存，卡片上说清哪里不对。
- 核对过了加密存进 vault，卡片改成「已存好」并列出读到的东西，再私聊告诉主人。
- 要账号、密码两格的（account），核对和存都交给自己的 save。

底座不带任何一种口令：KINDS 是空的，自己的在下面登记。
"""
import json
import logging
import threading

from . import identity as _identity, store, vault
from .botconfig import NAME

log = logging.getLogger("odo")
FLOW = "odo.secret_card"


# 口令清单：底座是空的。要收哪种口令，在这里登记一条，key 就是 --key 的值、也是 vault 里的名字：
#
#   def _my_check(token):
#       """拿口令真取一次数。不对就 raise vault.VaultError("哪里不对")；
#       对了返回 {"summary": "卡片上「已存好」下面那几行", "count": 读到几样, "after": 可选，存好后再跑的函数}"""
#
#   KINDS["my_token"] = {
#       "title": "录入 XX 只读口令",            # 卡片标题；告诉主人时取第三个字起（「存好了 XX 只读口令」）
#       "placeholder": "粘贴生成的口令",        # 密码框里的灰字
#       "body": "去哪里生成、存好后拿它做什么",   # 卡片正文，--body 可以换
#       "check": _my_check,
#       # 可选：
#       # "prefix": "sk-",                    口令该以什么开头，不对当场提示，不去核对
#       # "waiting": "正在核对…",              点保存后卡片上的灰字
#       # "personal": True,                   各人存各人的，不是机器人公用的口令：存好了不告诉主人
#       # "account": "账号",                   多一格账号（明文）；要配 "save"
#       # "save": lambda form, by: {...},     自己核对、自己存（form 有 account、secret），返回 {"summary": …}；有它就不走 check 和 vault.put
#       # "vault": "别的名字",                 secret-card --status 去 vault 里查的名字，不写就是 key
#   }
KINDS = {}


def _ckey(mid):
    return f"secret_card:{mid}"


def _form(kind, error=None):
    k = KINDS[kind]
    els = [{"tag": "markdown", "content": f"<font color='red'>{error}</font>"}] if error else []
    if k.get("account"):
        els.append({"tag": "input", "name": "account", "required": True, "max_length": 100, "width": "fill",
                    "placeholder": {"tag": "plain_text", "content": k["account"]}})
    els += [
        {"tag": "input", "name": "secret", "input_type": "password", "required": True, "max_length": 1000, "width": "fill",
         "placeholder": {"tag": "plain_text", "content": k["placeholder"]}},
        {"tag": "button", "name": "odo_secret_submit", "form_action_type": "submit", "type": "primary", "width": "fill",
         "text": {"tag": "plain_text", "content": "保存"},
         "behaviors": [{"type": "callback", "value": {"odo": "secret_card"}}]},
    ]
    return {"tag": "form", "name": "odo_secret", "elements": els}


def _card(kind, body, identity, form=None, done=None):
    from .send import build_card
    parts = [body] + ([form] if form else []) + ([done] if done else [])
    return build_card(KINDS[kind]["title"], parts, identity, "blue", header=True)


def send_card(open_id, kind, reply_to=None, body=None, identity=None):
    from .send import first_contact, send_message
    if kind not in KINDS:
        raise vault.VaultError(f"不认识的口令种类 {kind}，能用的：{'、'.join(KINDS) or '还没登记，见 secretcard.KINDS'}")
    if not str(open_id or "").startswith("ou_"):
        raise vault.VaultError("只发给本人私聊：--to 要填 ou_ 开头的 open_id")
    identity = identity or _identity.FOOT
    vault._key()  # 服务器没配钥匙就别发，免得他填了存不进去
    body = body or KINDS[kind]["body"]
    shown = identity if first_contact(open_id) else None
    data = send_message(open_id, "interactive", _card(kind, body, shown, _form(kind)), identity=identity, flow=FLOW,
                        to_type="open_id", reply_to=reply_to, asks=True)
    store.set_meta(_ckey(data["message_id"]), {"open_id": open_id, "kind": kind, "status": "open", "body": body, "identity": shown})
    return data


def status(kind):
    return {"key": kind, **vault.info((KINDS.get(kind) or {}).get("vault") or kind)}


def _update(message_id, card):
    from .feishu import client
    try:
        client().update_card(message_id, card)
        store.db().execute("UPDATE messages SET content=? WHERE message_id=?", (json.dumps(card, ensure_ascii=False), message_id))
        store.db().commit()
    except Exception:
        log.error("更新安全配置卡片失败 %s", message_id)


def _tell_owner(meta, checked):
    from . import people
    from .send import send_note
    owner = people.owner_open_id()
    if not owner or owner == meta["open_id"]:   # 他自己填的，卡片上已经写了
        return
    who = (store.user(meta["open_id"]) or {}).get("name") or meta["open_id"]
    try:
        send_note(owner, f"{who} 在卡片里存好了{KINDS[meta['kind']]['title'][2:]}，读到：\n{checked['summary']}",
                  flow=FLOW, to_type="open_id")
    except Exception:
        log.error("告诉主人口令已存好时出错")


def _finish(message_id, meta, secret, account=None):
    kind = meta["kind"]
    try:
        if KINDS[kind].get("save"):   # 核对和存都由它自己做
            checked = KINDS[kind]["save"]({"account": account, "secret": secret}, meta["open_id"])
        else:
            checked = KINDS[kind]["check"](secret)
            vault.put(kind, secret, by=meta["open_id"], extra={"assets": checked["count"]})
        if checked.get("after"):
            checked["after"]()
        store.set_meta(_ckey(message_id), dict(meta, status="saved", at=store.now()))
        _update(message_id, _card(kind, meta["body"], meta.get("identity"),
                                  done={"tag": "markdown", "content": f"**已存好**\n{checked['summary']}"}))
        if not KINDS[kind].get("personal"):
            _tell_owner(meta, checked)
    except vault.VaultError as e:
        store.set_meta(_ckey(message_id), dict(meta, status="open", last_error=str(e)[:200], at=store.now()))
        _update(message_id, _card(kind, meta["body"], meta.get("identity"), _form(kind, f"没存：{e}")))
    except Exception as e:
        log.error("保存口令出错 %s %s", message_id, type(e).__name__)  # 不打堆栈：别把口令带进日志
        store.set_meta(_ckey(message_id), dict(meta, status="open", last_error=type(e).__name__, at=store.now()))
        _update(message_id, _card(kind, meta["body"], meta.get("identity"), _form(kind, f"没存，{NAME} 这边出错了，稍后再试一次")))


def handle_action(event, message_id, operator, run_async=True):
    """choices.handle_action 转过来的。3 秒内要回：先回「正在核对」，后台核对、加密存，完了再改卡片"""
    meta = store.get_meta(_ckey(message_id))
    if not meta:
        return {"toast": {"type": "warning", "content": "这张卡片已失效"}}
    if operator != meta["open_id"]:
        return {"toast": {"type": "warning", "content": "这张卡片只能本人填"}}
    if meta.get("status") == "checking":
        return {"toast": {"type": "info", "content": "正在核对，稍等"}}
    form = (event.get("action") or {}).get("form_value") or {}
    k = KINDS[meta["kind"]]
    account = str(form.get("account") or "").strip()
    raw = str(form.get("secret") or "")
    secret = raw if k.get("account") else "".join(raw.split())   # 密码里可能真有空格，原样用
    if k.get("account") and not (account and secret):
        return {"toast": {"type": "warning", "content": "账号和密码都要填"}}
    if not secret:
        return {"toast": {"type": "warning", "content": "先把口令粘贴进框里"}}
    prefix = k.get("prefix")
    if prefix and not secret.startswith(prefix):
        return {"toast": {"type": "warning", "content": f"这不像要的口令，应该是 {prefix} 开头的"}}
    store.set_meta(_ckey(message_id), dict(meta, status="checking", at=store.now()))
    if run_async:
        threading.Thread(target=_finish, args=(message_id, meta, secret, account), daemon=True).start()
    else:
        _finish(message_id, meta, secret, account)
    waiting = {"tag": "markdown", "content": f"<font color='grey'>{k.get('waiting') or '正在核对这个口令能看到哪些账号…'}</font>"}
    return {"toast": {"type": "info", "content": "收到，正在核对"},
            "card": {"type": "raw", "data": _card(meta["kind"], meta["body"], meta.get("identity"), done=waiting)}}
