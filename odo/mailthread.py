"""飞书邮箱在原邮件上回复、转发。

整封 EML 带上原信的 In-Reply-To / References 和飞书自己的回信信头，由 usermail 先建草稿再发（见 REPLY_TO），要 MAIL_DRAFT_SCOPES。
这里只拼信、查能不能附原文，不发网络请求以外的东西；发不发由 usermail.send 的确认卡定。
"""
import base64
import html as _html
import re
import uuid
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate

# 飞书自己的信头，值是原信的飞书 message_id，跟 lark-cli mail +reply / +forward 一样。
# 试过：先建草稿再发、并且带这个信头，本人飞书里才归进原来那段；少一样都另起一段（直接发送接口还会丢掉 References）。
REPLY_TO = "X-LMS-Reply-To-Message-Id"
MAX_RAW = 25 * 1024 * 1024       # 飞书 EML 上限 37MB，留出编码和引用的余量
_ADDR = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CID = re.compile(r"""(?i)\bcid:([^"'\s>)]+)""")
_IMG = re.compile(r"(?is)<img\b[^>]*>")
_RE, _FW = re.compile(r"^\s*(re|回复|答复)\s*[:：]", re.I), re.compile(r"^\s*(fwd?|转发)\s*[:：]", re.I)


SIGN_OFF = re.compile(r"^(best( regards)?|kind regards|warm regards|regards|best wishes|cheers|sincerely)[,.!]?$", re.I)


class ThreadError(RuntimeError):
    pass


def _angle(mid):
    mid = (mid or "").strip().strip("<>").strip()
    return f"<{mid}>" if mid and not re.search(r"\s", mid) else ""


def subject(orig, mode):
    s = re.sub(r"\s+", " ", orig or "").strip()
    if mode == "forward":
        return s if _FW.match(s) else f"Fwd: {s}"
    return s if _RE.match(s) else f"Re: {s}"


def addresses(text):
    """正文里出现的邮箱地址；图片的 cid（xxx@…）不算"""
    return {a.lower().rstrip(".") for a in _ADDR.findall(_CID.sub(" ", text or ""))}


def others(m, html, plain, known):
    """附原文会让收件人看到的其他人：原信收发件人加正文里（含更早的引用）出现的地址，去掉本人和收件人"""
    out = addresses(html) | addresses(plain)
    for k in ("head_from", "to", "cc", "bcc", "reply_to"):
        v = m.get(k)
        for a in v if isinstance(v, list) else [v] if v else []:
            a = a.get("mail_address") if isinstance(a, dict) else a
            if a:
                out |= addresses(a)
    return sorted(out - {k.lower() for k in known})


def cids(html):
    return {c.strip("<>") for c in _CID.findall(html or "")}


def drop_images(html, have):
    """引用里取不到的内嵌图去掉，免得对方看到一排裂图"""
    def one(m):
        c = _CID.search(m.group(0))
        return "" if c and c.group(1).strip("<>") not in have else m.group(0)
    return _IMG.sub(one, html or "")


def _body_only(html):
    html = re.sub(r"(?is)<(script|head|title)\b.*?</\1>", "", html or "")
    return re.sub(r"(?i)</?(html|body|!doctype)[^>]*>|<!doctype[^>]*>", "", html)


def _who(a):
    if not a:
        return ""
    return f"{a.get('name')} <{a.get('mail_address')}>" if a.get("name") else (a.get("mail_address") or "")


def quote(m, when, html, plain, mode):
    """原信这一块：(HTML, 纯文本)。用飞书和 Gmail 都认得的引用类名，两边都能折叠"""
    rows = [("From", _who(m.get("head_from"))), ("Date", when), ("Subject", m.get("subject") or ""),
            ("To", ", ".join(_who(a) for a in m.get("to") or [])), ("Cc", ", ".join(_who(a) for a in m.get("cc") or []))]
    rows = [(k, v) for k, v in rows if v]
    title = "---------- Forwarded message ----------" if mode == "forward" else ""
    head = "".join(f'<div class="history-quote-line quote-head-meta-line">{k}: {_html.escape(v)}</div>' for k, v in rows)
    h = (f'<div class="history-quote-wrapper gmail_quote" id="lark-mail-quote-{uuid.uuid4().hex[:12]}">'
         + (f"<div>{title}</div>" if title else "")
         + '<div class="history-quote-meta-wrapper adit-html-block__attr history-quote-gap-tag" style="padding:12px;background:rgb(245,246,247);'
           f'color:rgb(31,35,41);border-radius:4px;margin-top:24px;margin-bottom:12px">{head}</div>'
         + (_body_only(html) or "<div>" + _html.escape(plain or "").replace("\n", "<br>") + "</div>") + "</div>")
    lines = "\n".join(([title] if title else []) + [f"{k}: {v}" for k, v in rows]) + "\n\n" + (plain or "")
    return h, "\n".join("> " + x for x in lines.replace("\r", "").split("\n"))


