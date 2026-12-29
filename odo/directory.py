"""通讯录名单：给 `who` 找同名同事用。

只靠「聊过的人 + 机器人所在群的成员」认人，遇到同名的会找错人（两人职称一样时更分不出来）。
所以这里把应用通讯录可见范围里的人全拉一遍（人多时要几分钟），一天刷新一次，
存在 meta 里；`todos.find_people` 合进来，同名的都列出来、带部门和上级。
"""
import threading
import time

from . import store
from .feishu import FeishuError, client

TTL = 24 * 3600
META = "directory"
_lock = threading.Lock()


def _pages(path, step, **params):
    tok = None
    while True:
        p = dict(params, page_size=50)
        if tok:
            p["page_token"] = tok
        r = client().get(path, step, **p)
        yield from r.get("items") or []
        if not r.get("has_more"):
            return
        tok = r.get("page_token")


def fetch():
    """把通讯录可见范围里的部门和人全拉一遍。返回 {"users": {open_id: {...}}, "depts": {id: name}}。"""
    scope = client().get("/contact/v3/scopes", "查通讯录范围", department_id_type="open_department_id")
    todo, seen, depts, users = list(scope.get("department_ids") or []), set(), {}, {}
    for oid in scope.get("user_ids") or []:  # 单独授权到人的
        try:
            u = client().user(oid)
            if u.get("open_id"):
                users[u["open_id"]] = u
        except FeishuError:
            pass
    while todo:
        d = todo.pop()
        if d in seen:
            continue
        seen.add(d)
        if d not in depts:
            try:
                info = client().get(f"/contact/v3/departments/{d}", "查询部门", department_id_type="open_department_id").get("department") or {}
                depts[d] = info.get("name") or ""
            except FeishuError:
                depts[d] = ""
        try:
            for u in _pages("/contact/v3/users/find_by_department", "按部门列人", department_id=d,
                            user_id_type="open_id", department_id_type="open_department_id"):
                users[u["open_id"]] = u
            for c in _pages(f"/contact/v3/departments/{d}/children", "列子部门", department_id_type="open_department_id", fetch_child=False):
                cid = c.get("open_department_id")
                if cid:
                    depts[cid] = c.get("name") or ""
                    todo.append(cid)
        except FeishuError as e:
            print(f"[通讯录] 部门 {d} 拉不到：{e}", flush=True)
    out = {}
    for u in users.values():
        st = u.get("status") or {}
        if st.get("is_resigned") or not u.get("name"):
            continue
        out[u["open_id"]] = {"name": u["name"], "en_name": u.get("en_name") or None, "title": u.get("job_title") or None,
                             "depts": u.get("department_ids") or [], "leader": u.get("leader_user_id") or None,
                             "union_id": u.get("union_id") or None}   # 各应用的 open_id 不一样，给别的系统认人用这个
    return {"users": out, "depts": depts}


def refresh(force=False):
    """过期了才重拉；拉失败沿用旧名单。返回是否拉过。"""
    old = store.get_meta(META) or {}
    whole = any(u.get("union_id") for u in (old.get("users") or {}).values())   # 旧版存的没有 union_id，重拉一次
    if not force and whole and time.time() - (old.get("at") or 0) < TTL:
        return False
    if not _lock.acquire(blocking=False):
        return False
    try:
        data = fetch()
        if data["users"]:
            store.set_meta(META, {**data, "at": time.time()})
        return True
    except Exception as e:
        print(f"[通讯录] 刷新失败：{e}", flush=True)
        return False
    finally:
        _lock.release()


def loop(interval=3600):
    while True:
        refresh()
        time.sleep(interval)


def users():
    """{open_id: {name, en_name, title, dept, leader, leader_name}}；还没拉过就是空。"""
    data = store.get_meta(META) or {}
    us, depts = data.get("users") or {}, data.get("depts") or {}
    out = {}
    for oid, u in us.items():
        out[oid] = {"name": u["name"], "en_name": u.get("en_name"), "title": u.get("title"),
                    "dept": "、".join(n for n in (depts.get(d) for d in u.get("depts") or []) if n) or None,
                    "union_id": u.get("union_id"),
                    "leader": u.get("leader"), "leader_name": (us.get(u.get("leader")) or {}).get("name")}
    return out
