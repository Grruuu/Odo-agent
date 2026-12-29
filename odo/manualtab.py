"""私聊顶部的「Odo 个人说明书」标签（主人 12-01）：会话标签归每个会话，没有全员开关，
所以有人第一次私聊时替这个会话挂一次。挂过的记 meta（manual_tab:<chat_id>），他自己移除了就不再挂回去；
没挂上的隔一天、他再说话时重试。
"""
import logging
import threading

from . import store
from .feishu import client
from .identity import MANUAL_TITLE, MANUAL_URL

RETRY = 24 * 3600
log = logging.getLogger("odo")
_lock = threading.Lock()


def ensure(chat_id, cl=None):
    """返回 off 没配说明书 / done 以前挂过 / wait 刚失败过 / already 顶部已有 / added / failed"""
    if not MANUAL_URL:
        return "off"
    key = f"manual_tab:{chat_id}"
    with _lock:  # 他连发几条，只挂一次
        m = store.get_meta(key) or {}
        if m.get("ok"):
            return "done"
        if m and store.now() - m.get("at", 0) < RETRY:
            return "wait"
        path = f"/im/v1/chats/{chat_id}/chat_tabs"
        try:
            cl = cl or client()
            tabs = cl.request("GET", f"{path}/list_tabs", "看会话标签").get("chat_tabs") or []
            has = any((t.get("tab_content") or {}).get("doc") == MANUAL_URL for t in tabs)
            if not has:
                cl.request("POST", path, "挂说明书标签", json={"chat_tabs": [
                    {"tab_name": MANUAL_TITLE, "tab_type": "doc", "tab_content": {"doc": MANUAL_URL}}]})
        except Exception as e:
            log.warning("挂说明书标签失败 %s: %s", chat_id, e)
            store.set_meta(key, {"ok": False, "at": store.now()})
            return "failed"
        store.set_meta(key, {"ok": True, "at": store.now()})
        return "already" if has else "added"


def ensure_later(chat_id):
    if MANUAL_URL and not (store.get_meta(f"manual_tab:{chat_id}") or {}).get("ok"):
        threading.Thread(target=ensure, args=(chat_id,), daemon=True).start()
