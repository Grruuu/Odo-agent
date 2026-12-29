"""以用户身份写多维表格：用假的飞书客户端跑通授权 → 确认 → 写入 → 核对。

    python3 -m unittest discover -s tests -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from urllib.parse import parse_qs, urlparse

_TMP = tempfile.mkdtemp(prefix="odo-test-")
os.environ["ODO_DATA_DIR"] = _TMP
os.environ["FEISHU_APP_ID"] = "cli_test"
os.environ["FEISHU_APP_SECRET"] = "secret_test"
os.environ.pop("ODO_USER_SCOPES", None)
os.environ.pop("ODO_BITABLE_SCOPES", None)

from odo import choices, feishu, msginfo, store, userauth, userbitable  # noqa: E402
from odo.__main__ import main  # noqa: E402
from odo.config import BITABLE_SCOPES, USER_SCOPES  # noqa: E402
from odo import userauth as _ua  # noqa: E402

_ua.AUTH_RELAY = ""  # 本机 odo.env 配了服务端中转（~/.zshenv 会加载）；测试里关掉，别去调正式环境

ME, OTHER = "ou_me", "ou_other"
APP, TABLE = "app_test", "tbl_test"
FIELDS = [
    {"field_id": "f1", "field_name": "KOL", "type": 1, "is_primary": True},
    {"field_id": "f2", "field_name": "ERP订单号", "type": 1},
    {"field_id": "f3", "field_name": "Tracking Number", "type": 1},
    {"field_id": "f4", "field_name": "发货时间", "type": 5},
    {"field_id": "f5", "field_name": "需发货", "type": 3, "property": {"options": [{"name": "需发货"}, {"name": "已发货"}]}},
    {"field_id": "f8", "field_name": "负责人", "type": 11},
    {"field_id": "f6", "field_name": "修改时间", "type": 1002},
    {"field_id": "f7", "field_name": "汇总", "type": 20},
]


class Resp:
    def __init__(self, data):
        self.data, self.status_code, self.text = data, 200, json.dumps(data)

    def json(self):
        return self.data


class FakeFeishu:
    """只实现用到的接口。记录行以原始值存，按文本字段读回时包成富文本片段，和飞书一致。"""
    app_id = "cli_test"

    def __init__(self):
        self.session = self
        self.sent, self.calls, self.errors = [], [], {}
        self.drop_writes = set()      # 写了也不生效的 (record_id, 字段)
        self.drop_new = set()         # 加行时写了不生效的字段
        self.oauth_user = ME
        self.granted = set(USER_SCOPES.split())
        self.records = {
            f"rec{i}": {"KOL": f"@kol_{i}", "ERP订单号": "", "Tracking Number": "", "需发货": "需发货",
                        "修改时间": 1700000000000}
            for i in range(1, 21)}
        self.records["rec2"]["ERP订单号"] = "SD-OLD"

    # ---- 应用身份 ----
    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        n = len(self.sent) + 1
        self.sent.append({"to": receive_id, "type": receive_id_type, "msg_type": msg_type,
                          "card": json.loads(content), "message_id": f"om_{n}"})
        return {"message_id": f"om_{n}", "chat_id": "oc_p2p_me"}

    def get_message(self, message_id):
        return {}

    def update_card(self, message_id, content):
        card = json.loads(content)
        self.updated = getattr(self, "updated", [])
        self.updated.append({"message_id": message_id, "card": card})
        for item in self.sent:
            if item["message_id"] == message_id:
                item["card"] = card
                break
        return {}

    # ---- requests.Session ----
    def post(self, url, json=None, timeout=None):
        return self.request("POST", url, json=json)

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.split("/open-apis", 1)[1]
        self.calls.append((method, path, json))
        for key, code in list(self.errors.items()):
            if key in path:
                del self.errors[key]
                return Resp({"code": code, "msg": "injected"})
        if path == "/authen/v2/oauth/token":
            return Resp({"code": 0, "access_token": "u-token", "refresh_token": "r-token", "expires_in": 7200,
                         "refresh_token_expires_in": 86400 * 30, "scope": " ".join(sorted(self.granted))})
        if path == "/authen/v1/user_info":
            return Resp({"code": 0, "data": {"open_id": self.oauth_user, "name": "某人"}})
        if path.endswith("/fields"):
            return Resp({"code": 0, "data": {"items": FIELDS, "has_more": False}})
        if path == f"/bitable/v1/apps/{APP}/tables":
            return Resp({"code": 99991679, "msg": "scope"})  # 细粒度权限读不了表列表
        if path.endswith("/records/batch_get"):
            recs, absent = [], []
            for rid in json["record_ids"]:
                if rid in self.records:
                    recs.append({"record_id": rid, "fields": self._out(self.records[rid])})
                else:
                    absent.append(rid)
            return Resp({"code": 0, "data": {"records": recs, "absent_record_ids": absent, "forbidden_record_ids": []}})
        if path.endswith("/records/search"):
            want = set(json.get("field_names") or [])
            return Resp({"code": 0, "data": {"has_more": False, "items": [
                {"record_id": k, "fields": {f: v for f, v in self._out(r).items() if f in want}} for k, r in self.records.items()]}})
        if path.endswith("/records/batch_create"):
            out = []
            for r in json["records"]:
                rid = f"recnew{len(self.records)}"
                self.records[rid] = dict({"修改时间": 1700000000000, "需发货": "需发货"}, **{
                    k: v for k, v in r["fields"].items() if k not in self.drop_new})
                out.append({"record_id": rid, "fields": r["fields"]})
            return Resp({"code": 0, "data": {"records": out}})
        if path.endswith("/records/batch_update"):
            out = []
            for r in json["records"]:
                rec = self.records[r["record_id"]]
                for f, v in r["fields"].items():
                    if (r["record_id"], f) not in self.drop_writes:
                        rec[f] = v
                if "Tracking Number" in r["fields"]:   # 表里的自动化
                    rec["发货时间"] = 1763856000000
                    rec["需发货"] = "已发货"
                rec["修改时间"] = rec["修改时间"] + 1000
                out.append({"record_id": r["record_id"], "fields": r["fields"]})
            return Resp({"code": 0, "data": {"records": out}})
        if path.endswith("/records/batch_delete"):
            out = []
            for rid in json["records"]:
                if rid in self.records and rid not in getattr(self, "drop_deletes", set()):
                    del self.records[rid]
                out.append({"deleted": True, "record_id": rid})
            return Resp({"code": 0, "data": {"records": out}})
        return Resp({"code": 404, "msg": f"fake: unknown {method} {path}"})

    @staticmethod
    def _out(rec):
        types = {f["field_name"]: f["type"] for f in FIELDS}
        out = {}
        for k, v in rec.items():
            if v in ("", None):
                continue  # 飞书不返回空字段
            out[k] = [{"text": v, "type": "text"}] if types.get(k) == 1 else v
        return out

    # ---- 断言辅助 ----
    def writes(self):
        return [c for c in self.calls if c[1].endswith("/records/batch_update")]

    def card_text(self, i=-1):
        return json.dumps(self.sent[i]["card"], ensure_ascii=False)


def give_token(scopes):
    store.db().execute("DELETE FROM user_tokens")
    store.db().execute(
        "INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, "
        "updated_at) VALUES(?,?,?,?,?,?,?)",
        (ME, "u-token", "r-token", store.now() + 7200, store.now() + 86400, " ".join(scopes), store.now()))
    store.db().commit()


def click(message_id, operator, label):
    row = store.db().execute("SELECT options FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
    i = [o["label"] for o in json.loads(row["options"])].index(label)
    return choices.handle_action({"action": {"value": {"odo": "choice", "i": i}}, "operator": {"open_id": operator},
                                  "context": {"open_message_id": message_id}})


def wait_status(wid, statuses, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        r = userbitable.get_write(wid)
        if r["status"] in statuses:
            return r
        time.sleep(0.02)
    return userbitable.get_write(wid)


ALL = set(USER_SCOPES.split()) | set(BITABLE_SCOPES.split())
UPDATES = [{"record_id": "rec1", "fields": {"ERP订单号": "SD-001"}},
           {"record_id": "rec2", "fields": {"ERP订单号": "SD-002"}, "label": "第二行"}]


def start(updates=UPDATES, **kw):
    kw.setdefault("settle", 0)
    return userbitable.user_bitable_update(ME, APP, TABLE, updates, "补ERP订单号", "test.flow",
                                           "Odo 是测试身份", **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeFeishu()
        feishu._client = self.fake
        db = store.db()
        for t in ("user_tokens", "user_writes", "user_queries", "auth_states", "choice_cards", "card_actions",
                  "sends", "messages", "users", "sheet_profiles"):
            db.execute(f"DELETE FROM {t}")
        db.execute("DELETE FROM meta WHERE key LIKE 'auth_card:%'")   # 授权卡片「一人一张」的记号，别串到下一个测试
        db.execute("DELETE FROM meta WHERE key LIKE 'user_write_auth:%'")
        db.execute("INSERT INTO users(open_id, name) VALUES(?, '主人'), (?, '别人')", (ME, OTHER))
        db.commit()


class TestScopes(Base):
    def test_scope_names(self):
        self.assertEqual(set(BITABLE_SCOPES.split()),
                         {"offline_access", "base:record:read", "base:field:read", "base:record:update"})

    def test_message_auth_unchanged(self):
        """查消息的授权链接不带多维表格权限：应用没开通时不会连累它报 20027。"""
        q = parse_qs(urlparse(userauth.authorize_url("s")).query)
        self.assertEqual(q["scope"][0], USER_SCOPES)
        self.assertNotIn("base:", q["scope"][0])

    def test_has_scopes(self):
        give_token(USER_SCOPES.split())
        self.assertFalse(userbitable.has_scopes(ME))
        give_token(ALL)
        self.assertTrue(userbitable.has_scopes(ME))
        give_token(list(USER_SCOPES.split()) + ["bitable:app"])
        self.assertTrue(userbitable.has_scopes(ME))


EXTEND = [   # 字段捷径和它带出来的列：类型是普通文本 / 日期，接口写了不落表、读也不返回
    {"field_id": "f20", "field_name": "社媒全量数据获取", "type": 25, "is_extend": False},
    {"field_id": "f21", "field_name": "播放数", "type": 1, "is_extend": True},
    {"field_id": "f22", "field_name": "发布时间", "type": 5, "is_extend": True}]


class NewFieldsFeishu(FakeFeishu):
    """加列走应用身份：client().request(method, path, step, json=…)，路径不带 /open-apis"""
    app_edit = my_edit = True
    my_manage = advanced = False
    fail_field = None

    def __init__(self):
        super().__init__()
        self.added = []

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        mine = "/open-apis" in url
        path = url.split("/open-apis", 1)[-1]
        if path.endswith("/members/auth"):
            ok = (self.my_manage if params["action"] == "manage_public" else self.my_edit) if mine else self.app_edit
            return Resp({"code": 0, "data": {"auth_result": ok}}) if mine else {"auth_result": ok}
        if not mine and path == f"/bitable/v1/apps/{APP}":
            return {"app": {"is_advanced": self.advanced}}
        if not mine and method == "POST" and path.endswith("/fields"):
            if json["field_name"] == self.fail_field:
                raise feishu.FeishuError("加列", 1254291, "Write conflict")
            self.added.append(json)
            FIELDS.append(dict(json, field_id=f"fn{len(FIELDS)}"))
            return {}
        return super().request(method, url, headers, params, json, timeout)


class TestNewFields(Base):
    """捷径列写不进，本人确认后另加普通列再填"""
    NEW = {"new_fields": [{"name": "播放数（采集）", "type": "数字"}, {"name": "提取时间（采集）", "type": "日期时间"}],
           "updates": [{"record_id": "rec1", "fields": {"播放数（采集）": 2897, "提取时间（采集）": 1797849120000}},
                       {"record_id": "rec3", "fields": {"播放数（采集）": 2180, "提取时间（采集）": None}}]}

    def setUp(self):
        super().setUp()
        self.fake = NewFieldsFeishu()
        feishu._client = self.fake
        n = len(FIELDS)
        FIELDS.extend(EXTEND)
        self.addCleanup(lambda: FIELDS.__delitem__(slice(n, None)))
        give_token(ALL)

    def new(self, **kw):
        return json.loads(json.dumps(dict(self.NEW, **kw)))

    def confirm(self, r):
        click(r["confirm_message_id"], ME, "确认加列并填写")
        return wait_status(r["id"], userbitable.FINAL)

    def test_card_first_then_columns_then_values(self):
        r = start(self.new())
        self.assertEqual(r["status"], "waiting_confirm", r)
        self.assertEqual(self.fake.added, [])     # 没点之前表一点没动
        card = self.fake.card_text()
        for w in ("加播放数（采集）、提取时间（采集）列，填 2 行", "播放数（采集）", "数字", "日期时间", "2897", "2026-12-21 18:32"):
            self.assertIn(w, card)
        r = self.confirm(r)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual([(f["field_name"], f["type"]) for f in self.fake.added], [("播放数（采集）", 2), ("提取时间（采集）", 5)])
        self.assertEqual(self.fake.records["rec1"]["播放数（采集）"], 2897)
        self.assertNotIn("提取时间（采集）", self.fake.records["rec3"])
        self.assertEqual(r["result"]["columns"], ["播放数（采集）", "提取时间（采集）"])
        self.assertIn("加了 2 列", self.fake.card_text())

    def test_resend_reuses_columns_and_never_overwrites(self):
        self.confirm(start(self.new()))
        again = self.new()
        again["updates"][0]["fields"]["播放数（采集）"] = 9999
        r = start(again)
        self.assertEqual((r["status"], r["row_count"]), ("done", 0), r)
        self.assertEqual(len(self.fake.added), 2)
        self.assertEqual(self.fake.records["rec1"]["播放数（采集）"], 2897)

    def test_stopped_halfway_then_resend(self):
        self.fake.fail_field = "提取时间（采集）"
        r = self.confirm(start(self.new()))
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("加了「播放数（采集）」", r["error"])
        self.assertEqual(self.fake.writes(), [])
        self.fake.fail_field = None
        r = start(self.new())
        self.assertIn("加提取时间（采集）列，填 2 行", self.fake.card_text())
        self.assertEqual(self.confirm(r)["status"], "done")
        self.assertEqual([f["field_name"] for f in self.fake.added], ["播放数（采集）", "提取时间（采集）"])

    def test_name_taken(self):
        for name, kind, why in (("播放数", "数字", "字段捷径"), ("KOL", "数字", "类型不一样")):
            r = start({"new_fields": [{"name": name, "type": kind}], "updates": [{"record_id": "rec1", "fields": {name: 1}}]})
            self.assertEqual(r["status"], "failed", r)
            self.assertIn(why, r["error"])
        self.assertEqual(self.fake.sent, [])

    def test_cannot_borrow_odo_permission(self):
        for attrs, why in (({"my_edit": False}, "没有改列的权限"), ({"advanced": True}, "没有改列的权限"),
                           ({"app_edit": False}, "添加文档应用")):
            for k, v in attrs.items():
                setattr(self.fake, k, v)
            r = start(self.new())
            self.assertEqual(r["status"], "failed", r)
            self.assertIn(why, r["error"])
            for k in attrs:
                delattr(self.fake, k)
        self.assertEqual((self.fake.sent, self.fake.added), ([], []))

    def test_permission_gone_after_card(self):
        r = start(self.new())
        self.fake.my_edit = False
        self.assertEqual(self.confirm(r)["status"], "failed")
        self.assertEqual(self.fake.added, [])

    def test_asked_and_said_still_need_card(self):
        r = start(self.new(), said_message="om_said", asked_message="om_asked")
        self.assertEqual(r["status"], "waiting_confirm")

    def test_column_only_for_missing_row_is_not_added(self):
        d = self.new()
        d["updates"][0]["fields"].pop("提取时间（采集）")
        d["updates"].append({"record_id": "recgone", "fields": {"提取时间（采集）": 1797849120000}})
        r = self.confirm(start(d))
        self.assertEqual(r["status"], "done", r)
        self.assertEqual([f["field_name"] for f in self.fake.added], ["播放数（采集）"])

    def test_two_cards_both_clicked(self):
        one, two = start(self.new()), start(self.new())
        self.assertEqual(self.confirm(one)["status"], "done")
        r = self.confirm(two)
        self.assertEqual((r["status"], r["result"]["columns"], r["result"]["conflict"]), ("done", [], []), r)
        self.assertEqual(len(self.fake.added), 2)

    def test_cancel_adds_nothing(self):
        r = start(self.new())
        click(r["confirm_message_id"], ME, "先不加")
        self.assertEqual(wait_status(r["id"], userbitable.FINAL)["status"], "cancelled")
        self.assertEqual(self.fake.added, [])

    def test_bad_input(self):
        for new in ([{"name": "", "type": "数字"}], [{"name": "a", "type": "单选"}], [{"name": "没有值", "type": "文本"}],
                    [{"name": "播放数（采集）", "type": "数字"}] * 2):
            with self.assertRaises(ValueError):
                start(self.new(new_fields=new))
        r = start({"new_fields": [{"name": "x", "type": "数字"}], "updates": [{"record_id": "rec1", "fields": {"x": "2897"}}]})
        self.assertIn("要数字", r["error"])


class TestShortcutColumns(Base):
    def setUp(self):
        super().setUp()
        FIELDS.extend(EXTEND)
        self.addCleanup(lambda: FIELDS.__delitem__(slice(-len(EXTEND), None)))

    def test_update_refused_before_card(self):
        give_token(ALL)
        r = userbitable.user_bitable_update(ME, APP, TABLE, [
            {"record_id": "rec1", "fields": {"KOL": "Nori", "播放数": "2897"}},
            {"record_id": "rec2", "fields": {"发布时间": 1796832000000}}], "补数据", "t", "Odo 是测试身份", settle=0)
        self.assertEqual(r["status"], "failed", r)
        for w in ("播放数", "发布时间", "社媒全量数据获取", "写不进去"):
            self.assertIn(w, r["error"])
        self.assertNotIn("KOL", r["error"])
        self.assertEqual(self.fake.sent, [])      # 没发确认卡
        self.assertFalse([c for c in self.fake.calls if c[1].endswith("batch_update")])

    def test_update_other_columns_still_ok(self):
        give_token(ALL)
        r = userbitable.user_bitable_update(ME, APP, TABLE, [{"record_id": "rec1", "fields": {"KOL": "Nori"}}],
                                            "改名", "t", "Odo 是测试身份", settle=0)
        self.assertEqual(r["status"], "waiting_confirm", r)

    def test_add_refused_before_card(self):
        give_token(ADD_ALL)
        r = add([{"fields": {"KOL": "新人", "播放数": "12"}}])
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("播放数", r["error"])
        self.assertEqual(self.fake.sent, [])


class TestFlow(Base):
    def test_no_token_sends_auth_card_then_resumes(self):
        r = start()
        self.assertEqual(r["status"], "waiting_auth")
        card = self.fake.card_text()
        self.assertIn("需要你授权我改一下多维表格", card)
        self.assertNotIn("授权后 Odo", card)
        self.assertIn("Odo 是测试身份", card)
        url = next(e for e in self.fake.sent[-1]["card"]["body"]["elements"] if e.get("element_id") == "odo_auth")["behaviors"][0]["default_url"]
        q = parse_qs(urlparse(url).query)
        self.assertTrue(set(BITABLE_SCOPES.split()) <= set(q["scope"][0].split()))   # 11-26 起一次要全
        self.assertEqual(self.fake.sent[-1]["to"], ME)

        # 授权回调：授权人就是本人 → 存令牌 → 接着读当前值、发确认卡片
        self.fake.granted = ALL
        code, _ = userauth.handle_callback({"state": [q["state"][0]], "code": ["c"]})
        self.assertEqual(code, 200)
        r = wait_status(r["id"], ["waiting_confirm"])
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertEqual(r["row_count"], 2)
        self.assertEqual(self.fake.writes(), [])

    def test_callback_rejects_other_person(self):
        r = start()
        url = next(e for e in self.fake.sent[-1]["card"]["body"]["elements"] if e.get("element_id") == "odo_auth")["behaviors"][0]["default_url"]
        state = parse_qs(urlparse(url).query)["state"][0]
        self.fake.oauth_user = OTHER
        code, html = userauth.handle_callback({"state": [state], "code": ["c"]})
        self.assertEqual(code, 403)
        self.assertIsNone(userauth.valid_token(ME))
        self.assertEqual(userbitable.get_write(r["id"])["status"], "waiting_auth")

    def test_denied(self):
        r = start()
        url = next(e for e in self.fake.sent[-1]["card"]["body"]["elements"] if e.get("element_id") == "odo_auth")["behaviors"][0]["default_url"]
        state = parse_qs(urlparse(url).query)["state"][0]
        userauth.handle_callback({"state": [state], "error": ["access_denied"]})
        self.assertEqual(userbitable.get_write(r["id"])["status"], "denied")

    def test_confirm_card_folds_multi_field_rows(self):
        """改行确认卡一行一个折叠块，一行、只改一个字段的也折"""
        give_token(ALL)
        r = start([{"record_id": "rec1", "fields": {"ERP订单号": "SD-001", "Tracking Number": "TN1"}},
                   {"record_id": "rec2", "fields": {"ERP订单号": "SD-002", "Tracking Number": "TN2"}, "label": "第二行"}])
        self.assertEqual(r["status"], "waiting_confirm", r)
        card = self.fake.card_text()
        self.assertEqual(card.count("collapsible_panel"), 2)
        for w in ("@kol_1", "第二行", "SD-002", "TN2"):
            self.assertIn(w, card)
        self.fake.sent.clear()
        start([UPDATES[0]])
        self.assertEqual(self.fake.card_text().count("collapsible_panel"), 1)

    def test_token_without_bitable_scope_asks_again(self):
        give_token(USER_SCOPES.split())
        r = start()
        self.assertEqual(r["status"], "waiting_auth")

    def test_confirm_card_then_write_and_verify(self):
        give_token(ALL)
        r = start()
        self.assertEqual(r["status"], "waiting_confirm")
        card = self.fake.card_text()
        self.assertIn("用你的身份改", card)
        self.assertIn("@kol_1", card)           # 没给 label 用主字段
        self.assertIn("第二行", card)
        self.assertIn("SD-OLD", card)           # 从什么改成什么
        self.assertIn("SD-002", card)
        self.assertIn("补ERP订单号", card)
        self.assertEqual(self.fake.writes(), [])

        # 别人点不算
        resp = click(r["confirm_message_id"], OTHER, "确认写入")
        self.assertIn("需要", resp["toast"]["content"])
        self.assertEqual(userbitable.get_write(r["id"])["status"], "waiting_confirm")

        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["ok_count"], 2)
        self.assertEqual(r["confirmed_by"], ME)
        self.assertEqual(self.fake.records["rec1"]["ERP订单号"], "SD-001")
        self.assertEqual(self.fake.records["rec2"]["ERP订单号"], "SD-002")
        self.assertEqual(len(self.fake.writes()), 1)
        # 成功时不另刷结果卡，原地更新原确认卡（变绿、去按钮）
        self.assertEqual(len(self.fake.sent), 1)
        self.assertEqual(r["result_message_id"], r["confirm_message_id"])
        card = self.fake.card_text()
        self.assertIn("已改好", card)
        self.assertIn("对得上", card)
        self.assertEqual(self.fake.sent[-1]["card"]["header"]["template"], "green")
        for w in ("读回", "核对", "联动"):   # 主人 11-24 第 8 条：不写成系统日志
            self.assertNotIn(w, card)
        self.assertEqual(r["result"]["side_effects"], [])  # 修改时间不算联动
        row = store.db().execute("SELECT open_id, updates, plan FROM user_writes WHERE id=?", (r["id"],)).fetchone()
        self.assertEqual(row["open_id"], ME)
        self.assertIn("SD-OLD", row["plan"])

    def test_cancel(self):
        give_token(ALL)
        r = start()
        click(r["confirm_message_id"], ME, "先不写")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "cancelled")
        self.assertEqual(self.fake.writes(), [])

    def test_side_effects_reported(self):
        give_token(ALL)
        r = start([{"record_id": "rec3", "fields": {"Tracking Number": "1Z999"}}],
                  notice="改 Tracking Number 会把发货时间改成当天、需发货改成已发货")
        self.assertIn("会把发货时间改成当天", self.fake.card_text())
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done")
        fields = sorted(s["field"] for s in r["result"]["side_effects"])
        self.assertEqual(fields, ["发货时间", "需发货"])
        # 主人 12-07：有表内自动化联动也写回原确认卡（橙色一行 + 明细），不另发一张
        self.assertEqual(len(self.fake.sent), 1)
        card = self.fake.card_text()
        self.assertEqual(self.fake.sent[0]["card"]["header"]["text_tag_list"][0]["text"]["content"], "已写入")
        self.assertIn("自动化顺手把", card)
        self.assertIn("已发货", card)
        self.assertNotIn("联动", card)

    def test_notice_must_be_one_line_about_this_write(self):
        give_token(ALL)
        for bad in ("第一段\n\n第二段", "我去找老周核对，可以吗？", "长" * (userbitable.NOTICE_MAX + 1)):
            with self.assertRaises(ValueError):
                start([{"record_id": "rec3", "fields": {"Tracking Number": "1Z999"}}], notice=bad)
            with self.assertRaises(ValueError):
                userbitable.user_bitable_add(ME, APP, TABLE, [{"fields": {"KOL": "新人"}}], ["KOL"], "加", "test.add",
                                             "Odo 是测试身份", notice=bad)
            with self.assertRaises(ValueError):
                userbitable.user_bitable_delete(ME, APP, TABLE, ["rec1"], "删", "test.del", "Odo 是测试身份", notice=bad)
        self.assertEqual(self.fake.sent, [])
        self.assertIsNone(userbitable.check_notice("  \n "))

    def test_notice_color_never_spans_lines(self):
        """11-30 以前存下的多段 notice 还可能重新发卡（先授权、后确认），每段各自一对标签"""
        md = userbitable._notice_md("第一段\n\n第二段\n第三段")
        for para in md.split("\n\n"):
            self.assertTrue(para.startswith("<font color='orange'>") and para.endswith("</font>"), para)
            self.assertNotIn("\n", para)
        self.assertEqual(md.count("**注意**"), 1)
        self.assertEqual(userbitable._notice_md("一句"), "<font color='orange'>**注意**：一句</font>")

    def test_conflict_rows_left_alone(self):
        give_token(ALL)
        r = start()
        self.fake.records["rec2"]["ERP订单号"] = "SD-SOMEONE"   # 确认之前被别人改了
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(self.fake.records["rec2"]["ERP订单号"], "SD-SOMEONE")
        self.assertEqual(self.fake.records["rec1"]["ERP订单号"], "SD-001")
        self.assertEqual([c["record_id"] for c in r["result"]["conflict"]], ["rec2"])

    def test_already_target_value_is_done_not_conflict(self):
        """在办那轮发了确认卡，回消息那轮先直接填好了同一格，她再点就报「被别人改过、没改成」"""
        give_token(ALL)
        r = start([UPDATES[0]])
        self.fake.records["rec1"]["ERP订单号"] = "SD-001"
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual((r["status"], r["ok_count"]), ("done", 1), r)
        self.assertEqual(self.fake.writes(), [])            # 不再写一遍，免得再触发表里的自动化
        self.assertEqual(r["result"]["conflict"], [])
        self.assertEqual(len(self.fake.sent), 1)
        card = self.fake.card_text()
        self.assertIn("已经是 SD-001", card)
        self.assertIn("不用再改", card)
        self.assertNotIn("被别人改过", card)
        self.assertEqual(self.fake.sent[-1]["card"]["header"]["template"], "green")

    def test_already_rows_mixed_with_written_and_conflict(self):
        give_token(ALL)
        r = start()
        self.fake.records["rec1"]["ERP订单号"] = "SD-001"       # 一行已经填好，另一行照写
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual((r["status"], r["ok_count"]), ("done", 2), r)
        self.assertEqual(r["result"]["written"], ["rec2"])
        self.assertIn("其中 1 行你点确认之前就填好了", self.fake.card_text())

    def test_already_row_plus_real_conflict(self):
        give_token(ALL)
        r = start()
        self.fake.records["rec1"]["ERP订单号"] = "SD-001"
        self.fake.records["rec2"]["ERP订单号"] = "SD-SOMEONE"
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "partial")
        self.assertEqual([c["record_id"] for c in r["result"]["conflict"]], ["rec2"])
        card = self.fake.card_text()
        self.assertIn("1 行之前就填好了", card)
        self.assertNotIn("改好 1 行", card)                 # 这次一格都没写，不说改好了
        self.assertEqual(self.fake.writes(), [])

    def test_mismatch_after_write(self):
        give_token(ALL)
        self.fake.drop_writes.add(("rec1", "ERP订单号"))
        r = start()
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "partial")
        self.assertEqual([m["record_id"] for m in r["result"]["mismatch"]], ["rec1"])
        self.assertIn("要看一下", self.fake.card_text())

    def test_unchanged_and_absent_skipped(self):
        give_token(ALL)
        r = start([{"record_id": "rec2", "fields": {"ERP订单号": "SD-OLD"}},
                   {"record_id": "recNOPE", "fields": {"ERP订单号": "X"}},
                   {"record_id": "rec4", "fields": {"ERP订单号": "SD-004"}}])
        self.assertEqual(r["row_count"], 1)
        self.assertEqual(r["plan"]["unchanged"], ["rec2"])
        self.assertEqual(r["plan"]["absent"], ["recNOPE"])
        self.assertIn("1 行已经是要改成的值", self.fake.card_text())
        self.assertIn("1 行在表里找不到", self.fake.card_text())

    def test_nothing_to_change(self):
        give_token(ALL)
        r = start([{"record_id": "rec2", "fields": {"ERP订单号": "SD-OLD"}}])
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.fake.sent, [])

    def test_unknown_or_readonly_field(self):
        give_token(ALL)
        r = start([{"record_id": "rec1", "fields": {"不存在": "x"}}])
        self.assertEqual(r["status"], "failed")
        self.assertIn("不存在", r["error"])
        r = start([{"record_id": "rec1", "fields": {"汇总": "x"}}])
        self.assertEqual(r["status"], "failed")
        self.assertIn("公式", r["error"])
        self.assertEqual(self.fake.sent, [])   # 本人还没参与过，不打扰

    def test_many_rows_summary_and_full_list(self):
        give_token(ALL)
        ups = [{"record_id": f"rec{i}", "fields": {"ERP订单号": f"SD-{i:03d}"}} for i in range(3, 18)]
        r = start(ups)
        self.assertEqual(r["row_count"], 15)
        card = self.fake.sent[-1]["card"]
        tags = [e["tag"] for e in card["body"]["elements"]]
        self.assertIn("collapsible_panel", tags)
        text = self.fake.card_text()
        self.assertIn("15 行从空填上", text)
        self.assertIn("完整清单（15 行）", text)
        self.assertIn("SD-017", text)

    def test_scope_error_from_api_asks_auth(self):
        give_token(ALL)
        self.fake.errors["/records/batch_get"] = 99991679
        r = start()
        self.assertEqual(r["status"], "waiting_auth")
        self.assertIn("需要你授权", self.fake.card_text())

    def test_no_table_permission_after_confirm_tells_user(self):
        give_token(ALL)
        r = start()
        self.fake.errors["/records/batch_update"] = 1254302
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "failed")
        self.assertIn("没有编辑权限", r["error"])
        self.assertIn("没有改成", self.fake.card_text())

    def test_token_expired_after_confirm_reauths_then_writes(self):
        give_token(ALL)
        r = start()
        store.db().execute("DELETE FROM user_tokens")
        store.db().commit()
        click(r["confirm_message_id"], ME, "确认写入")
        r = wait_status(r["id"], ["waiting_auth"])
        self.assertEqual(r["status"], "waiting_auth")
        give_token(ALL)
        userbitable.resume(ME)
        r = userbitable.get_write(r["id"])
        self.assertEqual(r["status"], "done")   # 已经确认过，不再问一遍
        self.assertEqual(len(self.fake.writes()), 1)

    def test_recover_running_only_verifies(self):
        give_token(ALL)
        r = start()
        self.fake.records["rec1"]["ERP订单号"] = "SD-001"   # 中断前写进去了一行
        store.db().execute("UPDATE user_writes SET status='running', confirmed_at=? WHERE id=?",
                           (store.now(), r["id"]))
        store.db().commit()
        userbitable.recover()
        r = userbitable.get_write(r["id"])
        self.assertEqual(self.fake.writes(), [])
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["result"]["verified"], ["rec1"])
        self.assertIn("没敢再写一遍", self.fake.card_text())

    def test_recover_closes_rows_never_started(self):
        """登记完还没读表就被重启打断，一直停在 pending"""
        give_token(ALL)
        r = start()
        boot = store.now()
        store.db().execute("UPDATE user_writes SET status='pending', confirm_message_id=NULL, created_at=? WHERE id=?", (boot - 5, r["id"]))
        store.db().commit()
        new = start([UPDATES[0]])
        store.db().execute("UPDATE user_writes SET status='pending', created_at=? WHERE id=?", (boot, new["id"]))   # 服务起来后刚来的
        store.db().commit()
        sent = len(self.fake.sent)
        userbitable.recover(boot)
        old = userbitable.get_write(r["id"])
        self.assertEqual((old["status"], old["error"]), ("failed", userbitable.LOST_START))
        self.assertTrue(old["finished_at"])
        self.assertEqual(userbitable.get_write(new["id"])["status"], "pending")
        self.assertEqual(self.fake.writes(), [])          # 不替它重写
        self.assertEqual(len(self.fake.sent), sent)       # 也不发卡打扰他

    def test_recover_confirmed_while_down(self):
        give_token(ALL)
        r = start()
        # serve 停着时点击已落库，但还没来得及写
        store.db().execute("UPDATE choice_cards SET status='chosen', chosen_index=0, chosen_label='确认写入', "
                           "chosen_value=?, operator=?, chosen_at=? WHERE message_id=?",
                           (json.dumps("confirm"), ME, store.now(), r["confirm_message_id"]))
        store.db().commit()
        userbitable.recover()
        self.assertEqual(userbitable.get_write(r["id"])["status"], "done")

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            start([])
        with self.assertRaises(ValueError):
            start([{"record_id": "x1", "fields": {"a": 1}}])
        with self.assertRaises(ValueError):
            start([{"record_id": "rec1", "fields": {}}])
        with self.assertRaises(ValueError):
            start(UPDATES + UPDATES[:1])


class TestCli(Base):
    def test_bitable_update_command(self):
        give_token(ALL)
        path = os.path.join(_TMP, "updates.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"updates": UPDATES}, f, ensure_ascii=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["bitable-update", "--user", ME, "--file", path, "--app", APP, "--table", TABLE,
                  "--reason", "补订单号", "--flow", "test.cli", "--identity", "Odo 是测试身份",
                  "--table-name", "客户跟进表-二部", "--settle", "0"])
        out = json.loads(buf.getvalue())
        self.assertEqual(out["status"], "waiting_confirm")
        self.assertNotIn("snapshot", json.dumps(out))
        self.assertIn("「客户跟进表-二部」", self.fake.card_text())
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["bitable-write", str(out["id"])])
        self.assertEqual(json.loads(buf.getvalue())["id"], out["id"])


class TestPlain(unittest.TestCase):
    def test_plain(self):
        p = userbitable.plain
        self.assertEqual(p([{"text": "ab", "type": "text"}, {"text": "c", "type": "text"}]), "abc")
        self.assertEqual(p(["A", "B"]), "A、B")
        self.assertEqual(p([{"name": "张三", "id": "ou_1"}]), "张三")
        self.assertEqual(p(3.0), "3")
        self.assertEqual(p(True), "是")
        self.assertEqual(p({"link": "https://x", "text": "x"}), "x")
        self.assertTrue(userbitable.same([{"text": "12", "type": "text"}], "12"))
        self.assertTrue(userbitable.same(12, "12.0"))
        self.assertTrue(userbitable.same(None, ""))

    def test_diff_show_append_and_long_prefix(self):
        old = "BX-1024\n补寄：BX-1025"
        new = old + "\n灯加寄：BX-1036"
        got = userbitable._diff_show(old, new, 1)
        self.assertIn("追加", got)
        self.assertIn("灯加寄：BX-1036", got)
        self.assertNotIn("… →", got)
        # 非分隔符结尾的变化（10→100、L212→L212A）不能误判成「追加 0 / 追加 A」
        self.assertEqual(userbitable._diff_show(10, 100, 2), "10 → 100")
        self.assertEqual(userbitable._diff_show("K-212", "K-212A", 1), "K-212 → K-212A")
        self.assertEqual(userbitable._diff_show("XSDS26113000001", "XSDS26113000001A", 1), "XSDS26113000001 → XSDS26113000001A")

    def test_change_block_one_field_per_line(self):
        # 一条记录一块，一个字段一行；空的直接写新值，改的旧值划掉
        r = {"label": "Hunter", "changes": [{"field": "SKU", "before": None, "after": "L312", "type": 1},
                                            {"field": "费用", "before": 4000, "after": 5500, "type": 2},
                                            {"field": "备注", "before": "旧备注", "after": None, "type": 1}]}
        lines = userbitable._change_block(r).split("\n")
        self.assertEqual(lines[0], "**Hunter**")
        self.assertEqual(lines[1], "<font color='grey'>SKU</font>　L312")
        self.assertIn("~~4000~~</font> → 5500", lines[2])
        self.assertIn("清空", lines[3])
        self.assertNotIn("空</font> →", userbitable._change_block(r))


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)


class TestPerson(Base):
    def test_person_field_verifies_by_open_id(self):
        """负责人写对了却报没改成，卡片上还是一串 open_id"""
        give_token(ALL)
        r = start([{"record_id": "rec3", "fields": {"负责人": [{"id": ME}]}}])
        self.assertIn("主人", self.fake.card_text())
        real = self.fake._out
        self.fake._out = lambda rec: {k: ([dict(p, name="主人", avatar_url="x") for p in v] if k == "负责人" and v else v)
                                      for k, v in real(rec).items()}
        click(r["confirm_message_id"], ME, "确认写入")
        self.assertEqual(wait_status(r["id"], userbitable.FINAL)["status"], "done")

    def test_same(self):
        self.assertFalse(userbitable.same([{"id": ME, "name": "甲"}], [{"id": OTHER}], 11))
        self.assertTrue(userbitable.same(["b", "a"], ["a", "b"], 4))
        self.assertFalse(userbitable.same(None, ["a"], 4))


ADD_ALL = ALL | set(userbitable.ADD_SCOPES.split())
NEW = [{"fields": {"KOL": "Tom’s Guide", "ERP订单号": "SD-9", "需发货": "需发货", "负责人": [{"id": ME}]}}]


def add(rows=NEW, unique=("KOL",), **kw):
    kw.setdefault("settle", 0)
    return userbitable.user_bitable_add(ME, APP, TABLE, rows, list(unique), "新客户样品", "test.flow", "Odo 是测试身份", **kw)


class TestAdd(Base):
    def creates(self):
        return [c for c in self.fake.calls if c[1].endswith("/records/batch_create")]

    def test_update_scope_only_asks_auth(self):
        """只有改表权限、没有加行权限：发授权卡片，不往下走"""
        give_token(ALL)
        r = add()
        self.assertEqual(r["status"], "waiting_auth")
        self.assertIn("加行", self.fake.card_text())

    def test_confirm_then_add_and_verify(self):
        give_token(ADD_ALL)
        r = add()
        self.assertEqual(r["status"], "waiting_confirm", r)
        card = self.fake.card_text()
        for w in ("加 1 行：Tom’s Guide", "Tom’s Guide", "SD-9", "主人", "新客户样品"):
            self.assertIn(w, card)
        self.assertEqual(self.creates(), [])
        click(r["confirm_message_id"], OTHER, "确认加行")
        self.assertEqual(userbitable.get_write(r["id"])["status"], "waiting_confirm")
        click(r["confirm_message_id"], ME, "确认加行")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(len(self.creates()), 1)
        self.assertEqual(r["plan"]["rows"][0]["record_id"], r["result"]["written"][0])
        self.assertEqual(len(self.fake.sent), 1)
        self.assertIn("已加好", self.fake.card_text())
        self.assertEqual(self.fake.writes(), [])

    def test_many_rows_fold(self):
        """加行确认卡一行一个折叠块，标题是名字，一行也折"""
        give_token(ADD_ALL)
        two = NEW + [{"fields": {"KOL": "Jane Doe", "ERP订单号": "SD-10", "需发货": "需发货", "负责人": [{"id": ME}]}}]
        r = add(rows=two)
        self.assertEqual(r["status"], "waiting_confirm", r)
        card = self.fake.card_text()
        self.assertEqual(card.count("collapsible_panel"), 2)
        for w in ("加 2 行：Tom’s Guide、Jane Doe", "Tom’s Guide", "Jane Doe", "SD-10"):
            self.assertIn(w, card)
        self.fake.sent.clear()
        give_token(ADD_ALL)
        add()
        self.assertEqual(self.fake.card_text().count("collapsible_panel"), 1)

    def test_cancel(self):
        give_token(ADD_ALL)
        r = add()
        click(r["confirm_message_id"], ME, "先不加")
        self.assertEqual(wait_status(r["id"], userbitable.FINAL)["status"], "cancelled")
        self.assertEqual(self.creates(), [])

    def test_duplicate_before_confirm(self):
        """大小写、弯直引号、空格不同也算同一个"""
        give_token(ADD_ALL)
        self.fake.records["rec5"]["KOL"] = "tom's  guide"
        r = add()
        self.assertEqual(r["status"], "failed")
        self.assertIn("rec5", r["error"])
        self.assertEqual(self.fake.sent, [])

    def test_duplicate_appears_after_card(self):
        give_token(ADD_ALL)
        r = add()
        self.fake.records["rec5"]["KOL"] = "Tom's Guide"
        click(r["confirm_message_id"], ME, "确认加行")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(self.creates(), [])
        self.assertIn("已经有了", self.fake.card_text())
        self.assertNotIn("bitable-update", self.fake.card_text())
        self.assertNotIn("rec5", self.fake.card_text())

    def test_bad_values_refused(self):
        give_token(ADD_ALL)
        for f, why in (({"需发货": "没有的选项"}, "没有这个选项"), ({"汇总": "x"}, "不能直接填"), ({"没这列": "x"}, "没有这个字段"),
                       ({"负责人": "小禾"}, "格式不对"), ({"发货时间": "2026-11-30"}, "格式不对")):
            r = add([{"fields": dict({"KOL": "新人"}, **f)}])
            self.assertEqual(r["status"], "failed", f)
            self.assertIn(why, r["error"])
        self.assertEqual(self.creates(), [])

    def test_unique_required(self):
        give_token(ADD_ALL)
        with self.assertRaises(ValueError):
            add(unique=())
        self.assertIn("查重字段", add([{"fields": {"ERP订单号": "X"}}])["error"])
        self.assertIn("有重复", add(NEW + NEW)["error"])
        with self.assertRaises(ValueError):
            add([{"record_id": "rec1", "fields": {"KOL": "x"}}])

    def test_mismatch_reported(self):
        give_token(ADD_ALL)
        self.fake.drop_new = {"ERP订单号"}
        r = add()
        click(r["confirm_message_id"], ME, "确认加行")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["result"]["mismatch"][0]["field"], "ERP订单号")
        self.assertIn("要看一下", self.fake.card_text())

    def test_interrupted_never_adds_twice(self):
        give_token(ADD_ALL)
        r = add()
        db = store.db()
        db.execute("UPDATE user_writes SET status='running', confirmed_at=1 WHERE id=?", (r["id"],))
        db.commit()
        userbitable.recover()
        self.assertEqual(userbitable.get_write(r["id"])["status"], "failed")
        self.assertEqual(self.creates(), [])

    def test_verify_error_then_reauth_only_verifies(self):
        give_token(ADD_ALL)
        r = add()
        self.fake.errors["batch_get"] = 99991679   # 加完、核对那步报缺权限
        click(r["confirm_message_id"], ME, "确认加行")
        self.assertEqual(wait_status(r["id"], ["waiting_auth"])["status"], "waiting_auth")
        userbitable.resume(ME)
        self.assertEqual(wait_status(r["id"], userbitable.FINAL)["status"], "done")
        self.assertEqual(len(self.creates()), 1)

    def test_command(self):
        give_token(ADD_ALL)
        path = os.path.join(_TMP, "add.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(NEW, f, ensure_ascii=False)
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["bitable-add", "--user", ME, "--file", path, "--unique", "KOL，ERP订单号", "--app", APP, "--table", TABLE,
                  "--reason", "新客户", "--flow", "test.flow", "--identity", "Odo 是测试身份"])
        self.assertEqual(json.loads(buf.getvalue())["status"], "waiting_confirm")


class BitableDeleteTest(Base):
    def test_delete_confirm_and_verify_empty(self):
        give_token(userbitable.DELETE_SCOPES.split())
        r = userbitable.user_bitable_delete(
            ME, APP, TABLE, [{"record_id": "rec1", "label": "重复行"}],
            "删掉复制产生的重复行", "test.del", "Odo 是测试身份", settle=0)
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertIn("rec1", self.fake.card_text())
        self.assertIn("rec1", self.fake.records)
        click(r["confirm_message_id"], ME, "确认删除")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done")
        self.assertNotIn("rec1", self.fake.records)
        self.assertEqual(r["result"]["verified"], ["rec1"])

    def test_delete_card_folds(self):
        """删除确认卡一行一个折叠块"""
        give_token(userbitable.DELETE_SCOPES.split())
        userbitable.user_bitable_delete(ME, APP, TABLE, ["rec1", "rec2"], "删重复", "test.del", "Odo 是测试身份", settle=0)
        card = self.fake.card_text()
        self.assertEqual(card.count("collapsible_panel"), 2)
        for w in ("删掉 2 行", "rec1", "rec2"):
            self.assertIn(w, card)

    def test_delete_cancel_keeps_row(self):
        give_token(userbitable.DELETE_SCOPES.split())
        r = userbitable.user_bitable_delete(
            ME, APP, TABLE, ["rec2"], "删重复", "test.del", "Odo 是测试身份", settle=0)
        click(r["confirm_message_id"], ME, "先不删")
        r = wait_status(r["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "cancelled")
        self.assertIn("rec2", self.fake.records)


class DeleteAuthLoopTest(Base):
    """删行要的 base:record:delete 当初没进 FULL_SCOPES，点完授权还缺，一张接一张发同样的卡。"""

    def _auth_url(self):
        return next(e for e in self.fake.sent[-1]["card"]["body"]["elements"]
                    if e.get("element_id") == "odo_auth")["behaviors"][0]["default_url"]


    def test_auth_card_asks_delete_and_resumes(self):
        give_token(ALL)
        r = userbitable.user_bitable_delete(ME, APP, TABLE, ["rec1"], "删测试行", "test.del", "Odo 是测试身份", settle=0)
        self.assertEqual(r["status"], "waiting_auth")
        q = parse_qs(urlparse(self._auth_url()).query)
        self.assertIn("base:record:delete", q["scope"][0].split())
        self.fake.granted = ALL | set(userbitable.DELETE_SCOPES.split())
        code, _ = userauth.handle_callback({"state": [q["state"][0]], "code": ["c"]})
        self.assertEqual(code, 200)
        self.assertEqual(wait_status(r["id"], ["waiting_confirm"])["status"], "waiting_confirm")

    def test_still_missing_after_auth_stops_instead_of_new_card(self):
        give_token(ALL)
        r = userbitable.user_bitable_delete(ME, APP, TABLE, ["rec1"], "删测试行", "test.del", "Odo 是测试身份", settle=0)
        self.assertEqual(r["status"], "waiting_auth")
        cards = len([m for m in self.fake.sent if m["to"] == ME])
        # 他点了授权，但拿到的令牌里还是没有删除权限（例如开放平台没开通）
        give_token(ALL | {"docs:doc:readonly"})
        userauth._clear_auth_cards(ME)
        userbitable.resume(ME)
        r = userbitable.get_write(r["id"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("base:record:delete", r["error"])
        self.assertEqual(len([m for m in self.fake.sent if m["to"] == ME]), cards)   # 没再给他发卡
        userbitable.resume(ME)
        self.assertEqual(len([m for m in self.fake.sent if m["to"] == ME]), cards)

    def test_unchanged_token_keeps_waiting_one_card(self):
        give_token(ALL)
        r = userbitable.user_bitable_delete(ME, APP, TABLE, ["rec1"], "删测试行", "test.del", "Odo 是测试身份", settle=0)
        cards = len(self.fake.sent)
        for _ in range(3):
            userbitable.resume(ME)
        self.assertEqual(userbitable.get_write(r["id"])["status"], "waiting_auth")
        self.assertEqual(len(self.fake.sent), cards)

    def test_refresh_same_scope_keeps_auth_card_mark(self):
        give_token(ALL)
        store.db().execute("UPDATE user_tokens SET expires_at=?", (store.now(),))
        store.db().commit()
        store.set_meta(f"auth_card:{ME}:", {"at": store.now(), "message_id": "om_x", "scope": "a"})
        self.fake.granted = ALL
        self.assertTrue(userauth.local_token(ME))
        self.assertTrue(store.get_meta(f"auth_card:{ME}:"))


if __name__ == "__main__":
    unittest.main()


class TestSaid(Base):
    """值是她那条消息里说的、只填空格或追加，直接写不发卡"""

    def setUp(self):
        super().setUp()
        give_token(ALL)

    def said(self, text, sender=ME, mid="om_said"):
        store.upsert_message({"message_id": mid, "chat_id": "oc_p", "msg_type": "text", "create_time": "1",
                              "sender": {"sender_type": "user", "id": sender},
                              "body": {"content": json.dumps({"text": text}, ensure_ascii=False)}})
        store.db().commit()
        return mid

    def test_她原话给的值_空格子直接写(self):
        mid = self.said("rec1 那行ERP订单号填 XSDS-777")
        r = wait_status(start([{"record_id": "rec1", "fields": {"ERP订单号": "XSDS-777"}}], said_message=mid)["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["confirmed_by"], f"msg:{mid}")
        self.assertEqual(self.fake.records["rec1"]["ERP订单号"], "XSDS-777")
        self.assertEqual(self.fake.sent, [])

    def test_加行_每格都是她说的_查重没撞上_直接加(self):
        give_token(ADD_ALL)
        mid = self.said("加一行 KOL Jane Doe，ERP订单号 SD-10")
        row = [{"fields": {"KOL": "Jane Doe", "ERP订单号": "SD-10"}}]
        r = wait_status(add(rows=row, said_message=mid)["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["confirmed_by"], f"msg:{mid}")
        self.assertEqual(self.fake.sent, [])
        r = add(rows=[{"fields": {"KOL": "Otto", "ERP订单号": "SD-11"}}], said_message=mid)   # 她没说过的
        self.assertEqual(r["status"], "waiting_confirm")

    def test_她没说过的值_别人说的_要盖掉已有的_照旧发卡(self):
        mid = self.said("ERP订单号填 XSDS-777")
        r = start([{"record_id": "rec1", "fields": {"ERP订单号": "XSDS-888"}}], said_message=mid)
        self.assertEqual(r["status"], "waiting_confirm")
        other = self.said("ERP订单号填 XSDS-777", sender=OTHER, mid="om_other")
        r = start([{"record_id": "rec1", "fields": {"ERP订单号": "XSDS-777"}}], said_message=other)
        self.assertEqual(r["status"], "waiting_confirm")
        r = start([{"record_id": "rec2", "fields": {"ERP订单号": "XSDS-777"}}], said_message=mid)   # rec2 已有 SD-OLD
        self.assertEqual(r["status"], "waiting_confirm")


class TestAsked(Base):
    """主人 12-13：她明确让补表的，值是系统里查来的，只加新行、填空格、往后追加，30 行以内直接写"""

    def setUp(self):
        super().setUp()
        give_token(ADD_ALL)

    def ask(self, text, sender=ME, mid="om_ask", ago=0):
        store.upsert_message({"message_id": mid, "chat_id": "oc_p", "msg_type": "text", "create_time": str((store.now() - ago) * 1000),
                              "sender": {"sender_type": "user", "id": sender},
                              "body": {"content": json.dumps({"text": text}, ensure_ascii=False)}})
        store.db().commit()
        return mid

    def rows(self, a, b):
        return [{"fields": {"KOL": f"客户{n}", "ERP订单号": f"SD-{n}"}} for n in range(a, b)]

    def test_补空格_追加_加行都直接写(self):
        mid = self.ask("把11月到现在的补了就行")
        r = wait_status(start([{"record_id": "rec1", "fields": {"ERP订单号": "XSDS-777"}},
                               {"record_id": "rec2", "fields": {"ERP订单号": "SD-OLD、XSDS-778"}}], asked_message=mid)["id"], userbitable.FINAL)
        self.assertEqual((r["status"], r["confirmed_by"]), ("done", f"asked:{mid}"), r)
        r = wait_status(add(rows=self.rows(0, 12), asked_message=mid)["id"], userbitable.FINAL)   # 超过 10 行也一次加
        self.assertEqual((r["status"], r["row_count"]), ("done", 12), r)
        self.assertEqual(self.fake.sent, [])

    def test_累计超过30行_发一张卡(self):
        mid = self.ask("把我erp里没补的都补到表里")
        self.assertEqual(add(rows=self.rows(0, 47), asked_message=mid)["status"], "waiting_confirm")
        self.assertEqual(wait_status(add(rows=self.rows(100, 125), asked_message=mid)["id"], userbitable.FINAL)["status"], "done")
        self.assertEqual(add(rows=self.rows(200, 206), asked_message=mid)["status"], "waiting_confirm")   # 拆开也算在一起
        card = json.dumps(self.fake.sent[0], ensure_ascii=False)
        self.assertIn("完整清单（47 行）", card)
        self.assertIn("客户46", card)

    def test_盖掉已有_接长单号_别人说的_没让补_说别动_太久的_照旧发卡(self):
        mid = self.ask("把单号都补上")
        one = [{"record_id": "rec1", "fields": {"ERP订单号": "XSDS-777"}}]
        for v in ("XSDS-1", "SD-OLD2"):
            self.assertEqual(start([{"record_id": "rec2", "fields": {"ERP订单号": v}}], asked_message=mid)["status"], "waiting_confirm", v)
        for n, kw in enumerate(({"text": "把单号都补上", "sender": OTHER}, {"text": "这单到哪了"}, {"text": "单号先不要补"},
                                {"text": "把单号都补上", "ago": 8 * 86400})):
            self.assertEqual(start(one, asked_message=self.ask(mid=f"om_n{n}", **kw))["status"], "waiting_confirm", kw)

    def test_分别登记不是别登记(self):
        """「分别登记在系统和表格」里的「别登记」被当成不让登记"""
        for t in ("把这条分别登记在系统和推广表", "SKU 和品名分别填充到 F 列和 G 列", "MT-01分别登记", "先分别登记一下"):
            self.assertTrue(msginfo.asked(self.ask(t), ME), t)
        for t in ("别登记", "先别填", "分别先别登记", "先分别别填", "分别不要登记", "分别暂时不登记", "分别登记，备注别填",
                  "这部分别登记", "评分别填", "这个别登记", "这类别填", "大区别填"):
            self.assertFalse(msginfo.asked(self.ask(t), ME), t)
        ok = "把这条分别登记在系统和推广表"
        self.assertFalse(msginfo.asked(self.ask(ok, sender=OTHER, mid="om_other"), ME))
        self.assertFalse(msginfo.asked(self.ask(ok, ago=8 * 86400, mid="om_old"), ME))
        mid = self.ask(ok, mid="om_ok")
        store.db().execute("UPDATE messages SET deleted=1 WHERE message_id=?", (mid,))
        self.assertFalse(msginfo.asked(mid, ME))
        store.db().execute("UPDATE messages SET deleted=0 WHERE message_id=?", (mid,))
        r = wait_status(add(rows=self.rows(0, 1), asked_message=mid)["id"], userbitable.FINAL)
        self.assertEqual((r["status"], self.fake.sent), ("done", []), r)

    def test_加行多的卡装得下(self):
        add(rows=[{"fields": {"KOL": f"客户{n}" + "长" * 40, "ERP订单号": f"SD-{n}" + "很长" * 60}} for n in range(100)])
        self.assertLess(len(json.dumps(self.fake.sent[0], ensure_ascii=False).encode()), 30000)


class TestRestore(Base):
    """Odo 写表带出来的自动化副作用（发货时间被改成当天），改回原值不再发卡"""

    def setUp(self):
        super().setUp()
        give_token(ALL)
        self.fake.records["rec3"]["发货时间"] = 1794913851043
        r = start([{"record_id": "rec3", "fields": {"Tracking Number": "1Z999"}}])
        click(r["confirm_message_id"], ME, "确认写入")
        self.assertEqual(wait_status(r["id"], userbitable.FINAL)["status"], "done")
        self.fake.sent.clear()

    def test_改回原值_不发卡(self):
        r = wait_status(start([{"record_id": "rec3", "fields": {"发货时间": 1794913851043}}])["id"], userbitable.FINAL)
        self.assertEqual(r["status"], "done", r)
        self.assertTrue(r["confirmed_by"].startswith("restore:user_writes#"))
        self.assertEqual(self.fake.records["rec3"]["发货时间"], 1794913851043)
        self.assertEqual(self.fake.sent, [])

    def test_改成别的值_或改别的行_照旧发卡(self):
        r = start([{"record_id": "rec3", "fields": {"发货时间": 1790000000000}}])
        self.assertEqual(r["status"], "waiting_confirm")
        self.fake.records["rec4"]["发货时间"] = 1763856000000
        r = start([{"record_id": "rec4", "fields": {"发货时间": 1794913851043}}])
        self.assertEqual(r["status"], "waiting_confirm")
