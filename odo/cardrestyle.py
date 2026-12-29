"""把以前点过的确认卡改成新样式（主人 12-07：结果写回原卡，标题栏状态标签，分隔线下灰色名目 + 内容）。

只改卡片，不另发任何消息；飞书只让改 14 天内的卡，更早的跳过。
    python3 -m odo card-restyle [--days 13] [--dry-run]
"""
import json
import re

from . import store

DAYS = 13


def _card_text(mid, label):
    """从原卡片正文里取「**收件人**：…」这一行的值（发信卡发出后 payload 已经清掉了）"""
    row = store.db().execute("SELECT card FROM choice_cards WHERE message_id=?", (mid,)).fetchone()
    if not row:
        return ""
    m = re.search(rf"\*\*{label}\*\*[:：]\s*([^\\\n]+)", row["card"] or "")
    return m.group(1).strip() if m else ""


def _since(days):
    return store.now() - days * 86400


def bitable_cards(since):
    from . import userbitable
    out = []
    for row in store.db().execute("""SELECT * FROM user_writes WHERE confirm_message_id IS NOT NULL AND result IS NOT NULL
                                     AND status IN ('done', 'partial', 'failed') AND finished_at>=?""", (since,)).fetchall():
        if str(row["confirmed_by"] or "").startswith("auto:"):
            continue

        def go(row=row):
            plan, result = json.loads(row["plan"]), json.loads(row["result"])
            fn = (userbitable._send_result_add if plan.get("add")
                  else userbitable._send_result_delete if plan.get("delete")
                  else userbitable._send_result_split if plan.get("split") else userbitable._send_result)
            real = userbitable.send_card
            userbitable.send_card = lambda *a, **k: {}   # 改不了原卡就算了，不补发
            try:
                return bool(fn(row, plan, result))
            finally:
                userbitable.send_card = real
        out.append((row["confirm_message_id"], f"改表 {row['table_name'] or ''}", go))
    return out


def sheet_cards(since):
    """改电子表格的确认卡：逐格清单折起来，结果只列算出来的值"""
    from . import sheetupdate
    out = []
    for row in sheetupdate._db().execute("""SELECT * FROM sheet_updates WHERE confirm_message_id IS NOT NULL AND result IS NOT NULL
                                            AND status='done' AND finished_at>=?""", (since,)).fetchall():
        def go(row=row):
            plan, result = json.loads(row["plan"]), json.loads(row["result"])
            mid = row["confirm_message_id"]
            rec = store.db().execute("SELECT card FROM choice_cards WHERE message_id=?", (mid,)).fetchone()
            if not rec or not rec["card"]:
                return False
            card = sheetupdate.fold_confirm_card(json.loads(rec["card"]), plan)
            if card:
                store.db().execute("UPDATE choice_cards SET card=? WHERE message_id=?", (json.dumps(card, ensure_ascii=False), mid))
                store.db().commit()
            real = sheetupdate.send_card
            sheetupdate.send_card = lambda *a, **k: {}   # 改不了原卡就算了，不补发
            try:
                return bool(sheetupdate._send_result(dict(row), plan, result))
            finally:
                sheetupdate.send_card = real
        out.append((row["confirm_message_id"], f"改电子表格 {len(json.loads(row['plan']).get('cells') or [])} 格", go))
    return out


def mail_cards(since):
    from .choices import card_result
    from .usermail import SEND_FLOW
    out = []
    for r in store.db().execute("SELECT key, value FROM meta WHERE key LIKE 'mail_send:%'").fetchall():
        rec = json.loads(r["value"])
        if rec.get("status") not in ("sent", "failed", "cancelled") or (rec.get("done_at") or 0) < since:
            continue
        mid = r["key"].split(":", 1)[1]
        subject, to = _card_text(mid, "主题"), _card_text(mid, "收件人")
        title = f"邮件「{subject}」" if subject else "替你发的邮件"
        if rec["status"] == "sent":
            tag, lines = ("已发送", "green"), [f"已经用你的邮箱发给 **{to}** 了" if to else "已经用你的邮箱发出去了"]
        elif rec["status"] == "failed":
            tag, lines = ("没发出去", "red"), [f"<font color='red'>{rec.get('error') or ''}</font>"]
        else:
            tag, lines = ("没发", "grey"), ["这封先不发"]
        out.append((mid, title, lambda mid=mid, tag=tag, lines=lines, title=title:
                    card_result(mid, SEND_FLOW, tag, lines, gap=False, title=title)))
    return out


# 哪几类确认卡要翻新：(名目, 取卡的函数)。函数收 since，回 [(message_id, 标题, 翻新这张卡的函数)]。
# 自己的业务卡要一起翻新的，照上面几个的样子写一个，登记到这里
KINDS = [("改表", bitable_cards), ("改电子表格", sheet_cards), ("发邮件", mail_cards)]


def run(days=DAYS, dry_run=False, only=None):
    since = _since(days)
    items = []
    for kind, fn in KINDS:
        if only and kind != only:
            continue
        for mid, title, go in fn(since):
            items.append({"kind": kind, "message_id": mid, "title": title, "go": go})
    out = []
    for it in items:
        ok = None
        if not dry_run:
            try:
                ok = bool(it["go"]())
            except Exception as e:  # noqa: BLE001
                ok = f"出错：{e}"
        out.append({k: v for k, v in it.items() if k != "go"} | ({"ok": ok} if not dry_run else {}))
    return {"count": len(out), "dry_run": dry_run, "cards": out}
