"""以用户本人身份在飞书多维表格里建自动化（工作流）。

例：协作表的「内容进度」从待签回改成待发货时，自动把那一行的合作日期记成当天。
飞书的自动化要本人（对这份表有编辑权限的人）来建，Odo 用他的授权建，建出来的创建人就是他。

    python3 -m odo bitable-workflows --user ou_… --app JN4W…                 # 看表里已有的自动化
    python3 -m odo bitable-workflows --user ou_… --app JN4W… --id wkf…       # 看一条的完整步骤
    python3 -m odo bitable-workflow-create --user ou_… --app JN4W… --file wf.json \
        --describe "「内容进度」从待签回改成待发货时，把这一行的合作日期改成当天" \
        --reason 为什么建 --flow 流程 --identity 身份 [--no-enable] [--wait 3600]
    python3 -m odo bitable-workflow-status 3 [--wait 3600]

wf.json 是飞书 workflow 的 JSON（title + steps，写法见 lark-cli 的 lark-base-workflow-schema.md），
不用带 client_token，这里按这一单的 id 生成，重跑不会建出两条。

    python3 -m odo bitable-workflow-update --user ou_… --app JN4W… --id wkf… --file wf.json --describe … …   # 整条换成新定义
    python3 -m odo bitable-workflow-disable --user ou_… --app JN4W… --id wkf… --reason … …                   # 关掉一条

规矩：同名的自动化已经有了就不建（改用飞书里那条，或换个名字）；确认卡片只认本人点；
建好 / 改好后按 --enable 开启，再读回一次，状态和步骤写进结果。

读回要和提交的对得上（12-04：飞书把 SetRecordTrigger 的 record_watch_info「修改前的值」悄悄丢了，
规则变成「任何状态改成待收货都写当天」，把已有的合作日期覆盖了）：提交时写了的条件，读回里少了任何一项，
就当没建成——马上关掉这条，结果记 failed，说清丢了哪项。

发确认卡之前先对表（触发条件里单选列写成了 text，要等他点完确认飞书才拒收）：表名、列名要在，
单选 / 多选写成文本的自动改成选项，选项名对不上的不发卡，直接 failed 让 Odo 改。
失败卡只说人话，飞书原始报错留在 error 里；同一条后来办成了，前面的失败卡自动撤掉。
"""
import json
import logging
import threading
import time

from . import store
from .config import BASE_WORKFLOW_ON, WORKFLOW_SCOPES
from .confirmtitle import clip
from .feishu import FeishuError
from .send import send_card
from .userauth import TOKEN_INVALID, _ureq, drop_token, scopes_ok, send_auth_card, valid_token

CONFIRM, CANCEL = "confirm", "cancel"
FINAL = ("done", "failed", "cancelled")
SCOPE_MISSING = {99991679}
NO_PERMISSION = {91403, 1254302, 800004135}
DESCRIBE_MAX = 300
SELECT_TYPES = (3, 4)   # 单选、多选
_run_lock = threading.RLock()
log = logging.getLogger("odo")


class WorkflowError(RuntimeError):
    pass


# ---------------- 接口（用户身份，base v3） ----------------
def _p(app, tail=""):
    return f"/base/v3/bases/{app}/workflows{tail}"


def list_workflows(token, app):
    items, page = [], None
    while True:
        body = {"page_size": 100}
        if page:
            body["page_token"] = page
        d = _ureq(token, "POST", _p(app, "/list"), "以用户身份列多维表格的自动化", json=body)
        items += d.get("items") or []
        page = d.get("page_token")
        if not d.get("has_more") or not page:
            return items


def get_workflow(token, app, wid):
    return _ureq(token, "GET", _p(app, f"/{wid}"), "以用户身份读自动化", params={"user_id_type": "open_id"})


def _create(token, app, body):
    return _ureq(token, "POST", _p(app), "以用户身份建自动化", json=body)


def _update(token, app, wid, body):
    return _ureq(token, "PUT", _p(app, f"/{wid}"), "以用户身份改自动化", json=body)


def _enable(token, app, wid):
    return _ureq(token, "PATCH", _p(app, f"/{wid}/enable"), "以用户身份开启自动化")


def _disable(token, app, wid):
    return _ureq(token, "PATCH", _p(app, f"/{wid}/disable"), "以用户身份关掉自动化")


