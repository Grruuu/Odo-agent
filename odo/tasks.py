"""飞书任务：以 Odo 身份建任务，负责人默认是主人，出现在他的「任务 → 我负责的」里（主人 11-25）。

    python3 -m odo task-create --summary 广告托管正式切换 --due 2026-12-01 --flow odo.dev_plan \
        [--description 描述 | --description-file d.md] [--start 2026-11-30] [--subtask 定初始参数 --subtask …] \
        [--assignee ou_xxx] [--follower ou_xxx] [--tasklist 清单 guid]
    python3 -m odo task-create --file tasks.json --flow odo.dev_plan     一次建一批（格式见 load_batch）

日期写 YYYY-MM-DD 是全天任务；写 "YYYY-MM-DD HH:MM" 按北京时间到点。创建人显示 Odo（应用身份，task:task:write）。
同一份内容重跑不会建出第二条（client_token 由 flow + 标题 + 日期 + 描述算出来）。
"""
import datetime as dt
import json
import os
import uuid

BJ = dt.timezone(dt.timedelta(hours=8))
APPLINK = "https://applink.feishu.cn/client/todo/detail?guid="


def when(text):
    """'2026-12-01' → 全天；'2026-12-01 18:00' → 北京时间那一刻"""
    text = (text or "").strip()
    if not text:
        return None
    if len(text) == 10:
        d = dt.date.fromisoformat(text)
        ts = dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc)  # 全天任务：当天 UTC 0 点
        return {"timestamp": str(int(ts.timestamp() * 1000)), "is_all_day": True}
    t = dt.datetime.fromisoformat(text.replace("T", " "))
    if t.tzinfo is None:
        t = t.replace(tzinfo=BJ)
    return {"timestamp": str(int(t.timestamp() * 1000)), "is_all_day": False}


def owner_open_id():
    oid = os.environ.get("FEISHU_OWNER_OPEN_ID")
    if not oid:
        raise ValueError("没给 --assignee，也没设 FEISHU_OWNER_OPEN_ID")
    return oid


def task_body(summary, flow, description=None, start=None, due=None, assignees=None, followers=None,
              tasklist=None, key=""):
    summary = (summary or "").strip()
    if not summary:
        raise ValueError("任务标题是空的")
    start_v, due_v = when(start), when(due)
    if start_v and due_v and int(start_v["timestamp"]) > int(due_v["timestamp"]):
        raise ValueError(f"「{summary}」开始时间晚于截止时间")
    members = [{"id": i, "type": "user", "role": "assignee"} for i in (assignees or [owner_open_id()])]
    members += [{"id": i, "type": "user", "role": "follower"} for i in (followers or [])]
    seed = json.dumps([flow, key, summary, start, due, description or ""], ensure_ascii=False)
    body = {"summary": summary, "members": members,
            "client_token": str(uuid.uuid5(uuid.NAMESPACE_URL, "odo-task/" + seed)),
            "extra": json.dumps({"by": "odo", "flow": flow, "owner": os.environ.get("ODO_OWNER") or None}, ensure_ascii=False)}
    if description:
        body["description"] = description.strip()
    if start_v:
        body["start"] = start_v
    if due_v:
        body["due"] = due_v
    if tasklist:
        body["tasklists"] = [{"tasklist_guid": tasklist}]
    return body


def load_batch(text):
    """[{"summary", "description"?, "start"?, "due"?, "assignees"?, "followers"?, "tasklist"?,
         "subtasks"?: ["标题" | {"summary", "due"?, "description"?}]}]，也可以只给一个对象"""
    items = json.loads(text)
    items = [items] if isinstance(items, dict) else items
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        raise ValueError("--file 要是任务对象，或任务对象的列表")
    return items


def create(client, item, flow):
    """建一个任务和它的子任务，返回 {summary, guid, url, subtasks:[…]}。子任务负责人、截止默认跟主任务"""
    assignees = item.get("assignees") or None
    body = task_body(item.get("summary"), flow, item.get("description"), item.get("start"), item.get("due"),
                     assignees, item.get("followers"), item.get("tasklist"))
    task = client.request("POST", "/task/v2/tasks", "建任务", params={"user_id_type": "open_id"}, json=body)["task"]
    out = {"summary": task["summary"], "guid": task["guid"], "url": task.get("url") or APPLINK + task["guid"], "subtasks": []}
    for s in item.get("subtasks") or []:
        s = {"summary": s} if isinstance(s, str) else s
        sb = task_body(s.get("summary"), flow, s.get("description"), None, s.get("due", item.get("due")),
                       s.get("assignees") or assignees, key=task["guid"])
        sub = client.request("POST", f"/task/v2/tasks/{task['guid']}/subtasks", "建子任务",
                             params={"user_id_type": "open_id"}, json=sb)["subtask"]
        out["subtasks"].append({"summary": sub["summary"], "guid": sub["guid"]})
    return out


def main(a):
    from .feishu import Client
    if a.file:
        with open(a.file, encoding="utf-8") as f:
            items = load_batch(f.read())
    else:
        if not a.summary:
            raise ValueError("要给 --summary 或 --file")
        desc = a.description
        if a.description_file:
            with open(a.description_file, encoding="utf-8") as f:
                desc = f.read()
        items = [{"summary": a.summary, "description": desc, "start": a.start, "due": a.due,
                  "assignees": a.assignee, "followers": a.follower, "tasklist": a.tasklist, "subtasks": a.subtask}]
    for it in items:  # 先全部校验，免得建到一半才发现格式错
        task_body(it.get("summary"), a.flow, it.get("description"), it.get("start"), it.get("due"), it.get("assignees"))
        for s in it.get("subtasks") or []:
            task_body(s if isinstance(s, str) else s.get("summary"), a.flow, due=None if isinstance(s, str) else s.get("due"),
                      assignees=it.get("assignees"))
    client = Client()
    return json.dumps([create(client, it, a.flow) for it in items], ensure_ascii=False, indent=1)
