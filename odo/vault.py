"""Odo 自己要用的口令，加密存在服务端的库里。

口令不该贴进聊天里，只该由管理员本人在卡片的密码框里填（secretcard.py），
Odo 收到后用 ODO_VAULT_KEY（只在服务端的 odo.env 里）加密存进 meta 表，取数时再解开；
明文不进聊天、卡片、日志、回执，命令行也只能看到「有没有、谁什么时候存的」。

    vault.put("my_token", "…", by="ou_…")   vault.get("my_token")   vault.info("my_token")
"""
import base64
import hashlib
import os

from . import store


class VaultError(RuntimeError):
    pass


def _key():
    k = os.environ.get("ODO_VAULT_KEY") or ""
    if len(k) < 32:
        raise VaultError("没配 ODO_VAULT_KEY（至少 32 位），存不了口令：跑 `python3 -m odo doctor --fix` 自动生成，再重启后台服务；双机模式在服务端的 odo.env 里加")
    return base64.urlsafe_b64encode(hashlib.sha256(k.encode()).digest())


def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(_key())


def _mkey(name):
    return f"vault:{name}"


def put(name, value, by=None, extra=None):
    if not value:
        raise VaultError("口令是空的")
    enc = _fernet().encrypt(value.encode()).decode()
    store.set_meta(_mkey(name), {"enc": enc, "by": by, "at": store.now(), **(extra or {})})


def get(name):
    """没存过、服务器没配钥匙、解不开都回空串，调用方当「还没配」处理"""
    rec = store.get_meta(_mkey(name))
    if not rec or not rec.get("enc"):
        return ""
    try:
        return _fernet().decrypt(rec["enc"].encode()).decode()
    except Exception:
        return ""


def names(prefix):
    """这个前缀下存过的名字（去掉前缀），新存的在前"""
    head = _mkey(prefix)
    rows = store.db().execute("SELECT key FROM meta WHERE substr(key, 1, ?)=?", (len(head), head)).fetchall()
    got = [r[0][len(head):] for r in rows]
    return sorted(got, key=lambda n: info(prefix + n).get("at") or 0, reverse=True)


def info(name):
    """只给「有没有、谁、什么时候」，不给口令"""
    rec = store.get_meta(_mkey(name)) or {}
    return {k: v for k, v in rec.items() if k != "enc"} | {"set": bool(rec.get("enc"))}
