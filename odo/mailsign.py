"""飞书邮箱的签名：第一次带签名发信前，先发一封测试信给他自己看，他点了「可以」才往外带。

- 签名里常有 SVG 图标，飞书只收 jpg / png / gif / webp，不处理的话点了确认才整封被拒（code 1236021）。这里先把 SVG 转成 PNG，转不了的去掉。
- 测试信只发给本人自己的主地址；不改他飞书里的签名设置。
- 记在 meta 的 mail_sign:<open_id>：ok 是他看过说可以的签名名字；none 是他说不带。按名字记，换一份签名要重新看一次。
"""
import base64
import logging
import re
import time

from . import identity as _identity, store

log = logging.getLogger("odo")

INLINE_OK = ("image/png", "image/jpeg", "image/gif", "image/webp")    # 飞书收的内嵌图格式
YES, WRONG, NONE = "可以，以后都带", "有地方不对", "不带签名"
FLOW = "odo.mail_signature"
SUBJECT = "签名测试"
ASK_GAP = 24 * 3600              # 测试信发了还没点，一天内不再发第二封
MAX_SVG = 512 * 1024
_IMG = re.compile(r"(?is)<img\b[^>]*>")
# 会去读别的文件、别的网址的 SVG 不转
_OUTSIDE = re.compile(r"""(?is)<!ENTITY|<image\b|<foreignObject\b|@import|href\s*=\s*["']?\s*(?!["'#\s])|url\(\s*["']?\s*(?!["'#\s])""")