def _address(a):
    user, _, domain = a["mail_address"].rpartition("@")
    return Address(display_name=re.sub(r"[\r\n]+", " ", a.get("name") or ""), username=user, domain=domain)


def _parents(orig):
    """接在哪封后面的三个信头，原样写成字节：交给 EmailMessage 的话，超过 77 个字符的编号（Outlook 的常见）会被编码成 =?utf-8?…，谁都认不出来"""
    parent = _angle(orig.get("smtp_message_id"))
    if not parent or not parent.isascii():
        raise ThreadError("原信的邮件编号不能用，接不上原往来")
    refs = [r for r in (_angle(x) for x in re.split(r"[\s,]+", (orig.get("references") or "").replace("><", "> <"))) if r and r != parent and r.isascii()]
    out = [f"In-Reply-To: {parent}", "References: " + "\r\n ".join([*refs[-20:], parent])]
    if re.fullmatch(r"[A-Za-z0-9_+/=.-]{1,300}", str(orig.get("message_id") or "")):
        out.insert(1, f"{REPLY_TO}: {orig['message_id']}")
    return ("\r\n".join(out) + "\r\n").encode()


def eml(sender, to, cc, bcc, subj, html, plain, inline=(), files=(), orig=None):
    """拼成一封 EML，返回 (字节, Message-ID)。inline / files：{filename, data, mime, cid}"""
    msg = EmailMessage(policy=SMTP)
    msg["From"] = _address(sender)
    msg["To"] = [_address(a) for a in to]
    if cc:
        msg["Cc"] = [_address(a) for a in cc]
    if bcc:
        msg["Bcc"] = [_address(a) for a in bcc]
    msg["Subject"] = re.sub(r"\s+", " ", subj).strip()
    msg["Date"] = formatdate(localtime=False)
    mid = f"<{uuid.uuid4().hex}@{sender['mail_address'].rpartition('@')[2]}>"
    msg["Message-ID"] = mid
    head = _parents(orig) if orig else b""
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    page = msg.get_payload()[1]
    for f in inline:
        main, _, sub = (f.get("mime") or "application/octet-stream").partition("/")
        page.add_related(f["data"], maintype=main, subtype=sub, cid=f"<{f['cid']}>", filename=f["filename"], disposition="inline")
    for f in files:
        main, _, sub = (f.get("mime") or "application/octet-stream").partition("/")
        msg.add_attachment(f["data"], maintype=main, subtype=sub, filename=f["filename"])
    raw = head + msg.as_bytes()
    if len(raw) > MAX_RAW:
        raise ThreadError(f"这封连原文和附件 {len(raw) // 1024 // 1024} MB，超过 {MAX_RAW // 1024 // 1024} MB，减掉附件或请本人自己发")
    return raw, mid


def encode(raw):
    return base64.urlsafe_b64encode(raw).decode()


def redate(raw64):
    """本人点确认可能隔了几个小时：发之前把信头的日期换成现在"""
    raw = base64.urlsafe_b64decode(raw64)
    head, sep, body = raw.partition(b"\r\n\r\n")
    head = re.sub(rb"(?m)^Date: [^\r\n]*", b"Date: " + formatdate(localtime=False).encode(), head, count=1)
    return encode(head + sep + body)


def strip_sign_off(body):
    """去掉正文末尾自带的落款（Best regards 往下几行）；后面跟着 P.S. 的不动"""
    lines = body.rstrip().splitlines()
    for i in range(len(lines) - 1, max(-1, len(lines) - 6), -1):  # 落款下面最多几行署名，再多就是正文（P.S. 之类），不动
        if SIGN_OFF.match(lines[i].strip()):
            if not any(re.match(r"p\.?s\b", x.strip(), re.I) for x in lines[i + 1:]):
                lines = lines[:i]
            break
    return "\n".join(lines).rstrip()


def to_html(body):
    """纯文本正文排成 HTML：空行分段、单个换行留着、网址变成链接"""
    paras = [_html.escape(p, quote=False) for p in re.split(r"\n\s*\n", body.strip())]
    return "".join("<p>" + re.sub(r"https?://[^\s<]+", lambda m: f'<a href="{m[0]}">{m[0]}</a>', p).replace("\n", "<br>") + "</p>" for p in paras)
