"""飞书开放平台的最小客户端（tenant_access_token，requests 实现）。"""
import os
import json
import re
import threading
import time
import warnings

warnings.filterwarnings("ignore", module="urllib3")
import requests  # noqa: E402

from .config import BASE, env


class FeishuError(RuntimeError):
    def __init__(self, step, code=None, msg=None):
        super().__init__(f"{step}: code={code} msg={msg}")
        self.step, self.code, self.msg = step, code, msg


_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+\S")
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_DOUBLE_MARK = re.compile(r"^(\s*)[-*+•·][ \t]+(?=\d{1,3}[.)][ \t]+\S)")


def plain_numbers(md):
    """「- 1. 甲」只留编号「1. 甲」：圆点和编号叠着写，飞书会拆成一个空圆点、下面再套一层编号。代码块里的不动。"""
    out, fence = [], False
    for line in (md or "").split("\n"):
        if _FENCE.match(line):
            fence = not fence
        out.append(line if fence else _DOUBLE_MARK.sub(r"\1", line))
    return "\n".join(out)


def split_lists(md):
    """卡片 markdown 里，列表项下一行不是列表、又没空行，飞书会把它接到上一条末尾：
    「…单号已回填\\n**澳洲**」显示成「…单号已回填澳洲」。中间补一个空行就各归各，显示出来也不多空一行。
    缩进的接续行一样会被接上去，去掉缩进另起一行。代码块里的不动。"""
    out, in_list, fence = [], False, False
    for line in (md or "").split("\n"):
        if _FENCE.match(line):
            fence = not fence
            if fence:
                in_list = False
        elif not fence:
            if _LIST_ITEM.match(line):
                in_list = True
            elif not line.strip():
                in_list = False
            elif in_list:
                out.append("")
                line, in_list = line.lstrip(), False
        out.append(line)
    return "\n".join(out)


def fix_card(card):
    """整张卡片里每个 markdown 元素都过一遍 plain_numbers、split_lists（折叠栏、分栏、表单里的也算），不改传进来的那份"""
    if isinstance(card, list):
        return [fix_card(x) for x in card]
    if not isinstance(card, dict):
        return card
    out = {k: fix_card(v) for k, v in card.items()}
    if out.get("tag") == "markdown" and isinstance(out.get("content"), str):
        out["content"] = split_lists(plain_numbers(out["content"]))
    return out


def _card_content(content):
    """发给飞书的卡片 JSON 字符串；读不懂的（卡片模板以外的写法）原样发"""
    try:
        card = json.loads(content) if isinstance(content, str) else content
    except ValueError:
        return content
    fixed = fix_card(card)
    return content if isinstance(content, str) and fixed == card else json.dumps(fixed, ensure_ascii=False)


def _msg_content(msg_type, content):
    if msg_type == "interactive":
        return _card_content(content)
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