def _read_back(token, app, wid):
    back = get_workflow(token, app, wid)
    back = back.get("workflow") or back
    return {"workflow_id": wid, "status": back.get("status"), "title": _title(back), "steps": back.get("steps")}


# 读回时这些 key 飞书可能省掉、不影响意思：组合方式默认 and，空列表 / null 本来就没写条件
_SKIP_KEYS = ("record_watch_conjunction", "trigger_control_list")
_KEY_NAMES = {"record_watch_info": "修改前的值", "field_watch_info": "监听的字段和值", "condition_list": "附加条件",
              "filter_info": "筛选条件", "condition": "分支条件", "field_values": "要填的值", "ref_info": "改哪一行"}


def lost_parts(sent_steps, back_steps):
    """提交时写了、读回里却没有的部分，返回人能看懂的说明列表；空列表 = 对得上。"""
    back = {s.get("id"): s for s in back_steps or [] if isinstance(s, dict)}
    lost = []
    for s in sent_steps or []:
        b = back.get(s.get("id"))
        name = s.get("title") or s.get("id")
        if b is None:
            lost.append(f"整步「{name}」")
            continue
        bdata = b.get("data") or {}
        for k, v in (s.get("data") or {}).items():
            if k in _SKIP_KEYS or not v:
                continue
            if not bdata.get(k):
                lost.append(f"「{name}」的{_KEY_NAMES.get(k, k)}")
    return lost


# ---------------- 发确认卡前对表 ----------------
def _tables(token, app):
    out, params = {}, {"page_size": 100}
    while True:
        d = _ureq(token, "GET", f"/bitable/v1/apps/{app}/tables", "以用户身份读数据表", params=params)
        out.update({t["name"]: t["table_id"] for t in d.get("items") or []})
        if not d.get("has_more") or not d.get("page_token"):
            return out
        params["page_token"] = d["page_token"]


def _field_items(node):
    """一步的 data 里所有写了 field_name 的地方：监听、附加条件、筛选、要填的值。"""
    if isinstance(node, dict):
        if isinstance(node.get("field_name"), str):
            yield node
        for v in node.values():
            yield from _field_items(v)
    elif isinstance(node, list):
        for v in node:
            yield from _field_items(v)


def _fix_select(item, field):
    """单选 / 多选列的值：文本改成选项（原地改）；返回表里没有的选项名。"""
    names = [o.get("name") for o in (field.get("property") or {}).get("options") or []]
    bad = []
    for v in item.get("value") if isinstance(item.get("value"), list) else []:
        if not isinstance(v, dict):
            continue
        if v.get("value_type") == "text":
            v["value_type"], v["value"] = "option", {"name": v.get("value")}
        opt = v.get("value")
        if v.get("value_type") == "option" and isinstance(opt, dict) and not opt.get("id") and names \
                and opt.get("name") not in names:
            bad.append(str(opt.get("name")))
    return bad


def check_fields(token, app, body):
    """拿表的真实列对一遍 body，单选写成文本的原地改好。返回对不上的说明列表；空列表 = 可以发卡。"""
    from .userbitable import list_fields
    tables, fields, problems = None, {}, []
    for s in body.get("steps") or []:
        data = s.get("data") or {}
        name, items = data.get("table_name"), list(_field_items(data))
        if not name or not items:
            continue
        if tables is None:
            tables = _tables(token, app)
        if name not in tables:
            problems.append(f"没有叫「{name}」的数据表，现有：{'、'.join(tables)}")
            continue
        if name not in fields:
            fields[name] = {f["field_name"]: f for f in list_fields(token, app, tables[name])}
        for it in items:
            f = fields[name].get(it["field_name"])
            if f is None:
                problems.append(f"「{name}」里没有「{it['field_name']}」这一列")
            elif f.get("type") in SELECT_TYPES:
                bad = _fix_select(it, f)
                if bad:
                    have = "、".join(o.get("name") or "" for o in f["property"]["options"])
                    problems.append(f"「{it['field_name']}」没有「{'、'.join(bad)}」这个选项，现有：{have}")
    return list(dict.fromkeys(problems))


