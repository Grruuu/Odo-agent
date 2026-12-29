"""以提问人身份找资料（knowledge.py，仿飞书「相关知识」，主人 11-24）。

    python3 -m unittest tests.test_knowledge -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import unittest

os.environ.setdefault("FEISHU_APP_ID", "cli_test")
os.environ.setdefault("FEISHU_APP_SECRET", "secret_test")

from odo import knowledge, store, userauth  # noqa: E402
from odo.config import DOCS_SCOPES, USER_SCOPES  # noqa: E402

ASKER = "ou_asker"
SHEET_URL = "https://x.feishu.cn/sheets/shtA?sheet=s1&range=MTY0OjE2NA=="   # 164:164


def doc_hit(title, token, dtype="DOCX", url=None, summary=""):
    return {"entity_type": "DOC", "title_highlighted": f"<h>{title}</h>", "summary_highlighted": summary,
            "result_meta": {"doc_types": dtype, "token": token, "url": url or f"https://x.feishu.cn/docx/{token}",
                            "owner_name": "阿宁", "update_time": 1795504043,
                            "icon_info": json.dumps({"token": token})}}


class FakeAPI:
    """替掉 userauth._ureq：按路径回假数据，记下谁的令牌调了什么"""
    def __init__(self):
        self.calls = []
        self.docs = {"星环": [doc_hit("星环培训文件", "docA"), doc_hit("新品需求收集", "shtA", "SHEET", SHEET_URL)],
                     "Q156": [doc_hit("新品需求收集", "shtA", "SHEET", SHEET_URL), doc_hit("样品清单", "shtB", "SHEET",
                              "https://x.feishu.cn/sheets/shtB?sheet=s9&range=MTgxOjE4MQ==")]}
        self.values = {
            "shtA": {"head": [[None, "北美", None], ["产品描述", "海外仓-US", None], [None, "首批需求", "第二批需求"]],
                     164: [["星环 吸盘款（粉色）Q156", 300, 200]]},
            "shtB": {"head": [["SKU", "产品名称"], ["W156", "福袋"], ["C1", "x"]], 181: [["W156", "福袋"]]},
        }

    def __call__(self, token, method, path, step, **kw):
        self.calls.append((token, method, path))
        if path == "/search/v2/doc_wiki/search":
            return {"res_units": self.docs.get(kw["json"]["query"], [])}
        if path.endswith("/sheets/query"):
            obj = path.split("/")[4]
            return {"sheets": [{"sheet_id": "s1" if obj == "shtA" else "s9", "title": "表",
                                "grid_properties": {"row_count": 300, "column_count": 3,
                                                    "frozen_row_count": 3 if obj == "shtA" else 0}}]}
        if "/values/" in path:
            obj, rng = path.split("/")[4], path.split("/values/")[1]
            cells = rng.split("!")[1]
            if cells.startswith("A1:"):
                return {"valueRange": {"values": self.values[obj]["head"]}}
            n = int(cells.split(":")[0][1:])
            return {"valueRange": {"values": self.values[obj].get(n, [])}}
        if path.startswith("/docs_ai/"):
            return {"document": {"content": '<title>星环培训文件</title>\n\n# 参数\n\n<table><tr><td>SKU</td><td>'
                                            '<img src="x" alt="粉色 SKU 为 Q156"/></td></tr></table>\n\n# 别的\n\n无关'}}
        if path.endswith("/find"):
            return {"find_result": {"matched_cells": ["C164", "E164", "C165"]}}
        raise AssertionError(f"没想到的调用 {path}")


class KnowledgeTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.sent = []
        self._ureq, self._valid, self._scopes = userauth._ureq, userauth.valid_token, userauth.token_scopes
        self._card, self._search = userauth.send_auth_card, userauth._search
        userauth._ureq = self.api
        self.tokens = {ASKER: ("asker-token", set(DOCS_SCOPES.split()))}
        userauth.valid_token = lambda oid: (self.tokens.get(oid) or (None,))[0]
        userauth.token_scopes = lambda oid: (self.tokens.get(oid) or (None, None))[1]
        userauth.send_auth_card = lambda oid, title, lines, identity, flow, scope=None: self.sent.append((oid, title, scope)) or "om_auth"
        store.db().execute("DELETE FROM user_queries")
        store.db().commit()

    def tearDown(self):
        userauth._ureq, userauth.valid_token, userauth.token_scopes = self._ureq, self._valid, self._scopes
        userauth.send_auth_card, userauth._search = self._card, self._search

    def search(self, *queries, **kw):
        return knowledge.search(ASKER, list(queries), "找星环资料", "test.knowledge", "Odo 是服务社媒运营的 AI 助手", **kw)

    def test_用提问人自己的令牌搜_几个词的结果合并去重(self):
        r = self.search("星环", "Q156", messages=False)
        self.assertEqual(r["status"], "done")
        self.assertTrue(all(c[0] == "asker-token" for c in self.api.calls))
        titles = [d["title"] for d in r["results"]["docs"]]
        self.assertEqual(titles.count("新品需求收集"), 1)
        self.assertEqual(r["results"]["docs"][0]["title"], "新品需求收集")   # 两个词都命中、命中行里有原文 → 排第一
        self.assertEqual(r["results"]["docs"][0]["exact"], ["星环", "Q156"])
        self.assertEqual(r["results"]["docs"][-1]["title"], "样品清单")       # 只是模糊命中（W156）→ 排最后

    def test_表格带出表头和命中行_冻结行当表头_合并表头向右补(self):
        r = self.search("星环", messages=False)
        sheet = next(d for d in r["results"]["docs"] if d["type"] == "sheet")
        self.assertEqual(sheet["hit_rows"], [164])
        self.assertEqual(sheet["rows"], [{"row": 164, "cells": {
            "产品描述": "星环 吸盘款（粉色）Q156", "北美/海外仓-US/首批需求": "300", "北美/海外仓-US/第二批需求": "200"}}])
        self.assertEqual(sheet["updated"], "2026-11-24")

    def test_没冻结时猜表头_遇到像数据的行就停(self):
        names, end = knowledge._header([["序号", "SKU", "状态"], ["1", "0605", "在售"]])
        self.assertEqual((names, end), (["序号", "SKU", "状态"], 1))
        names, _ = knowledge._header([["首批需求", None, None], ["含安全库存", "海外仓", "海外仓"]])
        self.assertEqual(names, ["首批需求/含安全库存", "首批需求/海外仓", "首批需求/海外仓（C列）"])

    def test_没冻结时_首行数据不并进表头(self):
        # 月度需求表：「10月12日」「10月」不像数字，首行数据不能被当成第二行表头，不然搜这一行的货号就漏了
        head = ["时间", "平台", "SKU", "产品名称", "新增需求数量", "备注"]
        first = ["10月12日", "Tiktok", "Z901", "自拍屏", "1600", "10月"]
        self.assertEqual(knowledge._header([head, first, first]), (head, 1))
        self.assertEqual(knowledge._header([head + [None], first + ["多写一列"]])[1], 1)   # 表头有空列，靠日期认出数据行
        self.assertEqual(knowledge._header([["SKU", "产品", "备注"], ["Z901", "自拍屏", "急"]])[1], 1)   # 整行都是字
        # 分层表头照旧：上层有合并空格、有重样的列名都继续往下拼
        self.assertEqual(knowledge._header([["产品", "10月", None], [None, "海外仓", "独立站"], ["星环", "300", "200"]]),
                         (["产品", "10月/海外仓", "10月/独立站"], 2))
        self.assertEqual(knowledge._header([["海外仓", "海外仓"], ["首批", "第二批"], ["300", "200"]])[1], 2)

    def test_没有文档权限_发授权卡片_授权后接着跑(self):
        self.tokens[ASKER] = ("asker-token", set(USER_SCOPES.split()))   # 只授过查消息
        r = self.search("星环", messages=False, ask_auth=True)
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(self.sent[0][0], ASKER)
        self.assertEqual(self.sent[0][2], DOCS_SCOPES)
        self.assertEqual(self.api.calls, [])
        self.tokens[ASKER] = ("asker-token", set(DOCS_SCOPES.split()))
        userauth.resume(ASKER)                                            # 查消息的 resume 不碰找资料的
        self.assertEqual(userauth.get_query(r["id"])["status"], "waiting_auth")
        knowledge.resume(ASKER)
        self.assertEqual(userauth.get_query(r["id"])["status"], "done")

    def test_授权早于加改表权限_只查不改不再要授权(self):
        # 11-27 DOCS_SCOPES 加了改表的 sheets:spreadsheet：之前授权过的人只是搜文档，不该再收授权卡片
        self.tokens[ASKER] = ("asker-token", set(DOCS_SCOPES.split()) - {"sheets:spreadsheet"})
        r = self.search("星环", messages=False)
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.sent, [])

    def test_试跑不发授权卡片(self):
        self.tokens.pop(ASKER)
        os.environ["ODO_DRY_RUN"] = "1"
        try:
            r = self.search("星环", ask_auth=True)
        finally:
            del os.environ["ODO_DRY_RUN"]
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(self.sent, [])

    def test_没授查消息_只搜文档并写一句(self):
        called = []
        userauth._search = lambda *a, **k: called.append(a) or []
        r = self.search("星环")
        self.assertEqual(called, [])
        self.assertEqual(r["results"]["notes"], ["没有查消息的授权，这次只搜了文档"])

    def test_搜消息时去掉提问那条(self):
        self.tokens[ASKER] = ("asker-token", set(DOCS_SCOPES.split()) | set(USER_SCOPES.split()))
        hits = [{"meta_data": {"message_id": "om_q"}}, {"meta_data": {"message_id": "om_a"}}]
        userauth._search = lambda token, q, f, limit: hits
        read = userauth._read
        userauth._read = lambda token, h, oid: {"message_id": h["meta_data"]["message_id"], "chat_name": "群", "sender_name": "May",
                                                "create_time": 1, "text": "星环详情页", "link": "l"}
        try:
            r = self.search("星环", exclude=["om_q"])
        finally:
            userauth._read = read
        self.assertEqual([m["message_id"] for m in r["results"]["messages"]], ["om_a"])

    def test_读文档_表格里的图片说明保留_按关键词只留相关段(self):
        r = knowledge.read(ASKER, "看参数", "test", "Odo", url="https://x.feishu.cn/wiki/wikiTok", keyword="SKU")
        self.assertEqual(r["status"], "done")
        c = r["results"]["content"]
        self.assertIn("[图：粉色 SKU 为 Q156]", c)
        self.assertIn("# 星环培训文件", c)
        self.assertNotIn("无关", c)

    def test_读表格按关键词取行(self):
        r = knowledge.read(ASKER, "看需求", "test", "Odo", url="https://x.feishu.cn/sheets/shtA?sheet=s1", keyword="星环")
        rows = r["results"]["sheets"][0]["rows"]
        self.assertEqual([x["row"] for x in rows], [164])   # 165 读回来是空行，不算
        self.assertEqual(r["result_count"], 1)

    def wiki_read(self, title, hits):
        self.api.docs["备货需求"] = hits
        return knowledge.read(ASKER, "看需求", "test", "Odo", url="https://x.feishu.cn/wiki/wikiTok?sheet=s1",
                              keyword="星环", title=title)

    def test_知识库里的表格_链接加表名就能读_用的是本人令牌(self):
        other = doc_hit("备货需求", "shtB", "SHEET", "https://x.feishu.cn/wiki/wikiOther?sheet=s9")
        mine = doc_hit("备货需求", "shtA", "SHEET", "https://x.feishu.cn/wiki/wikiTok?sheet=s1")
        r = self.wiki_read("备货需求", [other, mine])
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["results"]["token"], "shtA")
        self.assertEqual([x["row"] for x in r["results"]["sheets"][0]["rows"]], [164])
        self.assertTrue(all(c[0] == "asker-token" for c in self.api.calls))

    def test_知识库里的表格_同名但链接对不上不读(self):
        r = self.wiki_read("备货需求", [doc_hit("备货需求", "shtB", "SHEET", "https://x.feishu.cn/wiki/wikiOther")])
        self.assertEqual(r["status"], "failed")
        self.assertIn("没搜到链接对得上的", r["error"])
        self.assertFalse(any("/sheets/" in c[2] for c in self.api.calls))
        self.assertEqual(self.sent, [])

    def test_知识库里的多维表格_提示换命令(self):
        r = self.wiki_read("备货需求", [doc_hit("备货需求", "bas", "BITABLE", "https://x.feishu.cn/wiki/wikiTok")])
        self.assertIn("多维表格", r["error"])

    def test_知识库里的表格_没给表名_说清要加什么(self):
        r = self.wiki_read(None, [])
        self.assertIn("--title", r["error"])

    def test_知识库文档给了表名_照旧按文档读(self):
        self.api.docs["星环培训"] = [doc_hit("星环培训", "docA", "DOCX", "https://x.feishu.cn/wiki/wikiTok")]
        r = knowledge.read(ASKER, "看参数", "test", "Odo", url="https://x.feishu.cn/wiki/wikiTok", title="星环培训")
        self.assertEqual((r["status"], r["results"]["type"]), ("done", "doc"))

    def test_链接解析(self):
        self.assertEqual(knowledge.parse_url("https://x.feishu.cn/wiki/AbC?sheet=s1")["type"], "wiki")
        self.assertEqual(knowledge.parse_url("https://x.feishu.cn/docx/AbC#h1"), {"type": "doc", "token": "AbC", "sheet": None})
        self.assertEqual(knowledge._hit_rows(SHEET_URL), ("s1", [164]))
        with self.assertRaises(ValueError):
            knowledge.parse_url("https://example.com/x")

    def test_记在查询记录里_查看页能看到(self):
        self.search("星环", messages=False)
        q = userauth.queries()[0]
        self.assertEqual((q["open_id"], q["query"], q["filters"]["kind"]), (ASKER, "星环", "knowledge"))


    def test_human_what_hides_raw_token(self):
        self.assertEqual(knowledge._human_what({"query": ""}, {"kind": "knowledge_read", "type": "sheet", "token": "shtcnN4RjqOx4mIPOpceFzYpX1g"}), "指定的飞书表格")
        self.assertEqual(knowledge._human_what({"query": ""}, {"kind": "knowledge_read", "url": "https://example.feishu.cn/docx/KGumsOjhDhW9Xytli4rcUyhynmb"}), "指定的飞书云文档")
        self.assertEqual(knowledge._human_what({"query": "星环"}, {"kind": "knowledge", "queries": ["星环", "MA83"]}), "星环、MA83")


GUEST = "ou_guest"   # 外部企业的人：飞书上认不出


class FakeApp:
    """替掉 knowledge.client()：应用身份换知识库节点、看协作者、看群成员"""
    def __init__(self, members, chats=None):
        self.members, self.chats, self.calls = members, chats or {}, []

    def token(self):
        return "app-token"

    def get(self, path, step, **params):
        self.calls.append(path)
        if path == "/wiki/v2/spaces/get_node":
            return {"node": {"obj_type": "sheet", "obj_token": "shtA", "title": "广告日报"}}
        if path == "/drive/v1/permissions/shtA/members":
            assert params["type"] == "sheet"
            return {"items": self.members}
        if path.startswith("/im/v1/chats/"):
            return {"items": [{"member_id": m} for m in self.chats.get(path.split("/")[4], [])], "has_more": False}
        raise AssertionError(f"没想到的调用 {path}")


OWNER_ROW = {"type": "user", "member_id": "ou_zhou", "name": "老周", "perm": "full_access"}


class UnknownPersonTest(unittest.TestCase):
    """飞书上认不出的人（外部群里别的企业的人）：发不成授权卡，协作者核对过才用应用身份只读（开发需求 #143）"""
    def setUp(self):
        KnowledgeTest.setUp(self)
        self._unknown, self._client = userauth.unknown_person, knowledge.client
        userauth.unknown_person = lambda oid: oid == GUEST
        self.sent_card = []
        userauth.send_auth_card = lambda *a, **k: self.sent_card.append(a) or "om_auth"

    def tearDown(self):
        userauth.unknown_person, knowledge.client = self._unknown, self._client
        KnowledgeTest.tearDown(self)

    def read_as_guest(self, members, chats=None, **kw):
        knowledge.client = lambda: (self.app if hasattr(self, "app") else None)
        self.app = FakeApp(members, chats)
        return knowledge.read(GUEST, "核对广告日报公式", "test", "Odo", url="https://x.feishu.cn/wiki/wikiTok?sheet=s1", **kw)

    def test_本人是协作者_用应用身份只读_不发授权卡(self):
        r = self.read_as_guest([OWNER_ROW, {"type": "user", "member_id": GUEST, "perm": "edit"}], keyword="星环")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["results"]["read_as"], "app")
        self.assertIn("应用身份只读", r["results"]["note"])
        self.assertEqual([x["row"] for x in r["results"]["sheets"][0]["rows"]], [164])
        self.assertTrue(self.api.calls and all(c[0] == "app-token" for c in self.api.calls))
        self.assertTrue(all(c[1] == "GET" or c[2].endswith("/find") for c in self.api.calls))   # 只读：查找也是读
        self.assertEqual(self.sent_card, [])

    def test_他在的群是协作者_也能读(self):
        r = self.read_as_guest([OWNER_ROW, {"type": "chat", "member_id": "oc_ext", "name": "谷歌对接"}],
                               {"oc_ext": ["ou_x", GUEST]}, keyword="星环")
        self.assertEqual(r["status"], "done")
        self.assertIn("谷歌对接", r["results"]["note"])

    def test_不是协作者_不读不发卡_说清找谁加(self):
        r = self.read_as_guest([OWNER_ROW, {"type": "chat", "member_id": "oc_ext", "name": "别的群"}], {"oc_ext": ["ou_x"]})
        self.assertEqual(r["status"], "not_applicable")
        self.assertIn("老周", r["error"])
        self.assertIn("别借别人的权限", r["error"])
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.sent_card, [])

    def test_搜资料不走应用身份(self):
        r = knowledge.search(GUEST, ["星环"], "找资料", "test", "Odo", messages=False)
        self.assertEqual(r["status"], "not_applicable")
        self.assertEqual((self.api.calls, self.sent_card), ([], []))

    def test_认得出的人照旧发授权卡(self):
        self.tokens.pop(ASKER)
        r = knowledge.read(ASKER, "看需求", "test", "Odo", url="https://x.feishu.cn/sheets/shtA?sheet=s1", keyword="星环")
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(len(self.sent_card), 1)


