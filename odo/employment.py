"""在不在职。

`who` 的名单除了通讯录，还合了聊过天的人、机器人所在群的成员，离职的人照样搜得到，不核对就会去找已经离职的人。

判断：每天拉一遍的通讯录名单（directory.py，已剔掉离职的）里有他，就算在职；不在名单里的，
问一次飞书通讯录（/contact/v3/users/:id 的 status.is_resigned），结果记一天。问不到（没权限、出错）当作不知道，不拦。

用在两处：
- `who` 搜到离职的人标 resigned、排最后（todos.find_people）；
- 发消息给同事单聊前（send-note / send-card / send-choice）：对方已离职就不发，退出码 6，让它回去跟派活的人说。
"""
import sys
import time

from . import store

TTL = 24 * 3600
KEY = "resigned:"


def _in_directory(open_id):
    try:
        from . import directory
        return open_id in directory.users()
    except Exception:
        return False


def resigned(open_id):
    """True 离职 / False 在职 / None 不知道"""
    if not open_id or not str(open_id).startswith("ou_"):
        return None
    if _in_directory(open_id):
        return False
    hit = store.get_meta(KEY + open_id)
    if hit and time.time() - (hit.get("at") or 0) < TTL:
        return hit.get("val")
    try:
        from .feishu import client
        st = (client().user(open_id) or {}).get("status") or {}
    except Exception:
        return None
    val = bool(st.get("is_resigned") or st.get("is_exited"))
    store.set_meta(KEY + open_id, {"at": time.time(), "val": val})
    return val


def peer(to):
    """单聊的对方 open_id；群聊、主人本人返回 None"""
    if not to:
        return None
    from . import send
    targets = send._targets(to)
    if send._is_owner(targets):
        return None
    for t in targets:
        if str(t).startswith("ou_"):
            return t
    return None


def gate(a):
    """发给同事单聊前：已离职就不发"""
    oid = peer(getattr(a, "to", None))
    if not oid or resigned(oid) is not True:
        return
    u = store.user(oid) or {}
    name = u.get("name") or oid
    store.log_send(receive_id=a.to, receive_id_type=getattr(a, "to_type", None) or "chat_id", msg_type="text",
                   content="", flow=getattr(a, "flow", None), asks=0, error="resigned")
    print(f"没发：{name} 已经离职了（飞书通讯录）。别找他，也别顺着名单换下一个人；回去跟派活的人说他离职了，问这件事现在找谁。"
          f"记一笔 decision add --kind owner，在办里写着等他的也改掉。", file=sys.stderr)
    sys.exit(6)
