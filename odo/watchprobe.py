"""在办盯单用的只读探针：本人飞书邮箱里一段往来有没有新来信、多维表某一行的几格变没变。

给本机代回进程的 syswatch 用（`--watch "mail|…"`、`--watch "sheet|…"`），在服务端跑。只回「变没变」要用的那一点：
邮件只看最新一封来信的编号、时间、发件人，不读正文；表格只读指定那一行的指定几格。

**这里绝不发东西**：没授权、令牌失效、读不到，都只回 ok=false 和原因，不发授权卡、不发消息、不重试。
盯单是后台每十几分钟跑一次的事，为它去打扰人不值（bitable-read 那条路读不了会发授权卡，所以不走它）。

    python3 -m odo watch-probe mail <thread_id> --user ou_本人 [--seen 上次的来信编号]
    python3 -m odo watch-probe sheet --user ou_本人 --app bascn… --table tbl… --record rec… --fields 运单号,发货状态

审计：邮箱第一次盯上、每次发现新来信各记一笔（usermail 的审计表，action=watch），
中间没变化的那些次不记，不然一段往来一天几十条，真要查谁看过他邮箱时反而看不清。
"""
import json
import sys

WATCH_REASON = "在办盯回信：只看有没有新来信，不读正文"


def _no(why):
    return {"ok": False, "why": why}


def _token(open_id):
    from . import userauth
    return userauth.local_token(open_id) or (userauth.relay_token(open_id) if userauth.relay_enabled(open_id) else None)


def mail_state(thread_id, open_id=None, seen=None):
    """本人飞书邮箱里这段往来最新一封来信；用他已经给的授权读，没授权只回原因"""
    from . import userauth, usermail
    if not (open_id or "").startswith("ou_"):
        return _no("--user 要传本人的 open_id")
    try:
        tok = usermail._token(open_id)
        tok = tok if tok and userauth.scopes_ok(open_id, usermail.MAIL_SCOPES) else None
    except Exception as e:
        return _no(f"取不到他的授权：{str(e)[:120]}")
    if not tok:
        return _no("他还没授权读邮箱或授权过期了（盯单不发授权卡）")
    try:
        ms = usermail.thread_messages(tok, thread_id)
    except Exception as e:   # 没权限、往来不在了、飞书报错：都算这次没查成
        return _no(f"读不了这段往来：{str(e)[:160]}")
    if not ms:
        return _no("没找到这段往来（填 usermail search 给的 thread_id）")
    incoming = [m for m in ms if m.get("message_state") == 1]
    last = incoming[-1] if incoming else None
    last_id = (last or {}).get("message_id") or 0
    out = {"ok": True, "thread_id": thread_id, "subject": (last or ms[-1]).get("subject") or "",
           "last_in_id": last_id, "last_in_at": usermail._when(last.get("internal_date")) if last else None,
           "last_in_from": usermail._addr(last.get("head_from")) if last else None}
    if str(seen if seen is not None else "") != str(last_id):
        usermail._audit(open_id, "watch", f"{thread_id} {'开始盯' if seen is None else '有新来信'}（来信编号 {last_id}）", WATCH_REASON)
    return out


def shortcut_hint(tok, app, table, fields):
    """要盯的列里有字段捷径带出来的（接口永远读不到，盯了也不会变）：返回该改盯哪列；没有就 None"""
    from . import userbitable
    allf = userbitable.list_fields(tok, app, table)
    ext = userbitable.shortcut_fields(allf)[0]
    out = []
    for f in allf:
        name = f["field_name"]
        if name not in fields or name not in ext:
            continue
        ref = f"$field[{f['field_id']}]"
        by = [x["field_name"] for x in allf if x.get("type") == 20 and ref in str((x.get("property") or {}).get("formula_expression") or "")]
        out.append(f"「{name}」" + (f"改盯引用它的公式列「{'」或「'.join(by)}」" if by else "没有公式列引用它，盯不了，去掉，到点请本人在表里看"))
    return "这几列是表里的字段捷径带出来的，接口读不到、变了也不知道：" + "；".join(out) if out else None


def sheet_watch_problem(open_id, app, table, fields):
    """建在办挂 `--watch sheet|…` 时查一次；没授权、读不了都当没问题（跟盯单一样不发卡，查不通时 watch_text 会说）"""
    try:
        tok = _token(open_id) if (open_id or "").startswith("ou_") else None
        return shortcut_hint(tok, app, table, fields) if tok else None
    except Exception:
        return None


def sheet_state(open_id, app, table, record, fields):
    from . import bitableread, userbitable
    if not (open_id or "").startswith("ou_"):
        return _no("--user 要传本人的 open_id")
    try:
        tok = _token(open_id)
    except Exception as e:
        return _no(f"取不到他的授权：{str(e)[:120]}")
    if not tok:
        return _no("他还没授权读表或授权过期了（盯单不发授权卡）")
    try:
        got, _absent, forbidden = userbitable.batch_get(tok, app, table, [record])
    except Exception as e:   # 没权限、表不在了、飞书报错：都算这次没查成
        return _no(f"读不了这张表：{str(e)[:160]}")
    if record not in got:
        return _no("这一行没权限读" if record in (forbidden or []) else "这一行不在了")
    row = got[record]
    if any(name not in row for name in fields):   # 有没返回的列：真空着，还是接口读不到的捷径列（挂的时候没查成、或后来才加的捷径）
        try:
            hint = shortcut_hint(tok, app, table, fields)
        except Exception:
            hint = None
        if hint:
            return _no(hint)
    return {"ok": True, "app": app, "table": table, "record": record,
            "values": {name: bitableread._val_text(row.get(name)).strip() for name in fields}}


def main(a):
    if a.kind == "mail":
        d = mail_state(a.target, getattr(a, "user", None), getattr(a, "seen", None))
    else:
        fields = [x.strip() for x in (a.fields or "").split(",") if x.strip()]
        if not (a.app and a.table and a.record and fields):
            d = _no("sheet 要写全 --app --table --record --fields")
        else:
            d = sheet_state(a.user, a.app, a.table, a.record, fields)
    print(json.dumps(d, ensure_ascii=False))
    sys.exit(0 if d.get("ok") else 1)