class AppSearchApp:
    """替掉 knowledge.client()：应用身份搜文档（按词、按页回）、看分享范围"""
    def __init__(self, pages, share=None, fail=()):
        self.pages, self.share, self.fail, self.searched = pages, share or {}, set(fail), []

    def request(self, method, path, step, json=None, **kw):
        assert path == "/search/v2/doc_wiki/search", path
        q, n = json["query"], int(json.get("page_token") or 0)
        self.searched.append((q, n))
        if q in self.fail:
            raise knowledge.FeishuError(step, 500, "搜索挂了")
        pages = self.pages.get(q) or [[]]
        return {"res_units": pages[n], "has_more": n + 1 < len(pages), "page_token": str(n + 1)}

    def get(self, path, step, **params):
        tok = path.split("/")[4]
        if self.share.get(tok) == "限流":
            raise knowledge.FeishuError(step, 99991400, "too many request")
        if tok not in self.share:
            raise knowledge.FeishuError(step, 1063002, "Permission denied")
        return {"permission_public": {"link_share_entity": self.share[tok]}}


def template(title, token):
    d = doc_hit(title, token, "BITABLE")
    d["result_meta"]["owner_name"] = "云文档助手"
    return d


class AppSearchTest(unittest.TestCase):
    """他没授权：先用机器人自己的身份搜，只给标题和链接；没有再问要不要授权（主人 12-23）"""
    def setUp(self):
        KnowledgeTest.setUp(self)
        self.tokens.pop(ASKER)
        self._client, self._unknown = knowledge.client, userauth.unknown_person
        self.know(False)

    def tearDown(self):
        knowledge.client, userauth.unknown_person = self._client, self._unknown
        store.set_meta(f"unknown_person:{ASKER}", {})
        KnowledgeTest.tearDown(self)

    def know(self, unknown):
        userauth.unknown_person = lambda oid: bool(unknown)
        store.set_meta(f"unknown_person:{ASKER}", {} if unknown is None else {"at": store.now(), "unknown": unknown})

    def run_search(self, app, *queries, **kw):
        knowledge.client = lambda: app
        return knowledge.search(ASKER, list(queries), "找制度", "test.knowledge", "Odo", **kw)

    def test_搜到了只给标题和链接_不带内容_不发卡(self):
        r = self.run_search(AppSearchApp({"考勤": [[doc_hit("考勤制度", "docK", summary="迟到扣多少")]]}), "考勤")
        self.assertEqual((r["status"], r["results"]["read_as"], self.sent), ("done", "app", []))
        self.assertEqual([(d["title"], d["url"]) for d in r["results"]["docs"]], [("考勤制度", "https://x.feishu.cn/docx/docK")])
        self.assertNotIn("迟到扣多少", json.dumps(r, ensure_ascii=False))
        self.assertNotIn("token", r["results"]["docs"][0])
        self.assertEqual(self.api.calls, [])          # 没碰任何人的个人令牌

    def test_没搜到_不发卡_提示先问要不要授权(self):
        r = self.run_search(AppSearchApp({}), "绩效制度")
        self.assertEqual((r["status"], r["results"]["docs"], self.sent), ("done", [], []))
        self.assertIn("--ask-auth", r["results"]["note"])

    def test_他说要授权才发卡_授权后用他本人的令牌接着搜(self):
        app = AppSearchApp({})
        r = self.run_search(app, "星环", ask_auth=True, messages=False)
        self.assertEqual((r["status"], len(self.sent), app.searched), ("waiting_auth", 1, []))
        self.tokens[ASKER] = ("asker-token", set(DOCS_SCOPES.split()))
        knowledge.resume(ASKER)
        r = userauth.get_query(r["id"])
        self.assertEqual(r["status"], "done")
        self.assertNotIn("read_as", r["results"])

    def test_飞书模板不算_占满一页就往后翻(self):
        app = AppSearchApp({"绩效": [[template("绩效考核表", "t1"), template("360 环评", "t2")], [doc_hit("绩效管理办法", "docP")]]})
        r = self.run_search(app, "绩效")
        self.assertEqual([d["title"] for d in r["results"]["docs"]], ["绩效管理办法"])
        self.assertEqual(app.searched, [("绩效", 0), ("绩效", 1)])

    def test_只给点名的人看的_标题也不给(self):
        app = AppSearchApp({"待办": [[doc_hit("某人的私有待办", "docX"), doc_hit("待办模板说明", "docY")]]},
                           {"docX": "closed", "docY": "tenant_readable"})
        r = self.run_search(app, "待办")
        self.assertEqual([d["title"] for d in r["results"]["docs"]], ["待办模板说明"])

    def test_分享范围没查成_不列也不说成没有(self):
        r = self.run_search(AppSearchApp({"待办": [[doc_hit("待办说明", "docY")]]}, {"docY": "限流"}), "待办")
        self.assertEqual(r["results"]["docs"], [])
        self.assertIn("别说成没有", r["results"]["notes"][0])

    def test_搜索报错_不说成没有(self):
        r = self.run_search(AppSearchApp({}, fail=["考勤"]), "考勤")
        self.assertEqual((r["status"], self.sent), ("failed", []))
        r = self.run_search(AppSearchApp({"考勤制度": [[doc_hit("考勤制度", "docK")]]}, fail=["考勤"]), "考勤", "考勤制度")
        self.assertEqual((r["status"], len(r["results"]["docs"]), len(r["results"]["notes"])), ("done", 1, 1))

    def test_外部的人_认人没查成的_都不给标题(self):
        app = AppSearchApp({"考勤": [[doc_hit("考勤制度", "docK")]]})
        self.know(True)
        self.assertEqual(self.run_search(app, "考勤")["status"], "not_applicable")
        self.know(None)      # 通讯录没查成：照旧走授权卡
        self.assertEqual(self.run_search(app, "考勤")["status"], "waiting_auth")
        self.assertEqual(app.searched, [])

    def test_授权过的人照旧用本人令牌(self):
        self.tokens[ASKER] = ("asker-token", set(DOCS_SCOPES.split()))
        app = AppSearchApp({})
        r = self.run_search(app, "星环", messages=False)
        self.assertEqual((r["status"], app.searched), ("done", []))
        self.assertTrue(r["results"]["docs"])

    def test_令牌失效_先用应用身份搜_不直接发卡(self):
        self.tokens[ASKER] = ("dead", set(DOCS_SCOPES.split()))
        def dead(*a, **k):
            raise knowledge.FeishuError("搜", next(iter(userauth.TOKEN_INVALID)), "令牌失效")
        userauth._ureq = dead
        r = self.run_search(AppSearchApp({"考勤": [[doc_hit("考勤制度", "docK")]]}), "考勤", messages=False)
        self.assertEqual((r["status"], r["results"]["read_as"], self.sent), ("done", "app", []))


if __name__ == "__main__":
    unittest.main()