# ---------------- 图片 ----------------
def kind(data):
    """看内容认格式，不信文件名：飞书也是按内容查的"""
    d = data or b""
    if d[:4] == b"\x89PNG":
        return "image/png"
    if d[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if d[:4] == b"GIF8":
        return "image/gif"
    if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
        return "image/webp"
    if re.search(rb"(?i)<svg[\s>]", d[:2048]):
        return "image/svg+xml"
    return ""


def _size(svg):
    """SVG 自己写的宽高，没写用 viewBox，都没有当 24"""
    head = re.search(r"(?is)<svg\b[^>]*>", svg)
    head = head.group(0) if head else ""
    side = [re.search(rf"""(?i)\s{k}\s*=\s*["']?\s*([\d.]+)(?:px)?\s*["'\s>]""", head) for k in ("width", "height")]
    if not all(side):
        side = None
        box = re.search(r"""(?i)viewBox\s*=\s*["']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)""", head)
        w, h = (float(box.group(1)), float(box.group(2))) if box else (24.0, 24.0)
    else:
        w, h = (float(x.group(1)) for x in side)
    return (w, h) if 0 < w <= 4000 and 0 < h <= 4000 else (24.0, 24.0)


def to_png(data):
    """SVG 转 PNG：(字节, 原来的宽)。转不了返回 None，由调用方去掉这张图"""
    try:
        svg = data.decode("utf-8-sig")
        if len(data) > MAX_SVG or _OUTSIDE.search(svg):
            return None
        import resvg_py
        w, h = _size(svg)
        k = max(1.0, 128 / max(w, h))        # 小图标放大了再转，高分屏上不糊
        out = bytes(resvg_py.svg_to_bytes(svg_string=svg, width=round(w * k) or 1, height=round(h * k) or 1, skip_system_fonts=True))
        return (out, round(w) or 1) if kind(out) == "image/png" else None
    except Exception as e:                   # 库没装、SVG 写坏了：当转不了，不耽误发信
        log.warning("SVG 没转成 PNG：%s", type(e).__name__)
        return None


def fit(images, render=False):
    """只留飞书收的图；转过的记下原来多宽（wide）。render：SVG 转 PNG（只转本人签名里的，别人来信里的直接去掉）"""
    out = []
    for i in images:
        k = kind(i["data"])
        if k in INLINE_OK:
            out.append({**i, "mime": k})
        elif k == "image/svg+xml" and render:
            png = to_png(i["data"])
            if png:
                name = re.sub(r"(?i)\.svgz?$", "", i["filename"] or "image") + ".png"
                out.append({**i, "data": png[0], "mime": "image/png", "filename": name, "wide": png[1]})
    return out


def pin(html, images):
    """转过的图比原来大，没写宽度的补上原来的宽，免得一个小图标撑满整行"""
    wide = {i["cid"]: i["wide"] for i in images if i.get("wide")}
    def one(m):
        t = m.group(0)
        cid = next((c for c in wide if f"cid:{c}" in t), None)
        return t if cid is None or re.search(r"(?i)[\s;\"']width\s*[=:]", t) else f'<img width="{wide[cid]}"' + t[4:]
    return _IMG.sub(one, html or "")


# ---------------- 本人看过没有 ----------------
def _key(open_id):
    return f"mail_sign:{open_id}"


def state(open_id):
    return store.get_meta(_key(open_id)) or {}


def ready(open_id, name):
    """这份签名他看过、说可以了"""
    return name in (state(open_id).get("ok") or [])


def declined(open_id):
    return bool(state(open_id).get("none"))


def _save(open_id, **kw):
    store.set_meta(_key(open_id), {**state(open_id), **kw, "at": int(time.time())})


def accept(open_id, name):
    ok = state(open_id).get("ok") or []
    _save(open_id, ok=[*[x for x in ok if x != name], name], none=False, testing=None)


def decline(open_id):
    _save(open_id, none=True, testing=None)


def ask(open_id, name):
    """还没看过时给 Codex 看的说明；可以带了返回 None"""
    if ready(open_id, name):
        return None
    t = state(open_id).get("testing") or {}
    if t.get("name") == name and t.get("status") == "wrong":
        return f"他看过测试信，说签名「{name}」有地方不对。先问清哪里不对，改好了再发一封测试信（usermail signature-test）；他说不带就 usermail signature --off"
    if t.get("name") == name and time.time() - (t.get("at") or 0) < ASK_GAP:
        return f"签名「{name}」的测试信发给他了，等他在卡上点。点了「{YES}」再出这封的确认卡，别催、别重发"
    return (f"他的飞书邮箱里有签名「{name}」，还没测过。先问他一句要不要带上：要就跑 usermail signature-test，会发一封测试信到他自己邮箱，"
            "他看过点了可以，再回来出这封的确认卡；不要就跑 usermail signature --off，再出卡")


# ---------------- 测试信 ----------------
def letter(email, page, images):
    """发给他自己的测试信（直接发送接口的格式，不用「修改邮件」授权）"""
    return {"subject": SUBJECT, "to": [{"mail_address": email}], "body_html": page, "dedupe_key": f"sign-{int(time.time())}",
            "attachments": [{"filename": i["filename"], "body": base64.urlsafe_b64encode(i["data"]).decode().rstrip("="), "is_inline": True, "cid": i["cid"]}
                            for i in images if i["cid"]]}


def send_test(open_id, email, name, page, images, post, reply_to=None, identity=None, again=False):
    """发测试信，再发一张卡问他行不行。post(payload) 真发，出错由它抛"""
    from .choices import send_choice_card
    t = state(open_id).get("testing") or {}
    if not again and t.get("name") == name and t.get("status") == "waiting" and time.time() - (t.get("at") or 0) < ASK_GAP:
        return {"status": "duplicate", "card_message_id": t.get("card"), "message": "测试信发过了，等他在卡上点，不再发第二封"}
    post(letter(email, page, images))
    card = send_choice_card(open_id, "你的邮件签名这样可以不～", [f"测试信发到你自己的邮箱 **{email}** 了，主题「{SUBJECT}」\n**签名**：{name}"],
                            [{"label": YES, "type": "primary"}, WRONG, NONE], identity=identity or _identity.FOOT, flow=FLOW, to_type="open_id",
                            allowed=[open_id], reply_to=reply_to, tag=("待确认", "blue"))
    mid = card["message_id"]
    store.set_meta(f"mail_sign_card:{mid}", {"open_id": open_id, "name": name, "status": "waiting"})
    _save(open_id, testing={"name": name, "status": "waiting", "card": mid, "at": int(time.time())})
    return {"status": "waiting_confirm", "card_message_id": mid, "message": "测试信发到他自己邮箱了，也发了卡问他行不行；他点了会转给你接着办，别再问一遍"}


def on_choice(message_id):
    """他在卡上点了（choices._after_chosen 调）。只认本人点的"""
    from .choices import card_result, get_choice
    key = f"mail_sign_card:{message_id}"
    rec = store.get_meta(key)
    if not rec or rec.get("status") != "waiting":
        return
    oid, name = rec["open_id"], rec["name"]
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != oid:
        return
    label = c["label"]
    store.set_meta(key, {**rec, "status": "done", "label": label})
    if label == YES:
        accept(oid, name)
        tag, line = ("用这个签名", "green"), "以后替你发的邮件都带这个签名"
        todo = f"他看过测试信，签名「{name}」可以。之前等签名的信现在接着出确认卡；没有在等的就不用做什么。卡上已经告诉他了，别再单独说一遍"
    elif label == NONE:
        decline(oid)
        tag, line = ("不带签名", "grey"), "以后替你发的邮件不带签名"
        todo = "他说不带签名，已经记下。之前等签名的信现在接着出确认卡，不带签名；没有在等的就不用做什么。卡上已经告诉他了，别再单独说一遍"
    else:
        _save(oid, testing={"name": name, "status": "wrong", "card": message_id, "at": int(time.time())})
        tag, line = ("要改", "orange"), "先不带这个签名往外发"
        todo = f"他看过测试信，说签名「{name}」有地方不对。问他哪里不对：是他飞书里的签名要改，改完再跑一次 usermail signature-test --again；是图标或排版发出去变了样，登记开发需求。没弄好之前别发他的信"
    card_result(message_id, FLOW, tag, [line], title="你的邮件签名")
    try:
        from . import todos
        who = (store.user(oid) or {}).get("name") or oid
        todos.handoff(who, f"邮件签名：{label}", todo, to=oid)
    except Exception:
        log.exception("签名确认后转交失败 %s", message_id)
