"""以本人身份建多维表格自动化：授权 → 查重 → 确认 → 建、开启、读回。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import tempfile
import unittest

os.environ.setdefault("ODO_DATA_DIR", tempfile.mkdtemp(prefix="odo-test-"))
os.environ["FEISHU_APP_ID"] = "cli_test"
os.environ["FEISHU_APP_SECRET"] = "secret_test"

from odo import choices, feishu, store, userworkflow  # noqa: E402
from odo import userauth as _ua  # noqa: E402
from odo.config import WORKFLOW_SCOPES  # noqa: E402

_ua.AUTH_RELAY = ""
ME, OTHER, APP = "ou_me", "ou_other", "app_wf"

WF = {"title": "待签回→待发货 记合作日期", "steps": [
    {"id": "trig", "type": "SetRecordTrigger", "next": "set", "data": {
        "table_name": "客户跟进表",
        "record_watch_info": [{"field_name": "内容进度", "operator": "is",
                               "value": [{"value_type": "option", "value": {"name": "待签回"}}]}],
        "field_watch_info": [{"field_name": "内容进度", "operator": "is",
                              "value": [{"value_type": "option", "value": {"name": "待发货"}}]}]}},
    {"id": "set", "type": "SetRecordAction", "next": None, "data": {
        "table_name": "客户跟进表", "max_set_record_num": 1, "ref_info": {"step_id": "trig"},
        "field_values": [{"field_name": "合作日期", "value": [{"value_type": "date", "value": "today"}]}]}}]}


class Resp:
    def __init__(self, data):
        self.data, self.status_code, self.text = data, 200, json.dumps(data)

    def json(self):
        return self.data


class Fake:
    app_id = "cli_test"

    def __init__(self):
        self.session = self
        self.sent, self.calls, self.workflows = [], [], []
        self.recalled, self.reject = [], None   # reject：建的时候飞书回的报错
        self.tables = {"客户跟进表": [
            {"field_name": "内容进度", "type": 3, "property": {"options": [
                {"id": "o1", "name": "待签回"}, {"id": "o2", "name": "待发货"}, {"id": "o3", "name": "待收货"}]}},
            {"field_name": "合作日期", "type": 5}, {"field_name": "运单号", "type": 1}]}
        self.drop = ()   # 飞书读回时丢掉的 trigger data key（实际会丢 record_watch_info）

    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        n = len(self.sent) + 1
        self.sent.append({"to": receive_id, "card": json.loads(content), "message_id": f"om_{n}"})
        return {"message_id": f"om_{n}", "chat_id": "oc_p2p"}

    def update_card(self, message_id, content):
        return {}

    def recall_message(self, message_id):
        self.recalled.append(message_id)
        return {}

    def post(self, url, json=None, timeout=None):
        return self.request("POST", url, json=json)

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.split("/open-apis", 1)[1]
        self.calls.append((method, path, json))
        base = f"/base/v3/bases/{APP}/workflows"
        tb = f"/bitable/v1/apps/{APP}/tables"
        if path.startswith(tb) and self.tables is None:
            return Resp({"code": 1254302, "msg": "no permission"})
        if path == tb:
            return Resp({"code": 0, "data": {"items": [{"name": n, "table_id": f"tbl{i}"}
                                                       for i, n in enumerate(self.tables)], "has_more": False}})
        for i, n in enumerate(self.tables or ()):
            if path == f"{tb}/tbl{i}/fields":
                return Resp({"code": 0, "data": {"items": self.tables[n], "has_more": False}})
        if method == "POST" and path == base and self.reject:
            return Resp(self.reject)
        if path == base + "/list":
            return Resp({"code": 0, "data": {"items": [{"workflow_id": w["workflow_id"], "title": w["title"],
                                                         "status": w["status"]} for w in self.workflows],
                                              "has_more": False}})
        if method == "POST" and path == base:
            w = dict(self._store(json), workflow_id=f"wkf{len(self.workflows) + 1}", status="disabled")
            self.workflows.append(w)
            return Resp({"code": 0, "data": {"workflow_id": w["workflow_id"]}})
        for w in self.workflows:
            if path == f"{base}/{w['workflow_id']}/enable":
                w["status"] = "enabled"
                return Resp({"code": 0, "data": {}})
            if path == f"{base}/{w['workflow_id']}/disable":
                w["status"] = "disabled"
                return Resp({"code": 0, "data": {}})
            if path == f"{base}/{w['workflow_id']}" and method == "PUT":
                w.update(self._store(json))
                return Resp({"code": 0, "data": {}})
            if path == f"{base}/{w['workflow_id']}":
                return Resp({"code": 0, "data": w})
        return Resp({"code": 404, "msg": f"fake: {method} {path}"})

    def _store(self, body):
        body = json.loads(json.dumps(body))
        for st in body.get("steps") or []:
            for k in self.drop:
                (st.get("data") or {}).pop(k, None)
        return body

    def card_text(self, i=-1):
        return json.dumps(self.sent[i]["card"], ensure_ascii=False)


def give_token(scopes):
    store.db().execute("DELETE FROM user_tokens")
    store.db().execute(
        "INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
        "VALUES(?,?,?,?,?,?,?)", (ME, "u", "r", store.now() + 7200, store.now() + 86400, " ".join(scopes), store.now()))
    store.db().commit()


def click(message_id, operator, label):
    row = store.db().execute("SELECT options FROM choice_cards WHERE message_id=?", (message_id,)).fetchone()
    i = [o["label"] for o in json.loads(row["options"])].index(label)
    choices.handle_action({"action": {"value": {"odo": "choice", "i": i}}, "operator": {"open_id": operator},
                           "context": {"open_message_id": message_id}})
    choices._after_chosen(message_id)


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        feishu._client = self.fake
        userworkflow.BASE_WORKFLOW_ON = True
        db = store.db()
        for t in ("user_tokens", "user_workflows", "choice_cards", "card_actions", "sends", "auth_states"):
            db.execute(f"DELETE FROM {t}")
        db.execute("DELETE FROM meta WHERE key LIKE 'auth_card:%'")
        db.commit()
        self._thread = choices.threading.Thread
        choices.threading.Thread = _NoThread   # 点卡片后的处理在本线程同步跑，方便断言

    def tearDown(self):
        choices.threading.Thread = self._thread

    def start(self, **kw):
        return userworkflow.user_workflow_create(ME, APP, dict(WF), "内容进度从待签回改成待发货时，合作日期记成当天",
                                                 "小禾要记协议和地址齐了的日子", "test.wf", "签名", **kw)


class _NoThread:
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        pass   # click() 里手动调 _after_chosen


class TestFlow(Base):
    def test_off_until_platform_enabled(self):
        userworkflow.BASE_WORKFLOW_ON = False
        with self.assertRaises(ValueError):
            self.start()

    def test_no_token_sends_auth_card(self):
        r = self.start()
        self.assertEqual(r["status"], "waiting_auth")
        self.assertIn("建自动化", self.fake.card_text())
        self.assertFalse(self.fake.workflows)

    def test_confirm_creates_enables_reads_back(self):
        give_token(WORKFLOW_SCOPES.split())
        r = self.start()
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertIn("待签回", self.fake.card_text())
        self.assertFalse(self.fake.workflows)
        click(r["confirm_message_id"], OTHER, "确认建")   # 别人点不算
        self.assertEqual(userworkflow.get(r["id"])["status"], "waiting_confirm")
        click(r["confirm_message_id"], ME, "确认建")
        r = userworkflow.get(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["result"]["status"], "enabled")
        w = self.fake.workflows[0]
        self.assertEqual(w["client_token"], f"odo-wf-{r['id']}")
        self.assertEqual(w["steps"][0]["data"]["record_watch_info"][0]["value"][0]["value"]["name"], "待签回")
        self.assertIn("建好了", self.fake.card_text())

    def test_no_enable(self):
        give_token(WORKFLOW_SCOPES.split())
        r = self.start(enable=False)
        click(r["confirm_message_id"], ME, "确认建")
        self.assertEqual(userworkflow.get(r["id"])["result"]["status"], "disabled")

    def test_same_title_not_created_twice(self):
        give_token(WORKFLOW_SCOPES.split())
        self.fake.workflows.append({"workflow_id": "wkf9", "title": WF["title"], "status": "enabled"})
        r = self.start()
        self.assertEqual(r["status"], "failed")
        self.assertIn("同名", r["error"])
        self.assertEqual(len(self.fake.workflows), 1)

    def test_cancel(self):
        give_token(WORKFLOW_SCOPES.split())
        r = self.start()
        click(r["confirm_message_id"], ME, "先不建")
        self.assertEqual(userworkflow.get(r["id"])["status"], "cancelled")
        self.assertFalse(self.fake.workflows)

    def test_auth_then_resume(self):
        r = self.start()
        give_token(WORKFLOW_SCOPES.split())
        userworkflow.resume(ME)
        self.assertEqual(userworkflow.get(r["id"])["status"], "waiting_confirm")

    def test_bad_body(self):
        give_token(WORKFLOW_SCOPES.split())
        bad = dict(WF, steps=[dict(WF["steps"][0], next="nope"), WF["steps"][1]])
        with self.assertRaises(ValueError):
            userworkflow.user_workflow_create(ME, APP, bad, "x", "y", "f", "i")
        with self.assertRaises(ValueError):
            userworkflow.user_workflow_create(ME, APP, dict(WF, steps=WF["steps"][::-1]), "x", "y", "f", "i")


# 12-04 改后的写法：触发只看改成待收货，附加条件「合作日期为空」才填
WF2 = {"title": "内容进度改成待收货且合作日期为空时记当天", "steps": [
    {"id": "trig", "type": "SetRecordTrigger", "next": "set", "data": {
        "table_name": "客户跟进表",
        "field_watch_info": [{"field_name": "内容进度", "operator": "is",
                              "value": [{"value_type": "option", "value": {"name": "待收货"}}]}],
        "condition_list": [{"conjunction": "and", "conditions": [
            {"field_name": "合作日期", "operator": "isEmpty", "value": []}]}]}},
    WF["steps"][1]]}


class TestReadBack(Base):
    def test_lost_condition_fails_and_disables(self):
        give_token(WORKFLOW_SCOPES.split())
        self.fake.drop = ("record_watch_info",)
        r = self.start()
        click(r["confirm_message_id"], ME, "确认建")
        r = userworkflow.get(r["id"])
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("修改前的值", r["error"])
        self.assertIn("关掉", r["error"])
        self.assertEqual(self.fake.workflows[0]["status"], "disabled")
        self.assertEqual(r["result"]["status"], "disabled")
        self.assertIn("没建成", self.fake.card_text())

    def test_lost_parts(self):
        sent = WF["steps"]
        self.assertEqual(userworkflow.lost_parts(sent, json.loads(json.dumps(sent))), [])
        back = json.loads(json.dumps(sent))
        back[0]["data"].pop("record_watch_conjunction", None)   # 组合方式省掉不算
        back[0]["data"]["trigger_control_list"] = None
        self.assertEqual(userworkflow.lost_parts(sent, back), [])
        del back[1]
        self.assertEqual(len(userworkflow.lost_parts(sent, back)), 1)


def trigger(field, value, conditions=()):
    """改 WF 的触发那一步：监听 field 改成 value，附加条件 conditions。"""
    wf = json.loads(json.dumps(WF))
    wf["steps"][0]["data"] = {"table_name": "客户跟进表",
                              "field_watch_info": [{"field_name": field, "operator": "is", "value": [value]}],
                              "condition_list": [{"conjunction": "and", "conditions": list(conditions)}]}
    return wf


REJECT = {"code": 800004006, "msg": "step step_1 validate error: valueType 'text' not allowed for fieldType '3'"}


class TestPrecheck(Base):
    """单选列「已收货」写成 text，点完确认飞书才拒收，英文报错原样发给了对方。"""
    def setUp(self):
        super().setUp()
        give_token(WORKFLOW_SCOPES.split())

    def create(self, wf):
        return userworkflow.user_workflow_create(ME, APP, wf, "做什么", "为什么", "test.wf", "☁️ Odo~")

    def test_select_text_becomes_option(self):
        wf = trigger("内容进度", {"value_type": "text", "value": "待收货"}, [
            {"field_name": "内容进度", "operator": "is", "value": [{"value_type": "text", "value": "待签回"}]},
            {"field_name": "运单号", "operator": "is", "value": [{"value_type": "text", "value": "DA1"}]}])
        r = self.create(wf)
        self.assertEqual(r["status"], "waiting_confirm", r)
        click(r["confirm_message_id"], ME, "确认建")
        data = self.fake.workflows[0]["steps"][0]["data"]
        self.assertEqual(data["field_watch_info"][0]["value"], [{"value_type": "option", "value": {"name": "待收货"}}])
        c = data["condition_list"][0]["conditions"]
        self.assertEqual(c[0]["value"], [{"value_type": "option", "value": {"name": "待签回"}}])
        self.assertEqual(c[1]["value"], [{"value_type": "text", "value": "DA1"}])   # 文本列不动

    def test_mismatch_sends_no_card(self):
        for wf, want in ((trigger("内容进度", {"value_type": "text", "value": "已收货"}), "待收货"),
                         (trigger("发货状态", {"value_type": "text", "value": "已收货"}), "发货状态")):
            r = self.create(wf)
            self.assertEqual(r["status"], "failed")
            self.assertIn(want, r["error"])
        self.assertFalse(self.fake.sent)

    def test_unknown_table(self):
        wf = json.loads(json.dumps(WF))
        wf["steps"][0]["data"]["table_name"] = "没这张表"
        self.assertIn("没这张表", self.create(wf)["error"])

    def test_unreadable_table_does_not_block(self):
        self.fake.tables = None
        self.assertEqual(self.create(dict(WF))["status"], "waiting_confirm")


class TestFailureCard(Base):
    def setUp(self):
        super().setUp()
        give_token(WORKFLOW_SCOPES.split())

    def run_one(self, reject=None):
        self.fake.reject = reject
        r = self.start()
        click(r["confirm_message_id"], ME, "确认建")
        return userworkflow.get(r["id"])

    def test_raw_error_not_on_card(self):
        r = self.run_one(REJECT)
        self.assertEqual(r["status"], "failed")
        self.assertIn("800004006", r["error"])
        self.assertNotIn("800004006", self.fake.card_text())
        self.assertNotIn("valueType", self.fake.card_text())
        self.assertIn("没办成", self.fake.card_text())

    def test_success_recalls_earlier_failures_only(self):
        a, b = self.run_one(REJECT), self.run_one(REJECT)
        self.assertFalse(self.fake.recalled)
        other = store.db().execute(
            "INSERT INTO user_workflows(open_id, app_token, title, status, result_message_id) VALUES(?,?,?,?,?)",
            (ME, APP, "另一条", "failed", "om_other"))
        self.assertTrue(other.lastrowid)
        ok = self.run_one()
        self.assertEqual(ok["status"], "done", ok)
        self.assertEqual(self.fake.recalled, [a["result_message_id"], b["result_message_id"]])
        self.assertNotIn(ok["result_message_id"], self.fake.recalled)
        userworkflow._recall_failures(userworkflow._row(ok["id"]))   # 撤过的不再撤
        self.assertEqual(len(self.fake.recalled), 2)

    def test_recall_error_keeps_success(self):
        self.run_one(REJECT)

        def boom(_):
            raise RuntimeError("超过时间撤不了")
        self.fake.recall_message = boom
        self.assertEqual(self.run_one()["status"], "done")


class TestUpdateDisable(Base):
    def setUp(self):
        super().setUp()
        give_token(WORKFLOW_SCOPES.split())
        self.fake.workflows.append(dict(json.loads(json.dumps(WF)), workflow_id="wkf1", status="enabled"))

    def update(self, body=WF2, wid="wkf1", **kw):
        return userworkflow.user_workflow_update(ME, APP, wid, dict(body), "改成待收货且合作日期为空时记当天",
                                                 "拍摄中退回待收货把旧日期覆盖了", "test.wf", "签名", **kw)

    def test_update_confirm_puts_and_reads_back(self):
        r = self.update()
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertIn("改自动化「", self.fake.card_text())
        self.assertFalse([c for c in self.fake.calls if c[0] == "PUT"])
        click(r["confirm_message_id"], ME, "确认改")
        r = userworkflow.get(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["action"], "update")
        w = self.fake.workflows[0]
        self.assertEqual(w["title"], WF2["title"])
        self.assertEqual(w["steps"][0]["data"]["condition_list"][0]["conditions"][0]["operator"], "isEmpty")
        self.assertNotIn("client_token", w)
        self.assertEqual(len(self.fake.workflows), 1)
        self.assertIn("改好了", self.fake.card_text())

    def test_update_lost_condition_disables(self):
        self.fake.drop = ("condition_list",)
        r = self.update()
        click(r["confirm_message_id"], ME, "确认改")
        r = userworkflow.get(r["id"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("附加条件", r["error"])
        self.assertEqual(self.fake.workflows[0]["status"], "disabled")

    def test_update_missing_target(self):
        r = self.update(wid="wkf404")
        self.assertEqual(r["status"], "failed")
        self.assertIn("没找到", r["error"])

    def test_update_title_clash(self):
        self.fake.workflows.append({"workflow_id": "wkf2", "title": WF2["title"], "status": "enabled"})
        r = self.update()
        self.assertEqual(r["status"], "failed")
        self.assertIn("同名", r["error"])

    def test_bad_id(self):
        with self.assertRaises(ValueError):
            self.update(wid="123")

    def test_disable(self):
        r = userworkflow.user_workflow_disable(ME, APP, "wkf1", "先停用，规则有误", "test.wf", "签名")
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertEqual(r["title"], WF["title"])
        self.assertIn("关掉自动化「", self.fake.card_text())
        self.assertEqual(self.fake.workflows[0]["status"], "enabled")
        click(r["confirm_message_id"], ME, "确认关")
        r = userworkflow.get(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(self.fake.workflows[0]["status"], "disabled")
        self.assertIn("关掉了", self.fake.card_text())

    def test_disable_cancel(self):
        r = userworkflow.user_workflow_disable(ME, APP, "wkf1", "先停用", "test.wf", "签名")
        click(r["confirm_message_id"], ME, "先不关")
        self.assertEqual(userworkflow.get(r["id"])["status"], "cancelled")
        self.assertEqual(self.fake.workflows[0]["status"], "enabled")


if __name__ == "__main__":
    unittest.main()