def _precheck(row, token):
    """建 / 改之前对表；读不到表结构（没授权读表等）就不拦，照旧让飞书去校验。"""
    body = json.loads(row["body"])
    try:
        problems = check_fields(token, row["app_token"], body)
    except FeishuError as e:
        if e.code in TOKEN_INVALID:
            raise
        log.warning("自动化 #%s 发卡前没对成表：%s", row["id"], e)
        return
    if problems:
        raise WorkflowError("定义和表对不上：" + "；".join(problems))
    _set(row["id"], body=_j(body))


def _wid(d):
    return d.get("workflow_id") or (d.get("workflow") or {}).get("workflow_id") or d.get("id")


def _title(w):
    return (w.get("title") or w.get("name") or "").strip()


# ---------------- 记录 ----------------
def _row(rid):
    return store.db().execute("SELECT * FROM user_workflows WHERE id=?", (rid,)).fetchone()


def _set(rid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    store.db().execute(f"UPDATE user_workflows SET {cols} WHERE id=?", (*fields.values(), rid))
    store.db().commit()


def _j(v):
    return json.dumps(v, ensure_ascii=False)


def get(rid):
    row = _row(rid)
    if not row:
        return None
    out = {k: row[k] for k in ("id", "open_id", "app_token", "title", "describe", "reason", "flow", "status",
                               "workflow_id", "confirmed_by", "confirmed_at", "created_at", "finished_at",
                               "auth_message_id", "confirm_message_id", "result_message_id", "error")}
    out["action"] = row["action"] or "create"
    out["target_id"] = row["target_id"]
    out["enable"] = bool(row["enable"])
    out["result"] = json.loads(row["result"]) if row["result"] else None
    return out


def wait(rid, timeout=3600, interval=3):
    end = time.time() + timeout
    while True:
        r = get(rid)
        if r is None or r["status"] in FINAL or time.time() >= end:
            return r
        time.sleep(interval)


# ---------------- 卡片 ----------------
def _send_auth(row):
    return send_auth_card(row["open_id"], "需要你授权我在多维表格里建自动化", [
        f"**建什么**：{row['describe']}\n**为什么建**：{row['reason']}",
        "授权后我先把这条自动化发给你看，你点了确认才会用你的身份建。在**电脑上**点下面的按钮授权就行",
    ], row["identity"], row["flow"], scope=WORKFLOW_SCOPES)


# 每种动作的说法：确认卡标题、两个按钮、结果卡标题、失败卡标题
_WORDS = {
    "create": ("建自动化「{}」？", "确认建", "先不建", "建好了", "自动化没建成"),
    "update": ("改自动化「{}」？", "确认改", "先不改", "改好了", "自动化没改成"),
    "disable": ("关掉自动化「{}」？", "确认关", "先不关", "关掉了", "自动化没关掉"),
}


def _action(row):
    return row["action"] or "create"


def _send_confirm(row):
    from .choices import send_choice_card
    act = _action(row)
    ask, yes, no = _WORDS[act][:3]
    ask = ask.format(clip(row["title"], 26))
    if act == "disable":
        body = [f"**自动化名称**：{row['title']}（用你的身份关）\n**为什么关**：{row['reason']}",
                "<font color='grey'>关掉后不再自动改表，已经改过的行不动；要用时在表里「自动化」再开启。</font>"]
    else:
        on = ("改好后马上开启" if act == "update" else "建好后马上开启") if row["enable"] else \
            "先关着，要用时在表里「自动化」开启"
        why = "为什么改" if act == "update" else "为什么建"
        body = [f"**自动化名称**：{row['title']}（用你的身份{'改' if act == 'update' else '建'}）\n**做什么**：{row['describe']}\n**{why}**：{row['reason']}",
                f"<font color='grey'>{on}；只对之后的修改生效，表里已有的行不动。</font>"]
    d = send_choice_card(row["open_id"], ask, body,
                         [{"label": yes, "value": CONFIRM, "type": "primary_filled"},
                          {"label": no, "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]])
    return d.get("message_id")


def _send_result(row, result):
    act = _action(row)
    on = "已开启" if result.get("status") == "enabled" else "已关闭" if act == "disable" else "还没开启"
    lines = [f"**状态**：{on}"] if act == "disable" else [f"**做什么**：{row['describe']}\n**状态**：{on}"]
    lines.append("在表右上角「自动化」里能看到它，创建人是你；不想要了在那里关掉或删掉就行")
    d = send_card(row["open_id"], f"自动化「{row['title']}」{_WORDS[act][3]}", lines,
                  row["identity"], row["flow"], template="green", to_type="open_id")
    return d.get("message_id")


def _plain_error(row, err):
    """失败卡上给同事看的话：自己写的说明照说，飞书接口的原始报错不给他看（留在 error 里）。"""
    if isinstance(err, (str, WorkflowError)):
        return str(err)
    if getattr(err, "code", None) in NO_PERMISSION:
        return "你对这份表没有改自动化的权限"
    if _action(row) == "create" and row["workflow_id"]:
        return "已经建出来了，但没能开启，在表右上角「自动化」里能看到它，要我再试跟我说一声～"
    return "飞书没收下，这次没办成，要我再试跟我说一声～"


def _send_failure(row, err):
    d = send_card(row["open_id"], _WORDS[_action(row)][4], [f"**{row['title']}**：{_plain_error(row, err)}"],
                  row["identity"], row["flow"], template="orange", to_type="open_id")
    return d.get("message_id")


def _recalled(message_id):
    return store.db().execute("SELECT 1 FROM sends WHERE message_id=? AND msg_type='recall' AND error IS NULL LIMIT 1",
                              (message_id,)).fetchone() is not None


def _recall_failures(row):
    """这条办成了：同一个人、同一份表、同一条自动化之前的失败卡撤掉，只留成功那张。"""
    from .send import recall
    off = _action(row) == "disable"
    for old in store.db().execute(
            "SELECT * FROM user_workflows WHERE open_id=? AND app_token=? AND id<? AND status='failed' "
            "AND result_message_id IS NOT NULL ORDER BY id", (row["open_id"], row["app_token"], row["id"])).fetchall():
        same = old["title"] == row["title"] or (old["workflow_id"] and old["workflow_id"] == row["workflow_id"])
        if not same or (_action(old) == "disable") != off or _recalled(old["result_message_id"]):
            continue
        try:
            recall(old["result_message_id"], row["flow"], reason=f"自动化 #{row['id']} 已经办成", force=True)
        except Exception as e:   # 撤不掉（太久、已经撤过）不影响办成的这条
            log.warning("自动化 #%s 的失败卡没撤成：%s", old["id"], e)


# ---------------- 流程 ----------------
def _fail(rid, err, notify, result=None):
    row = _row(rid)
    mid = None
    if notify:
        try:
            mid = _send_failure(row, err)
        except Exception:
            pass
    extra = {"result": _j(result)} if result is not None else {}
    _set(rid, status="failed", error=str(err), result_message_id=mid, finished_at=store.now(), **extra)


def _need_auth(rid, row, err=None):
    _set(rid, status="waiting_auth", auth_message_id=_send_auth(row), error=str(err) if err else None)


def _run(rid):
    """缺授权 → 授权卡；没确认 → 查重 / 查目标、发确认卡；已确认 → 建或改或关、读回、核对。"""
    row = _row(rid)
    if not row or row["status"] in FINAL or row["status"] == "running":
        return
    act = _action(row)
    notify = bool(row["auth_message_id"] or row["confirm_message_id"])
    token = valid_token(row["open_id"])
    if not token or not scopes_ok(row["open_id"], WORKFLOW_SCOPES):
        _need_auth(rid, row)
        return
    app, target = row["app_token"], row["target_id"]
    try:
        items = list_workflows(token, app)
        if act == "create":
            same = [w for w in items if _title(w) == row["title"]]
            if same:   # 别人或上一次已经建过：不再建第二条
                w = same[0]
                raise WorkflowError(f"表里已经有同名的自动化（{_wid(w)}，{w.get('status') or '状态不明'}），没再建")
        else:
            if not any(_wid(w) == target for w in items):
                raise WorkflowError(f"表里没找到这条自动化（{target}），可能已经被删了")
            if act == "update":
                same = [w for w in items if _title(w) == row["title"] and _wid(w) != target]
                if same:
                    raise WorkflowError(f"表里已经有另一条同名的自动化（{_wid(same[0])}），换个名字再改")
        if not row["confirmed_at"]:
            if act != "disable":
                _precheck(row, token)
            _set(rid, status="waiting_confirm", confirm_message_id=_send_confirm(row), error=None)
            return
        _set(rid, status="running", error=None)
        if act == "create":
            body = dict(json.loads(row["body"]), client_token=f"odo-wf-{rid}")
            wid = _wid(_create(token, app, body))
            if not wid:
                raise WorkflowError("飞书没返回自动化 id，建没建成得到表里看一眼")
            _set(rid, workflow_id=wid)
        else:
            wid = target
            _set(rid, workflow_id=wid)
        if act == "update":
            _update(token, app, wid, json.loads(row["body"]))
        if act == "disable":
            _disable(token, app, wid)
        elif row["enable"]:
            _enable(token, app, wid)
        result = _read_back(token, app, wid)
        if act == "disable":
            if result["status"] == "enabled":
                raise WorkflowError("关了之后读回还是开着，到表的「自动化」里手动关一下")
        else:
            lost = lost_parts(json.loads(row["body"]).get("steps"), result["steps"])
            if lost:   # 条件没收下：宁可先关，不能让它按缺了条件的规则改表
                result["lost"] = lost
                try:
                    _disable(token, app, wid)
                    result["status"] = _read_back(token, app, wid)["status"]
                except FeishuError as e:
                    result["disable_error"] = str(e)
                off = "已经先把它关掉了" if result["status"] != "enabled" else "我没能关掉它，请到表的「自动化」里手动关一下"
                _fail(rid, f"飞书没收下{'、'.join(lost)}，照现在的样子会改到不该改的行，{off}", notify, result)
                return
    except FeishuError as e:
        if e.code in TOKEN_INVALID:
            drop_token(row["open_id"])
            _need_auth(rid, _row(rid), e)
        elif e.code in SCOPE_MISSING:
            _need_auth(rid, _row(rid), e)
        else:
            _fail(rid, e, notify)
        return
    except WorkflowError as e:
        _fail(rid, e, notify)
        return
    try:
        mid = _send_result(_row(rid), result)
    except Exception as e:
        mid, result["card_error"] = None, str(e)
    _set(rid, status="done", result=_j(result), result_message_id=mid, finished_at=store.now())
    if mid:
        _recall_failures(_row(rid))


def _check_body(body):
    if not isinstance(body, dict):
        raise ValueError("wf.json 要是一个对象：{title, steps}")
    body = {k: v for k, v in body.items() if k != "client_token"}
    if not str(body.get("title") or "").strip():
        raise ValueError("自动化要有 title（查重按它）")
    steps = body.get("steps")
    if not isinstance(steps, list) or len(steps) < 2:
        raise ValueError("steps 至少要一个触发和一个动作")
    if not str(steps[0].get("type") or "").endswith("Trigger"):
        raise ValueError("第一步要是触发（…Trigger）")
    ids = [s.get("id") for s in steps]
    if len(set(ids)) != len(ids) or not all(ids):
        raise ValueError("每一步要有不重复的 id")
    for s in steps:
        nxt = s.get("next")
        if nxt is not None and nxt not in ids:
            raise ValueError(f"{s['id']} 的 next 指向不存在的 {nxt}")
    return body


def _check_common(open_id, app_token, describe, reason, identity, need_describe=True):
    if not BASE_WORKFLOW_ON:
        raise ValueError("开放平台还没开通 base:workflow 权限（开通发版后服务端的 odo.env 设 ODO_BASE_WORKFLOW=1）")
    if not open_id or not open_id.startswith("ou_"):
        raise ValueError("open_id 应以 ou_ 开头")
    if not app_token:
        raise ValueError("要给多维表格 app_token")
    describe = " ".join(str(describe or "").split())
    if (need_describe and not describe) or len(describe) > DESCRIBE_MAX:
        raise ValueError(f"--describe 用一两句话写清什么时候触发、做什么（最多 {DESCRIBE_MAX} 字），会写进确认卡片")
    if not reason or not identity:
        raise ValueError("要写 reason 和 identity")
    return describe


def _start(action, open_id, app_token, title, body, describe, reason, flow, identity, enable, requested_by, target=None):
    cur = store.db().execute(
        """INSERT INTO user_workflows(open_id, app_token, title, body, describe, reason, flow, identity, requested_by,
             enable, status, created_at, action, target_id) VALUES(?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?, ?)""",
        (open_id, app_token, title, _j(body) if body is not None else None, describe, reason, flow, identity,
         requested_by, 1 if enable else 0, store.now(), action, target))
    store.db().commit()
    rid = cur.lastrowid
    with _run_lock:
        _run(rid)
    return get(rid)


def user_workflow_create(open_id, app_token, body, describe, reason, flow, identity, enable=True, requested_by=None):
    """以 open_id 本人的身份在 app_token 这份多维表格里建一条自动化：先查重、发确认卡，本人确认后建、开启、读回。"""
    describe = _check_common(open_id, app_token, describe, reason, identity)
    body = _check_body(body)
    return _start("create", open_id, app_token, body["title"].strip(), body, describe, reason, flow, identity,
                  enable, requested_by)


def _check_wid(workflow_id):
    if not str(workflow_id or "").startswith("wkf"):
        raise ValueError("--id 要给自动化 id（wkf…，bitable-workflows 能列出来）")
    return workflow_id


def user_workflow_update(open_id, app_token, workflow_id, body, describe, reason, flow, identity, enable=True,
                         requested_by=None):
    """把已有的一条自动化整条换成新定义（飞书 PUT）：本人确认后改、开启、读回核对。"""
    describe = _check_common(open_id, app_token, describe, reason, identity)
    workflow_id = _check_wid(workflow_id)
    body = _check_body(body)
    return _start("update", open_id, app_token, body["title"].strip(), body, describe, reason, flow, identity,
                  enable, requested_by, workflow_id)


def user_workflow_disable(open_id, app_token, workflow_id, reason, flow, identity, title=None, requested_by=None):
    """关掉一条自动化（不删）：本人确认后关、读回。title 不给就按表里现在的名字。"""
    _check_common(open_id, app_token, "", reason, identity, need_describe=False)
    workflow_id = _check_wid(workflow_id)
    if not title:
        token = valid_token(open_id)
        if token and scopes_ok(open_id, WORKFLOW_SCOPES):
            try:
                title = next((_title(w) for w in list_workflows(token, app_token) if _wid(w) == workflow_id), None)
            except FeishuError:
                title = None
    return _start("disable", open_id, app_token, title or workflow_id, None, "关掉这条自动化", reason, flow, identity,
                  False, requested_by, workflow_id)


def user_workflows(open_id, app_token, workflow_id=None):
    """只读：列表里已有的自动化，或读一条的完整步骤。没授权 / 缺权限直接报错，不发卡（要建时才发）。"""
    token = valid_token(open_id)
    if not token or not scopes_ok(open_id, WORKFLOW_SCOPES):
        raise ValueError("他还没给 Odo 授权自动化权限；要建时 bitable-workflow-create 会发授权卡")
    if workflow_id:
        return get_workflow(token, app_token, workflow_id)
    return [{"workflow_id": _wid(w), "title": _title(w), "status": w.get("status")} for w in list_workflows(token, app_token)]


def on_choice(message_id):
    row = store.db().execute("SELECT * FROM user_workflows WHERE confirm_message_id=?", (message_id,)).fetchone()
    if not row:
        return
    from .choices import get_choice
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != row["open_id"]:
        return
    with _run_lock:
        if c["value"] == CONFIRM:
            cur = store.db().execute(
                "UPDATE user_workflows SET confirmed_by=?, confirmed_at=? WHERE id=? AND status='waiting_confirm' "
                "AND confirmed_at IS NULL", (c["operator"], c.get("chosen_at") or store.now(), row["id"]))
            store.db().commit()
            if cur.rowcount:
                _run(row["id"])
        else:
            store.db().execute("UPDATE user_workflows SET status='cancelled', finished_at=? WHERE id=? "
                               "AND status='waiting_confirm'", (store.now(), row["id"]))
            store.db().commit()


def resume(open_id):
    """授权完成后，把这个人等着授权的自动化接着跑。"""
    ids = [r[0] for r in store.db().execute(
        "SELECT id FROM user_workflows WHERE open_id=? AND status='waiting_auth' ORDER BY id", (open_id,))]
    with _run_lock:
        for rid in ids:
            try:
                _run(rid)
            except Exception as e:
                _fail(rid, e, True)


def recover():
    """serve 启动时：停在 running 的不重建（client_token 防重，但宁可不碰），读回有没有建成。"""
    with _run_lock:
        for row in store.db().execute("SELECT * FROM user_workflows WHERE status='running'").fetchall():
            _fail(row["id"], "建到一半我这边断了一下，没敢再建一遍，建没建成到表的「自动化」里看一眼", True)
