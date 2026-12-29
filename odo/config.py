import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("ODO_DATA_DIR") or os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "odo.db")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

BASE = "https://open.feishu.cn/open-apis"
FEISHU_DOMAIN = (os.environ.get("ODO_FEISHU_DOMAIN") or "https://feishu.cn").rstrip("/")   # 拼文档、表格链接用；想要带自己企业域名的链接就填上


def env(name, required=True):
    v = os.environ.get(name)
    if required and not v:
        raise RuntimeError(f"缺少环境变量 {name}")
    return v

# OAuth 回调地址的对外前缀。同事电脑要能打开；先用本机地址做通，托管后改成服务器地址。
# 不是 127.0.0.1 / localhost 时，serve 会另开一个对外端口，只提供 /oauth/callback。
PUBLIC_BASE = (os.environ.get("ODO_PUBLIC_BASE") or "http://127.0.0.1:8765").rstrip("/")
REDIRECT_URI = PUBLIC_BASE + "/oauth/callback"

# 同事 OAuth 回调地址搬回 odo-hub：
# 配成同事电脑能打开且在飞书开放平台登记过的回调地址（如 http://odo.example.com:18180/odo-oauth/callback），
# 同事的授权卡片就直接走 odo-hub 自己的回调和 user_tokens，不再依赖 CRM 的 ODO_EXTRA_SCOPES；
# 之前已在 CRM 授权过、还没在 odo-hub 重新点的同事，仍自动兜底读 CRM 中转，无感过渡。
OAUTH_REDIRECT_URI = (os.environ.get("ODO_OAUTH_REDIRECT_URI") or "").strip()

# 同事的用户授权走 CRM（服务端）中转（主人 11-24）：本机回调只有本机能完成，同事点开是 127.0.0.1 打不开。
# 配了这个地址，以同事身份调用时先去 CRM 取他在那边授权过的令牌，没授权就把 CRM 的授权链接发给他（回调在服务端上）。
# 例：http://odo.example.com:18180/api/odo-auth/relay 。本机主人（FEISHU_OWNER_OPEN_ID）仍走本机授权。
AUTH_RELAY = (os.environ.get("ODO_AUTH_RELAY") or "").rstrip("/")

# 以用户身份查消息要申请的权限（需先在开放平台开通对应的用户身份权限）
USER_SCOPES = os.environ.get("ODO_USER_SCOPES") or " ".join([
    "offline_access",
    "search:message",
    "im:message:readonly",
    "im:message.p2p_msg:get_as_user",
    "im:message.group_msg:get_as_user",
])

# 以用户身份写多维表格要申请的权限（读记录、读字段、改记录）。和查消息的分开申请：授权页的 scope 里
# 只要有一个应用还没开通的权限，飞书就报 20027，合在一起会连累查消息的授权。飞书的用户授权是累积的，
# 后一次换到的令牌也带着之前授过的权限，所以分开申请不会互相覆盖。开不出细粒度权限时可设
# ODO_BITABLE_SCOPES="offline_access bitable:app"。
# 以用户身份找资料（knowledge.py，仿飞书「相关知识」，主人 11-24 开通并发版）：搜云文档 / 知识库、读文档、读表格。
# 同样单独申请，理由同上。
DOCS_SCOPES = os.environ.get("ODO_DOCS_SCOPES") or " ".join([
    "offline_access",
    "search:docs:read",
    "docx:document:readonly",
    "sheets:spreadsheet:read",
    "sheets:spreadsheet",       # 以本人身份改电子表格（usersheet.py，开发需求 #9；主人 11-27 开通）。要和 CRM ODO_DOCS_SCOPE 一致
    "wiki:node:retrieve",
    "drive:file:download",      # 以本人身份下载云盘里的原文件（drivefile.py）
    "docs:document:export",     # 以本人身份把在线文档 / 表格 / 多维表导出成 xlsx、docx、pdf（docexport.py，主人 12-05；开放平台已开通 user + tenant）
])
# 只查不改（搜文档、读文档 / 表格）要的那几项：判断「够不够查」只看这份。
# 11-27 DOCS_SCOPES 加了改表的 sheets:spreadsheet，
# 判断时连它一起要，之前授权过的人只是搜个文档也要再点一次授权——这是我们强加的。申请时仍按整份 DOCS_SCOPES，一次授权读写都有。
# 下载云盘原文件（drive:file:download，12-03）同理：只在 drive-file 时判断，不让搜文档、读表的人为它再点授权。
DRIVE_FILE_SCOPES = "offline_access drive:file:download"
# 导出在线文档（docs:document:export，12-05）同理：只在 doc-export 时判断。
DOC_EXPORT_SCOPES = "offline_access docs:document:export"
DOCS_READ_SCOPES = " ".join(x for x in DOCS_SCOPES.split() if x not in ("sheets:spreadsheet", "drive:file:download", "docs:document:export"))

