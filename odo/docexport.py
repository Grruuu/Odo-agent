"""以本人身份把飞书在线文档 / 电子表格 / 多维表格导出成文件，下到本机（主人 12-05）。

    python3 -m odo doc-export --user ou_xxx --url https://…/sheets|docx|base|wiki/xxx --reason … --flow … --identity … [--format xlsx|csv|docx|pdf] [--sheet 分页 id] [--title 文档标题] [--out 目录]

knowledge-read 只读得到文字和前几十行，要原表（格式、公式、全部行）就导出：表格默认 xlsx，文档默认 docx。
知识库链接先用应用身份换出底下的文档，换不出时给 --title 按标题搜。
令牌留在服务端：服务以本人身份建导出任务、等飞书做好，再边收边传给本机，不落服务端的盘。他打不开、文档关了导出，就导不出。
xlsx / csv 下到本机后和 drive-file 一样列出每个分页的名字、行列数和表头。
"""
import os

from . import docmedia, drivefile, userauth
from .feishu import FeishuError

FIELDS = ("user", "url", "type", "token", "format", "sheet", "title", "reason", "flow", "identity", "requested_by")
NEED = ("user", "reason", "flow", "identity")


def _argv(body):
    return ["doc-export", "--user", str(body.get("user")), "--url", str(body.get("url") or body.get("token") or "")]


def open_file(body):
    """建导出任务、取流。返回 (查询结果, None) 或 (文件信息, 飞书的响应流)"""
    from . import knowledge
    r = knowledge.doc_export(body["user"], body["reason"], body["flow"], body["identity"], body.get("url"), body.get("type"),
                             body.get("token"), body.get("format"), body.get("sheet"), body.get("title"), body.get("requested_by"))
    if r["status"] != "done":
        return r, None
    item = r["results"]
    if item.get("read_as") == "app":   # 认不出的人、核对过是协作者：导出时用的应用身份，取文件也用它
        from .feishu import client
        return item, knowledge.open_export_file(client().token(), item["token"])
    token = userauth.valid_token(body["user"])
    if not token:
        raise FeishuError("下载导出的文件", msg="本人的授权失效了，重跑一次会发授权卡片")
    return item, knowledge.open_export_file(token, item["token"])


def serve(h, body):
    """服务这边（/hub/doc-export）"""
    if not (body.get("url") or body.get("token")):
        return h._error(400, "要给 url 或 token")
    return docmedia.serve(h, body, opener=open_file, argv_of=_argv, need=NEED, fields=FIELDS)


def fetch(a):
    from .msgimage import FILE_OUT
    out = os.path.expanduser(a.out) if a.out else FILE_OUT
    body = {k: getattr(a, k, None) for k in FIELDS}
    if os.environ.get("ODO_HUB_URL") and os.environ.get("ODO_HUB_TOKEN") and not os.environ.get("ODO_LOCAL"):
        r = docmedia._fetch_hub(body, out, "/hub/doc-export")
    else:
        item, resp = open_file(body)
        try:
            r = item if resp is None else docmedia._save(item, resp.iter_content(docmedia.CHUNK), out)
        finally:
            if resp is not None:
                resp.close()
    if "path" in r and r["path"].lower().endswith(drivefile.SHEET_EXT):
        try:
            r["sheets"] = drivefile.inspect(r["path"])
        except Exception as e:   # 文件照样给，说一句
            r["sheets_error"] = f"表格打不开：{type(e).__name__}"
    return r