class Client:
    def __init__(self, app_id=None, app_secret=None):
        self.app_id = app_id or env("FEISHU_APP_ID")
        self._secret = app_secret or env("FEISHU_APP_SECRET")
        self._token = None
        self._expire = 0
        self._lock = threading.Lock()
        self.session = requests.Session()

    # ---- 基础 ----
    def token(self):
        with self._lock:
            if self._token and time.time() < self._expire - 120:
                return self._token
            r = self.session.post(f"{BASE}/auth/v3/tenant_access_token/internal",
                                  json={"app_id": self.app_id, "app_secret": self._secret}, timeout=15)
            data = r.json()
            if data.get("code") != 0:
                raise FeishuError("获取 tenant_access_token", data.get("code"), data.get("msg"))
            self._token = data["tenant_access_token"]
            self._expire = time.time() + int(data.get("expire", 7200))
            return self._token

    def headers(self):
        return {"Authorization": f"Bearer {self.token()}"}

    def request(self, method, path, step, raw=False, **kw):
        kw.setdefault("timeout", 20)
        headers = {**self.headers(), **(kw.pop("headers", None) or {})}
        r = self.session.request(method, f"{BASE}{path}", headers=headers, **kw)
        if raw:
            if r.status_code not in (200, 206):   # 206：带 Range 分段取的
                raise FeishuError(step, r.status_code, r.text[:200])
            return r
        try:
            data = r.json()
        except ValueError:
            raise FeishuError(step, r.status_code, r.text[:200])
        if data.get("code") != 0:
            raise FeishuError(step, data.get("code"), data.get("msg"))
        return data.get("data") or {}

    def get(self, path, step, **params):
        return self.request("GET", path, step, params=params)

    # ---- 消息 ----
    def iter_messages(self, chat_id, start_time=None):
        """按时间正序遍历会话消息。卡片取原始 JSON（user_card_content）。"""
        params = {"container_id_type": "chat", "container_id": chat_id,
                  "sort_type": "ByCreateTimeAsc", "page_size": 50,
                  "card_msg_content_type": "user_card_content"}
        if start_time:
            params["start_time"] = str(int(start_time))
        while True:
            data = self.get("/im/v1/messages", "读取会话消息", **params)
            for item in data.get("items") or []:
                yield item
            if not data.get("has_more"):
                return
            params["page_token"] = data["page_token"]

    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        body = {"receive_id": receive_id, "msg_type": msg_type,
                "content": _msg_content(msg_type, content)}
        if uuid:
            body["uuid"] = uuid
        return self.request("POST", "/im/v1/messages", "发送消息",
                            params={"receive_id_type": receive_id_type}, json=body)

    def iter_thread(self, thread_id):
        """从新到旧遍历一个话题里的消息。按会话列的不返回话题里的回复；飞书这里不支持给起始时间，调用方自己停。"""
        params = {"container_id_type": "thread", "container_id": thread_id,
                  "sort_type": "ByCreateTimeDesc", "page_size": 50, "card_msg_content_type": "user_card_content"}
        while True:
            data = self.get("/im/v1/messages", "读取话题消息", **params)
            for item in data.get("items") or []:
                yield item
            if not data.get("has_more"):
                return
            params["page_token"] = data["page_token"]

    def reply_message(self, message_id, msg_type, content, uuid=None, in_thread=False):
        """引用回复某条消息。in_thread：回在那条的话题里，那条还不是话题就地开一个（飞书文档：那条已经是话题的，不带也默认进话题）"""
        body = {"msg_type": msg_type,
                "content": _msg_content(msg_type, content)}
        if uuid:
            body["uuid"] = uuid
        if in_thread:
            body["reply_in_thread"] = True
        return self.request("POST", f"/im/v1/messages/{message_id}/reply", "引用回复", json=body)

    def update_card(self, message_id, content, mirror=True):
        """改机器人自己发出的卡片（14 天内）。schema 2.0 卡片都是共享卡片，所有人看到的一起变。
        这张卡「再发过一遍」（choices.card_again）的，原卡和副本一起改（mirror=False 只改这一张）"""
        body = {"content": _card_content(content)}
        r = self.request("PATCH", f"/im/v1/messages/{message_id}", "编辑卡片", json=body)
        if mirror:
            try:
                from .choices import linked
                others = linked(message_id)
            except Exception:
                others = []
            for m in others:
                try:
                    self.request("PATCH", f"/im/v1/messages/{m}", "编辑卡片", json=body)
                except Exception:
                    pass   # 副本超期或被撤，原卡改成了就行
        return r

    def edit_message(self, message_id, msg_type, content):
        """编辑机器人自己发的普通消息（text / post，24 小时内、最多 20 次），对方看到「已编辑」"""
        return self.request("PUT", f"/im/v1/messages/{message_id}", "编辑消息",
                            json={"msg_type": msg_type,
                                  "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)})

    def recall_message(self, message_id):
        """撤回机器人自己发的消息"""
        return self.request("DELETE", f"/im/v1/messages/{message_id}", "撤回消息")

    def get_message(self, message_id):
        items = self.get(f"/im/v1/messages/{message_id}", "读取消息").get("items") or []
        return items[0] if items else {}

    def message_items(self, message_id):
        """一条消息；合并转发会带上里面的每一条（upper_message_id 指向上一层），第一条是它自己"""
        return self.get(f"/im/v1/messages/{message_id}", "读取消息", card_msg_content_type="user_card_content").get("items") or []

    def raw_card(self, message_id):
        """卡片的完整样子（raw_card_content）：user_card_content 里没有的标题图标、自定义底色、人员名字都在"""
        items = self.get(f"/im/v1/messages/{message_id}", "读取卡片", card_msg_content_type="raw_card_content").get("items") or [{}]
        return (items[0].get("body") or {}).get("content")

    def add_reaction(self, message_id, emoji_type):
        d = self.request("POST", f"/im/v1/messages/{message_id}/reactions", "添加表情",
                         json={"reaction_type": {"emoji_type": emoji_type}})
        return d["reaction_id"]

    def remove_reaction(self, message_id, reaction_id):
        self.request("DELETE", f"/im/v1/messages/{message_id}/reactions/{reaction_id}", "删除表情")

    def reactions(self, message_id):
        out, params = [], {"page_size": 50, "user_id_type": "open_id"}
        while True:
            data = self.get(f"/im/v1/messages/{message_id}/reactions", "读取表情回应", **params)
            out.extend(data.get("items") or [])
            if not data.get("has_more"):
                return out
            params["page_token"] = data["page_token"]

    def read_users(self, message_id):
        out, params = [], {"page_size": 100, "user_id_type": "open_id"}
        while True:
            data = self.get(f"/im/v1/messages/{message_id}/read_users", "读取已读", **params)
            out.extend(data.get("items") or [])
            if not data.get("has_more"):
                return out
            params["page_token"] = data["page_token"]

    def upload_image(self, path, image_type="message"):
        """上传一张图拿 image_key：message 用来发图片消息（odo send-image），avatar 用来当群头像"""
        with open(path, "rb") as f:
            d = self.request("POST", "/im/v1/images", "上传图片", data={"image_type": image_type},
                             files={"image": (os.path.basename(path), f)}, timeout=60)
        return d["image_key"]

    def upload_file(self, path, name=None):
        """上传一个文件拿 file_key，用来发文件消息（odo send-file；例如发 HTML 报告）"""
        name = name or os.path.basename(path)
        ext = os.path.splitext(name)[1].lower().lstrip(".")
        ftype = {"pdf": "pdf", "doc": "doc", "docx": "doc", "xls": "xls", "xlsx": "xls", "ppt": "ppt", "pptx": "ppt",
                 "mp4": "mp4", "opus": "opus"}.get(ext, "stream")
        with open(path, "rb") as f:
            d = self.request("POST", "/im/v1/files", "上传文件", data={"file_type": ftype, "file_name": name},
                             files={"file": (name, f)}, timeout=120)
        return d["file_key"]

    def message_resource(self, message_id, file_key, rtype="image", byte_range=None):
        """byte_range=(起, 止)：只取这一段（含两头）。飞书整份下载只给 100MB 以内，再大要分段，每段不超过 32MB，只有 type=file 支持"""
        kw = {"headers": {"Range": "bytes=%d-%d" % byte_range}} if byte_range else {}
        return self.request("GET", f"/im/v1/messages/{message_id}/resources/{file_key}", "下载消息资源",
                            raw=True, params={"type": rtype}, timeout=60, **kw)

    def resource_size(self, message_id, file_key):
        """消息里的文件多大（字节）。只要第 1 个字节，总大小在 Content-Range 里；飞书没按段给就不读正文，免得整个文件进内存"""
        r = self.request("GET", f"/im/v1/messages/{message_id}/resources/{file_key}", "查文件大小", raw=True,
                         params={"type": "file"}, headers={"Range": "bytes=0-0"}, stream=True, timeout=20)
        try:
            total = (r.headers.get("Content-Range") or "").rpartition("/")[2]
            if r.status_code != 206 or not total.isdigit():
                raise FeishuError("查文件大小", r.status_code, "飞书没按段返回")
            return int(total)
        finally:
            r.close()

    # ---- 会话 / 人 ----
    def chat_info(self, chat_id):
        return self.get(f"/im/v1/chats/{chat_id}", "查询会话信息")

    def rename_chat(self, chat_id, name):
        return self.request("PUT", f"/im/v1/chats/{chat_id}", "改群名", json={"name": name})

    def set_chat_avatar(self, chat_id, image_key):
        return self.request("PUT", f"/im/v1/chats/{chat_id}", "换群头像", json={"avatar": image_key})

    def create_chat(self, name, open_ids, uuid, app_ids=()):
        """建私有群，不指定群主时建群的机器人就是群主。app_ids：一起拉进来的别的机器人（cli_…，最多 5 个）；open_ids 可以是空的（botline.py）"""
        body = {"name": name, "chat_mode": "group", "chat_type": "private", **({"user_id_list": open_ids} if open_ids else {})}
        if app_ids:
            body["bot_id_list"] = list(app_ids)
        return self.request("POST", "/im/v1/chats", "建群", params={"user_id_type": "open_id", "uuid": uuid}, json=body)

    def chat_members(self, chat_id):
        out, params = [], {"member_id_type": "open_id", "page_size": 100}
        while True:
            data = self.get(f"/im/v1/chats/{chat_id}/members", "查询会话成员", **params)
            out.extend(data.get("items") or [])
            if not data.get("has_more"):
                return out
            params["page_token"] = data["page_token"]

    def chat_bots(self, chat_id):
        """群里的机器人：[{bot_id: ou_…, bot_name}]。成员列表不含机器人，通讯录也查不到它们"""
        return self.get(f"/im/v1/chats/{chat_id}/members/bots", "查询群里的机器人").get("items") or []

    def app_info(self, app_id):
        """一个应用的名字和头像：{app_name, avatar_url}。要 admin:app.info:readonly；外部公司的、飞书自带的查不到"""
        return self.get(f"/application/v6/applications/{app_id}", "查询应用信息", lang="zh_cn").get("app") or {}

    def group_chats(self):
        out, params = [], {"page_size": 100}
        while True:
            data = self.get("/im/v1/chats", "列出群聊", **params)
            out.extend(data.get("items") or [])
            if not data.get("has_more"):
                return out
            params["page_token"] = data["page_token"]

    def user(self, open_id):
        return self.get(f"/contact/v3/users/{open_id}", "查询用户", user_id_type="open_id").get("user") or {}

    def bot_info(self):
        r = self.session.get(f"{BASE}/bot/v3/info", headers=self.headers(), timeout=15).json()
        if r.get("code") != 0:
            raise FeishuError("查询机器人信息", r.get("code"), r.get("msg"))
        return r.get("bot") or {}


_client = None


def client():
    global _client
    if _client is None:
        _client = Client()
    return _client
