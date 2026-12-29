"""智能体名单卡：同事忙的时候 Odo 先去问他的哪个智能体，本人确认一位，发出去的名单卡就自动更新一次。

    python3 -m odo roster list                                        名单现在什么样
    python3 -m odo roster set <名字> --bot 小云 --kind 财务 --ask … [--reach 怎么找到它]     本人确认了主要用哪个（记下就改卡）
    python3 -m odo roster asking <名字> …                              问了还没回的
    python3 -m odo roster drop <名字>                                  本人说没有常用的、不想让找，从卡上去掉
    python3 -m odo roster-post --to <oc_群> --flow odo.agent_roster    发名单卡，再引用它用普通文字 @ 群里所有智能体（它们读不到卡片）

样式是「流式」：✓ 已确认、◌ 还在问，改原卡不另发。名字用 callname 的叫法。
「默认不说话的群」（silentgroup）第一次发照样要主人点确认卡，卡片和 @ 那条合成一次确认；之后只有名单变了才由 refresh 改这张卡，
不再逐次问他。别的办法改这张卡（edit-note）照旧拦。
"""
import json
import sqlite3
import sys

from . import callname, store

FLOW = "odo.agent_roster"
LIVE_DAYS = 13            # 飞书只能改 14 天内的卡片，留一天余量
COLORS = {}              # 「管哪一块」的标签颜色，自己登记：{"财务": "purple", "研发": "turquoise"}；没登记的用蓝色


def _db():
    c = store.db()
    c.execute("""CREATE TABLE IF NOT EXISTS agent_roster (
        open_id TEXT PRIMARY KEY, bot TEXT, kind TEXT, ask TEXT, status TEXT, at INTEGER)""")
    if "reach" not in {r[1] for r in c.execute("PRAGMA table_info(agent_roster)")}:   # 怎么找到它
        try:
            c.execute("ALTER TABLE agent_roster ADD COLUMN reach TEXT")
        except sqlite3.OperationalError as e:      # 两个线程一起加，后到的那个
            if "duplicate" not in str(e):
                raise
    c.execute("CREATE TABLE IF NOT EXISTS agent_roster_cards (message_id TEXT PRIMARY KEY, chat_id TEXT, sent_at INTEGER)")
    return c


def rows(status=None):
    return [{**dict(r), "name": callname.of(r["open_id"])} for r in _db().execute("SELECT * FROM agent_roster ORDER BY at, rowid")
            if r["status"] in ((status,) if status else ("ok", "asking"))]


def is_asking(open_id):
    """问过他主要用哪个、他还没答（待回的私聊带上这一条，codexreply 提示 Codex 记进名单）"""
    r = _db().execute("SELECT status FROM agent_roster WHERE open_id=?", (open_id,)).fetchone() if open_id else None
    return bool(r) and r["status"] == "asking"


def _who(name):
    from . import directory
    from .todos import resolve_person
    if name in directory.users():      # Odo 没聊过的人，全公司通讯录里有也认
        return name
    ou, _, note = resolve_person(name, name if name.startswith("ou_") else None)
    if not ou:
        raise ValueError(f"没对上「{name}」是谁{f'（{note}）' if note else ''}，用全名或 open_id")
    return ou


def save(name, status, bot=None, kind=None, ask=None, reach=None):
    """记一位，返回发出去的卡改了几张。内容没变就不动卡。reach（怎么找到它）没写的留着原来的，换了智能体就清掉"""
    ou, c = _who(name), _db()
    bot, kind, ask = (" ".join((x or "").split()) or None for x in (bot, kind, ask))
    if status == "ok" and not (bot and kind and ask):
        raise ValueError("确认了的要写全 --bot（智能体叫什么）、--kind（管哪一块，6 个字以内）、--ask（找它问什么）")
    old = c.execute("SELECT * FROM agent_roster WHERE open_id=?", (ou,)).fetchone()
    reach = " ".join(reach.split()) or None if reach is not None else old["reach"] if old and old["bot"] == bot else None
    if old and (old["bot"], old["kind"], old["ask"], old["status"], old["reach"]) == (bot, kind, ask, status, reach):
        return {"open_id": ou, "name": callname.of(ou), "status": status, "changed": False}
    at = old["at"] if old and old["status"] == status else store.now()   # 改几个字不挪位置
    c.execute("INSERT OR REPLACE INTO agent_roster (open_id, bot, kind, ask, status, at, reach) VALUES (?,?,?,?,?,?,?)",
              (ou, bot, kind, ask, status, at, reach))
    c.commit()
    return {"open_id": ou, "name": callname.of(ou), "status": status, "changed": True, **refresh()}


