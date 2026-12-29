"""改群名、换群头像：应用身份调飞书，不用本人授权；改完读回群信息核对，同步本地库里的群名。"""
from . import store
from .feishu import client

MAX_LEN = 60  # 飞书群名上限 60 字


def rename(chat_id, name, flow):
    name = (name or "").strip()
    if not chat_id.startswith("oc_"):
        raise ValueError("chat_id 要是 oc_ 开头的群")
    if not name or len(name) > MAX_LEN:
        raise ValueError(f"群名要 1–{MAX_LEN} 个字")
    c = client()
    old = (c.chat_info(chat_id) or {}).get("name")
    c.rename_chat(chat_id, name)
    now = (c.chat_info(chat_id) or {}).get("name")
    try:
        store.update_chat(chat_id, name=now)
    except Exception:
        pass  # 本地库没这个群不影响改名
    return {"chat_id": chat_id, "old": old, "name": now, "ok": now == name, "flow": flow}


def set_avatar(chat_id, path, flow):
    """换群头像：飞书按圆形显示，图要方的；换完读回看地址变没变"""
    if not chat_id.startswith("oc_"):
        raise ValueError("chat_id 要是 oc_ 开头的群")
    c = client()
    old = (c.chat_info(chat_id) or {}).get("avatar")
    c.set_chat_avatar(chat_id, c.upload_image(path, "avatar"))
    now = (c.chat_info(chat_id) or {}).get("avatar")
    try:
        store.update_chat(chat_id, **({"avatar": now} if now else {}))  # 平台不等一小时一次的群信息刷新
    except Exception:
        pass
    return {"chat_id": chat_id, "old": old, "avatar": now, "ok": bool(now) and now != old, "flow": flow}
