"""安全配置卡片：管理员本人在密码框里填机器人要用的口令，核对能用后加密存。

口令不该贴进聊天里：要谁给口令，就给他本人私发这张卡。

    python3 -m odo secret-card --to ou_xxx --key account --name "官网后台"     # 账号 + 密码两格
    python3 -m odo secret-card --to ou_xxx --key token --name "天气接口"       # 只有一串口令
    python3 -m odo secret-card --status --key account [--name "官网后台"]      # 存没存、谁什么时候存的；不写 --name 列出全部
    python3 -m odo secret-card --copy --key account --name "官网后台"          # 主人在自己电脑上取：密码进剪贴板，不打印

- 卡片只能发给本人私聊（open_id），别人点了不算；口令走卡片表单回调，不进 card_actions、聊天记录和日志。
- 自带两种通用的：account（账号 + 密码）、token（一串口令）。--name 写是哪个账号，一个名字存一份；
  不知道去哪登录，所以只加密存、不核对，卡片和给主人的话里都写明「还没试过能不能用」。
- 自己登记的（见 KINDS 上面的说明）存之前先拿口令真取一次数核对（check），核对不过不存，卡片上说清哪里不对；
  核对过了加密存进 vault，卡片改成「已存好」并列出读到的东西。
- 存好了私聊告诉主人。代码里取用：vault.get("token:天气接口")；账号那种取出来是 {"account": …, "password": …} 的 JSON。
"""
import json
import logging
import os
import shutil
import subprocess
import threading

from . import identity as _identity, store, vault
from .botconfig import NAME, OWNER_NAME

log = logging.getLogger("odo")
FLOW = "odo.secret_card"


def _save_named(kind):
    """通用的两种：加密存下就算完，不核对"""
    def save(form, by):
        name = form["name"]
        value = form["secret"] if kind == "token" else json.dumps(
            {"account": form["account"], "password": form["secret"]}, ensure_ascii=False)
        vault.put(f"{kind}:{name}", value, by=by)
        login = f"登录名：{form['account']}\n" if form.get("account") else ""
        return {"summary": f"{login}加密存着，还没试过能不能用"}
    return save


# 口令清单：自带通用的 account、token。能核对的口令，在这里再登记一条，key 就是 --key 的值、也是 vault 里的名字：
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
#       # "save": lambda form, by: {...},     自己核对、自己存（form 有 account、secret、name），返回 {"summary": …}；有它就不走 check 和 vault.put
#       # "named": True,                      一种卡收好几个账号：发卡要写 --name，存成「key:名字」
#       # "vault": "别的名字",                 secret-card --status 去 vault 里查的名字，不写就是 key
#   }
KINDS = {
    "account": {"title": "把「{name}」的账号交给 " + NAME, "account": "登录名", "placeholder": "密码", "named": True,
                "body": "登录名和密码填在下面，点「保存」。\n加密存，聊天里看不到，由" + OWNER_NAME + "来配置。",
                "waiting": "正在存…", "save": _save_named("account")},
    "token": {"title": "把「{name}」的口令交给 " + NAME, "placeholder": "粘贴口令", "named": True,
              "body": "口令粘贴在下面，点「保存」。\n加密存，聊天里看不到，由" + OWNER_NAME + "来配置。",
              "waiting": "正在存…", "save": _save_named("token")},
}
BUILTIN = ("account", "token")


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


def _title(kind, name=None):
    return KINDS[kind]["title"].replace("{name}", name or "")


def _card(kind, body, identity, form=None, done=None, name=None):
    from .send import build_card
    parts = [body] + ([form] if form else []) + ([done] if done else [])
    return build_card(_title(kind, name), parts, identity, "blue", header=True)


def _check_name(kind, name):
    """收好几个账号的那种要写是哪个；别的种类不看 name"""
    if not KINDS[kind].get("named"):
        return None
    name = " ".join(str(name or "").split())
    if not name:
        raise vault.VaultError(f"--key {kind} 要写 --name：是哪个账号，例如「官网后台」")
    if len(name) > 30:
        raise vault.VaultError("--name 只写是哪个账号，30 个字以内")
    return name