def title():
    ok, asking = len(rows("ok")), len(rows("asking"))
    return f"智能体名单：已确认 {ok} / {ok + asking}" if asking else f"智能体名单：{ok} 位都确认了"


def render(now=None):
    ok, asking = rows("ok"), rows("asking")

    def md(text, **k):
        return {"tag": "markdown", "content": text, **k}
    els = []
    if ok:
        els.append(md(f"**已确认**　<font color='grey'>{len(ok)} 位</font>"))
        els += [md(f"<font color='green'>✓</font> **{r['name']} → {r['bot']}**　"
                   f"<text_tag color='{COLORS.get(r['kind'], 'blue')}'>{r['kind']}</text_tag>\n{r['ask']}") for r in ok]
        els.append({"tag": "hr"})
    if asking:
        els += [md(f"**还在问**　<font color='grey'>{len(asking)} 位</font>"),
                md("　".join(f"<font color='orange'>◌</font> {r['name']}" for r in asking)), {"tag": "hr"}]
    import datetime
    at = datetime.datetime.fromtimestamp(now or store.now(), datetime.timezone(datetime.timedelta(hours=8))).strftime("%m-%d %H:%M")
    els.append(md(f"<font color='grey'>{'确认一位，这张卡就更新一次　' if asking else ''}{at} 更新</font>", text_size="notation"))
    tag = ("更新中", "orange") if asking else ("已确认", "green")
    return {"schema": "2.0", "config": {"update_multi": True, "summary": {"content": title()}},
            "header": {"title": {"tag": "plain_text", "content": title()}, "template": "blue" if asking else "green",
                       "text_tag_list": [{"tag": "text_tag", "text": {"tag": "plain_text", "content": tag[0]}, "color": tag[1]}]},
            "body": {"elements": els}}


def refresh():
    """名单变了：发出去的卡都改成现在的样子（不提醒对方）。改不了的（被撤、过期）报出来，不影响记名单"""
    from . import send
    done, failed = [], []
    for r in _db().execute("SELECT * FROM agent_roster_cards WHERE sent_at>=?", (store.now() - LIVE_DAYS * 86400,)).fetchall():
        try:
            send.edit_card(r["message_id"], render(), FLOW, clicked=True)   # clicked：不逐次问主人，见文件头
            done.append(r["message_id"])
        except Exception as e:  # noqa: BLE001  edit_card 已经把失败记进 sends
            failed.append(f"{r['message_id']}：{str(e)[:120]}")
    return {"cards": done, **({"failed": failed} if failed else {})}


def at_text(chat_id):
    """引用名单卡 @ 群里所有智能体的那段普通文字：它们读不到卡片，所以把已确认的也写在字里"""
    from .feishu import client
    me = (store.get_meta("bot") or {}).get("open_id")
    ats = "".join(f'<at user_id="{b["bot_id"]}">{b.get("bot_name") or ""}</at> ' for b in client().chat_bots(chat_id) if b.get("bot_id") != me)
    ok = "\n".join(f"{r['name']} → {r['bot']}：{r['ask']}" for r in rows("ok"))
    return (f"{ats.strip()}\n大家忙的时候，我会先问他自己的智能体～\n{ok}\n"
            "上面这张卡会动态更新，本人确认一位就加一位，以卡上的为准。这条不用回").strip()


def post(a):
    """发名单卡，再引用它 @ 所有智能体。默认不说话的群先压着，主人点一次「发」两条一起发"""
    from . import review, send
    if not rows("ok"):
        raise ValueError("名单里还没有确认了的人")
    a.text = a.text or at_text(a.to)
    a.title = f"名单卡「{title()}」，再引用它 @ 大家"   # 只给确认卡看
    held = review.hold(a, text=a.text)
    if held:
        return held
    d = send.send_message(a.to, "interactive", render(), flow=a.flow, to_type=a.to_type, reply_to=a.reply_to)
    c = _db()
    c.execute("INSERT OR REPLACE INTO agent_roster_cards (message_id, chat_id, sent_at) VALUES (?,?,?)",
              (d["message_id"], d.get("chat_id") or a.to, store.now()))
    c.commit()
    send.send_message(a.to, "text", {"text": a.text}, flow=a.flow, to_type=a.to_type, reply_to=d["message_id"], asks=False)
    return d


def main(a):
    try:
        if a.roster_cmd == "list":
            out = {"title": title(), "rows": rows()}
        elif a.roster_cmd == "set":
            out = save(a.name, "ok", a.bot, a.kind, a.ask, a.reach)
        else:
            out = [save(n, "asking" if a.roster_cmd == "asking" else "none") for n in a.name]
    except ValueError as e:
        print(f"没记：{e}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(out, ensure_ascii=False, indent=1))