# 本人飞书邮箱（usermail.py，开发需求 #6；主人 11-26 开了全部邮箱权限）：读和发分两份按需申请，理由同上；
# 同事经 CRM 中转时要和 CRM 的 ODO_EXTRA_SCOPES.mail / mail_send 一致。改邮件状态、收信规则、邮箱联系人没用上。
MAIL_SCOPES = os.environ.get("ODO_MAIL_SCOPES") or " ".join([
    "offline_access",
    "mail:user_mailbox:readonly",
    "mail:user_mailbox.message:readonly",
    "mail:user_mailbox.message.subject:read",
    "mail:user_mailbox.message.address:read",
    "mail:user_mailbox.message.body:read",
    "mail:user_mailbox.folder:read",
])
# 看日程、订会议、换会议室（meetings.py，主人 12-01）。开放平台开通并发版之后才能放进授权链接，
# 没开通就放，飞书报 20027，所有人的授权都失败，所以默认关：开通后在服务端的 odo.env 设 ODO_CALENDAR=1。
CALENDAR_ON = os.environ.get("ODO_CALENDAR") == "1"
CALENDAR_SCOPES = "offline_access calendar:calendar.free_busy:read calendar:calendar.event:read calendar:calendar.event:create calendar:calendar.event:update"
# 删日程：开放平台开通 calendar:calendar.event:delete（用户身份）并发版后，在服务端的 odo.env 设 ODO_CALENDAR_DELETE=1；
# 没开通就放进授权链接，同样 20027 连累所有人。单独一组，不并进 CALENDAR_SCOPES：订会、看日程不因为缺它再要一次授权
CALENDAR_DELETE_ON = CALENDAR_ON and os.environ.get("ODO_CALENDAR_DELETE") == "1"
CALENDAR_DELETE_SCOPES = "calendar:calendar.event:delete"

# 第二批用户权限（deploy/feishu/scopes-L2.json）：在原信上回复、复制整张表、表格的通用口子。
# 开放平台开通并发版之后才能放进授权链接，没开通就放，飞书报 20027，所有人的授权都失败，所以默认关：
# 导入 scopes-L2.json、发版以后，在服务端的凭证文件里设 ODO_SCOPES_L2=1。
L2_ON = os.environ.get("ODO_SCOPES_L2") == "1"
L2_OFF_MSG = "这件事要的飞书权限还没开通：主人在开放平台导入 deploy/feishu/scopes-L2.json 并发版，再在服务端设 ODO_SCOPES_L2=1"
# 在原邮件上回复、转发要先建草稿再发（直接发送接口会另起一段往来）。只在这时判断够不够，发新信、看邮件的人不为它再点授权
MAIL_DRAFT_SCOPES = "offline_access mail:user_mailbox.message:modify"
# 以本人身份复制整张电子表格（sheetcopy.py）
SHEET_COPY_SCOPES = "offline_access docs:document:copy drive:drive.metadata:readonly sheets:spreadsheet"
# 通用口子（larkrun.py）：以本人身份改多维表的列、视图、子表、仪表盘、表单，新建和复制多维表，写电子表格
# （飞书新的表格接口只认 write_only 这一项，早就授过的 sheets:spreadsheet 不顶用）
LARK_SCOPES = "offline_access sheets:spreadsheet:write_only sheets:spreadsheet:create " + " ".join(f"base:{x}" for x in (
    "app:read", "app:create", "app:copy", "field:create", "field:update", "field:delete", "view:read", "view:write_only", "table:create", "table:update", "table:delete",
    "dashboard:read", "dashboard:create", "dashboard:update", "dashboard:delete", "form:read", "form:create", "form:update", "form:delete"))

MAIL_SEND_SCOPES = os.environ.get("ODO_MAIL_SEND_SCOPES") or "offline_access mail:user_mailbox.message:send"

BITABLE_SCOPES = os.environ.get("ODO_BITABLE_SCOPES") or " ".join([
    "offline_access",
    "base:record:read",
    "base:field:read",
    "base:record:update",
])
# 往多维表加行、按条件查行、列子表。
# 只在用到的事上判断够不够，已授权的人改表照旧不用重点；申请时并进 FULL_SCOPES 一次要全。要和 CRM ODO_EXTRA_SCOPES.bitable_rw 一致
BITABLE_RW_SCOPES = os.environ.get("ODO_BITABLE_RW_SCOPES") or "offline_access base:record:retrieve base:record:create base:table:read"
# 以本人身份删多维表格行（userbitable.user_bitable_delete）。要并进 FULL_SCOPES：
# 授权卡不申请它，对方点完授权还是缺、又收到同一张卡。
BITABLE_DELETE_SCOPES = os.environ.get("ODO_BITABLE_DELETE_SCOPES") or "offline_access base:record:delete"
# 以本人身份在多维表格里建自动化（userworkflow.py）。
# 开放平台开通并发版之后才能放进授权链接，没开通就放，飞书报 20027，所有人的授权都失败，所以默认关：
# 开通后在服务端的 odo.env 设 ODO_BASE_WORKFLOW=1。
BASE_WORKFLOW_ON = os.environ.get("ODO_BASE_WORKFLOW") == "1"
WORKFLOW_SCOPES = "offline_access base:workflow:read base:workflow:create base:workflow:update"

# 授权卡片一次要全的权限（userauth.send_auth_card 统一按这份申请）：判断「够不够」只看这件事真要的那几项，
# 真要发卡就一次申请全部，以后别的功能不用再点第二次。新功能要用新的用户权限时加进来；
# 没在开放平台开通的权限放进来，飞书会报 20027，所有人的授权都失败——先开通再加。
FULL_SCOPES = " ".join(sorted(set(" ".join([
    USER_SCOPES, BITABLE_SCOPES, BITABLE_RW_SCOPES, BITABLE_DELETE_SCOPES, DOCS_SCOPES, MAIL_SCOPES, MAIL_SEND_SCOPES,
    *([CALENDAR_SCOPES] if CALENDAR_ON else []), *([CALENDAR_DELETE_SCOPES] if CALENDAR_DELETE_ON else []), *([WORKFLOW_SCOPES] if BASE_WORKFLOW_ON else []),
    *([MAIL_DRAFT_SCOPES, SHEET_COPY_SCOPES, LARK_SCOPES] if L2_ON else [])]).split())))
EXTRA = ["mail", "mail_send", "bitable_rw"]