def send_card(open_id, kind, reply_to=None, body=None, identity=None, name=None):
    from .send import first_contact, send_message
    if kind not in KINDS:
        raise vault.VaultError(f"不认识的口令种类 {kind}，能用的：{'、'.join(KINDS) or '还没登记，见 secretcard.KINDS'}")
    if not str(open_id or "").startswith("ou_"):
        raise vault.VaultError("只发给本人私聊：--to 要填 ou_ 开头的 open_id")
    name = _check_name(kind, name)
    identity = identity or _identity.FOOT
    vault._key()  # 服务器没配钥匙就别发，免得他填了存不进去
    body = body or KINDS[kind]["body"]
    shown = identity if first_contact(open_id) else None
    data = send_message(open_id, "interactive", _card(kind, body, shown, _form(kind), name=name), identity=identity, flow=FLOW,
                        to_type="open_id", reply_to=reply_to, asks=True)
    store.set_meta(_ckey(data["message_id"]), {"open_id": open_id, "kind": kind, "status": "open", "body": body, "identity": shown,
                                             **({"name": name} if name else {})})
    return data


def status(kind, name=None):
    k = KINDS.get(kind) or {}
    if k.get("named"):
        if not name:
            return {"key": kind, "saved": [{"name": n, **vault.info(f"{kind}:{n}")} for n in vault.names(f"{kind}:")]}
        name = _check_name(kind, name)
        return {"key": kind, "name": name, **vault.info(f"{kind}:{name}")}
    return {"key": kind, **vault.info(k.get("vault") or kind)}


def copy(kind, name=None):
    """主人在自己电脑上取：密码进剪贴板，只回登录名。代回的会话里不给取，免得口令进了对话记录"""
    if os.environ.get("ODO_AGENT") or os.environ.get("ODO_RUN") or os.environ.get("ODO_OWNER"):
        raise vault.VaultError(f"口令只能由{OWNER_NAME}在自己电脑的终端里取")
    if not shutil.which("pbcopy"):
        raise vault.VaultError("这台机器没有剪贴板可用：在存口令的那台 Mac 上跑，或者在代码里用 vault.get 取")
    if kind not in KINDS:
        raise vault.VaultError(f"不认识的口令种类 {kind}，能用的：{'、'.join(KINDS)}")
    name = _check_name(kind, name)
    value = vault.get(f"{kind}:{name}" if name else KINDS[kind].get("vault") or kind)
    if not value:
        raise vault.VaultError("没存过，或者 ODO_VAULT_KEY 换过、解不开了：重新发一张卡请他再填一次")
    out = {"copied": True}
    if kind == "account":
        rec = json.loads(value)
        value, out["account"] = rec["password"], rec["account"]
    subprocess.run(["pbcopy"], input=value, text=True, check=True, timeout=10)
    return out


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
        name = meta.get("name")
        text = (f"{who} 把「{name}」的{'口令' if meta['kind'] == 'token' else '账号'}填好了\n{checked['summary']}\n"
                f"在自己电脑上取：`python3 -m odo secret-card --copy --key {meta['kind']} --name \"{name}\"`" if name else
                f"{who} 在卡片里存好了{KINDS[meta['kind']]['title'][2:]}，读到：\n{checked['summary']}")
        send_note(owner, text, flow=FLOW, to_type="open_id")
    except Exception:
        log.error("告诉主人口令已存好时出错")


def _finish(message_id, meta, secret, account=None):
    kind, name = meta["kind"], meta.get("name")
    try:
        if KINDS[kind].get("save"):   # 核对和存都由它自己做
            checked = KINDS[kind]["save"]({"account": account, "secret": secret, "name": name}, meta["open_id"])
        else:
            checked = KINDS[kind]["check"](secret)
            vault.put(kind, secret, by=meta["open_id"], extra={"assets": checked["count"]})
        if checked.get("after"):
            checked["after"]()
        store.set_meta(_ckey(message_id), dict(meta, status="saved", at=store.now()))
        _update(message_id, _card(kind, meta["body"], meta.get("identity"),
                                  done={"tag": "markdown", "content": f"**已存好**\n{checked['summary']}"}, name=name))
        if not KINDS[kind].get("personal"):
            _tell_owner(meta, checked)
    except vault.VaultError as e:
        store.set_meta(_ckey(message_id), dict(meta, status="open", last_error=str(e)[:200], at=store.now()))
        _update(message_id, _card(kind, meta["body"], meta.get("identity"), _form(kind, f"没存：{e}"), name=name))
    except Exception as e:
        log.error("保存口令出错 %s %s", message_id, type(e).__name__)  # 不打堆栈：别把口令带进日志
        store.set_meta(_ckey(message_id), dict(meta, status="open", last_error=type(e).__name__, at=store.now()))
        _update(message_id, _card(kind, meta["body"], meta.get("identity"), _form(kind, f"没存，{NAME} 这边出错了，稍后再试一次"), name=name))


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
    return {"toast": {"type": "info", "content": "收到，正在存" if k.get("named") else "收到，正在核对"},
            "card": {"type": "raw", "data": _card(meta["kind"], meta["body"], meta.get("identity"), done=waiting, name=meta.get("name"))}}
