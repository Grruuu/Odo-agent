"""飞书表格的通用口子（larkrun.py）：谁的身份、哪些要确认、存原样、读回、断了怎么接。"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("ODO_DATA_DIR", tempfile.mkdtemp(prefix="odo-test-"))
os.environ["FEISHU_APP_ID"] = "cli_test"
os.environ["FEISHU_APP_SECRET"] = "secret_test"

from odo import choices, drain, feishu, guard, larkrun, policy, store  # noqa: E402
from odo import userauth as _ua  # noqa: E402
from odo.config import LARK_SCOPES  # noqa: E402

_ua.AUTH_RELAY = ""
ME, OTHER, ASK = "ou_me", "ou_other", "om_ask"
B, T = "bascnTOKENTOKENTOKENTOKEN", "tbl1"
BT = ["--base-token", B, "--table-id", T]
S = ["--spreadsheet-token", "shtTOKENTOKENTOKENTOKEN", "--sheet-id", "s1"]
ALL = larkrun.FULL_SCOPES.split()


class Feishu:
    app_id = "cli_test"

    def __init__(self):
        self.session, self.sent, self.updated = self, [], []

    def send_message(self, receive_id, msg_type, content, receive_id_type="chat_id", uuid=None):
        self.sent.append({"to": receive_id, "card": json.loads(content), "message_id": f"om_card{len(self.sent) + 1}"})
        return {"message_id": self.sent[-1]["message_id"], "chat_id": "oc_p2p"}

    def update_card(self, message_id, content, **k):
        self.updated.append((message_id, content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)))
        return {}

    def recall_message(self, message_id):
        return {}

    def get_message(self, message_id):
        return None

    def request(self, *a, **k):
        raise AssertionError("不该直接调飞书")

    get = post = request

    def text(self, i=-1):
        return json.dumps(self.sent[i]["card"], ensure_ascii=False)


class Lark:
    """假的 lark-cli：一张多维表 + 一张电子表格"""
    def __init__(self):
        self.calls, self.errors = [], {}     # errors：命令 → 报错（列表的话依次用）
        self.fields = {"fld1": {"id": "fld1", "name": "型号", "type": "select", "options": [{"name": "A1"}, {"name": "B2"}]},
                       "fld2": {"id": "fld2", "name": "备注", "type": "text"}}
        self.rows = {"rec1": {"型号": "A1", "备注": "急"}, "rec2": {"型号": "B2", "备注": None}}
        self.views = {"vew1": {"id": "vew1", "name": "全部", "visible": ["型号", "备注"]}}
        self.cells, self.noop, self.on = "9", set(), {}

    def exec(self, argv, token):
        dom, cmd = argv[1], argv[2]
        f = dict(a.partition("=")[::2] for a in argv[3:] if "=" in a)
        dry = "--dry-run" in argv
        self.calls.append((cmd, f, dry, "--yes" in argv, token))
        assert argv[argv.index("--as") + 1] == "user"
        err = self.errors.get(cmd)
        if isinstance(err, list) and not dry:
            err = err.pop(0) if err else None
        if err and not dry:
            return 1, "", json.dumps({"ok": False, "error": err})
        if dry:
            return 0, json.dumps({"ok": True, "data": {"api": [{"method": "POST"}]}}), ""
        if cmd in self.on:
            self.on.pop(cmd)()
        d = getattr(self, dom)(cmd, f)
        if d is None:
            return 1, "", json.dumps({"ok": False, "error": {"type": "api", "code": 800004135 + 1, "message": "not_found"}})
        return 0, "Tip: 用 --format\n" + json.dumps({"ok": True, "data": d}), ""

    def _f(self, k):
        return next((x for x in self.fields.values() if k in (x["id"], x["name"])), None)

    def _v(self, k):
        return next((x for x in self.views.values() if k in (x["id"], x["name"])), None)

    def base(self, cmd, f):
        fid, vid = f.get("--field-id"), f.get("--view-id")
        if cmd == "+base-get":
            return {"base": {"name": "项目跟进", "url": "https://x/base/1"}}
        if cmd == "+table-list":
            return {"tables": [{"id": T, "name": "项目"}]}
        if cmd == "+field-get":
            return {"field": dict(self._f(fid))} if self._f(fid) else None
        if cmd == "+record-list":
            n = self._f(fid)["name"] if fid else None
            off = int(f.get("--offset", 0))
            ids = list(self.rows)[off:off + 200]
            return {"data": [[self.rows[i].get(n)] if n else list(self.rows[i].values()) for i in ids], "record_id_list": ids,
                    "has_more": off + 200 < len(self.rows), "rev": len(self.calls)}
        if cmd == "+field-create":
            i = f"fld{len(self.fields) + 7}"
            self.fields[i] = dict(json.loads(f["--json"]), id=i)
            return {"field": self.fields[i]}
        if cmd == "+field-update":
            if cmd not in self.noop:
                self._f(fid).update(json.loads(f["--json"]))
            return {"updated": True}
        if cmd == "+field-delete":
            self.fields.pop(self._f(fid)["id"])
            return {"deleted": True}
        if cmd == "+view-create":
            i = f"vew{len(self.views) + 1}"
            self.views[i] = {"id": i, "name": json.loads(f["--json"])["name"], "visible": []}
            return {"views": [self.views[i]]}
        if cmd == "+view-get":
            return {"view": {"id": self._v(vid)["id"], "name": self._v(vid)["name"]}} if self._v(vid) else None
        if cmd == "+view-get-visible-fields":
            return {"visible_fields": list(self._v(vid)["visible"])}
        if cmd == "+view-set-visible-fields":
            self._v(vid)["visible"] = json.loads(f["--json"])["visible_fields"]
            return {}
        if cmd == "+table-create":
            return {"table": {"table_id": "tblNEW", "default_view_id": "vewNEW"}}
        if cmd == "+record-batch-create":
            return {"record_id_list": ["recN"]}
        raise AssertionError(cmd)

    def sheets(self, cmd, f):
        if cmd == "+workbook-info":
            return {"title": "调拨表", "sheets": [{"sheet_id": "s1", "sheet_name": "12月"}]}
        if cmd == "+history-list":
            return {"minor_histories": [{"history_version_id": "7"}]}
        if cmd == "+cells-get":
            return {"ranges": [{"cells": [[{"value": self.cells}]]}]}
        if cmd == "+csv-get":
            return {"annotated_csv": f"[row=1] 单号,数量\n[row=2] A1,{self.cells}\n[row=3] ,"}
        if cmd == "+cells-set":
            self.cells = str(json.loads(f["--cells"])[0][0]["value"])
            return {"updated_cells_count": 1}
        if cmd == "+dim-delete":
            self.cells = "删了"
            return {}
        raise AssertionError(cmd)

    def ran(self, cmd):
        return [c for c in self.calls if c[0] == cmd and not c[2]]


def step(cmd, *rest, say="改一下", dom="base", at=None):
    return {"say": say, "args": [dom, cmd, *(at if at is not None else BT), *rest]}


ADD_VIEW = step("+view-create", "--json", '{"name":"只看B2"}', say="加视图「只看B2」")
DEL = step("+field-delete", "--field-id", "备注", say="删掉「备注」列")
OPT = step("+field-update", "--field-id", "型号", "--json", '{"name":"型号","type":"select","options":[{"name":"A1"}]}', say="型号 去掉 B2")


class Base(unittest.TestCase):
    def setUp(self):
        self.fs, self.lark = Feishu(), Lark()
        feishu._client = self.fs
        for p in (mock.patch.object(larkrun, "_exec", self.lark.exec), mock.patch.object(larkrun, "_bin", lambda: "lark-cli"),
                  mock.patch.object(larkrun, "SETTLE", 0), mock.patch.object(larkrun, "RETRY", (0, 0, 0)),
                  mock.patch.object(drain, "_draining", False)):
            p.start()
            self.addCleanup(p.stop)
        db = store.db()
        for t in ("user_tokens", "lark_runs", "choice_cards", "card_actions", "sends", "auth_states", "messages"):
            db.execute(f"DELETE FROM {t}")
        db.execute("DELETE FROM meta WHERE key LIKE 'auth_card:%'")
        db.commit()
        self.say("帮我把备注列删了")
        self.token(ALL)

    def say(self, text, mid=ASK, who=ME, days=0, deleted=0, kind="user"):
        store.db().execute("INSERT OR REPLACE INTO messages(message_id, chat_id, msg_type, content, sender_type, sender_id, create_time, deleted) "
                           "VALUES(?,?,?,?,?,?,?,?)", (mid, "oc_p2p", "text", json.dumps({"text": text}), kind, who, (store.now() - days * 86400) * 1000, deleted))
        store.db().commit()

    def token(self, scopes):
        store.db().execute("DELETE FROM user_tokens")
        if scopes is not None:
            store.db().execute("INSERT INTO user_tokens(open_id, access_token, refresh_token, expires_at, refresh_expires_at, scope, updated_at) "
                               "VALUES(?,?,?,?,?,?,?)", (ME, "u-tok", "r", store.now() + 7200, store.now() + 86400, " ".join(scopes), store.now()))
        store.db().commit()

    def run_(self, *steps, mid=ASK, title="项目跟进删掉「备注」列", **k):
        return larkrun.run(ME, mid, {"title": title, "steps": list(steps)}, "他让删的", "odo.test", "Odo", **k)

    def click(self, rid, label, who=ME):
        mid = larkrun.get(rid)["confirm_message_id"]
        opts = json.loads(store.db().execute("SELECT options FROM choice_cards WHERE message_id=?", (mid,)).fetchone()[0])
        real = choices._after_chosen
        with mock.patch.object(choices, "_after_chosen", lambda m: None):      # 线上是点卡回调另起线程办，这里同步办一次
            choices.handle_action({"action": {"value": {"odo": "choice", "i": [o["label"] for o in opts].index(label)}},
                                   "operator": {"open_id": who}, "context": {"open_message_id": mid}})
        real(mid)
        return larkrun.get(rid)


class Args(Base):
    def bad(self, args, word):
        with self.assertRaises(ValueError) as e:
            larkrun.kind_of(args)
        self.assertIn(word, str(e.exception))

    def test_only_listed_commands(self):
        for args, word in ((["im", "+messages-send", "--text", "x"], "没放开"), (["base", "+role-create"], "没放开"),
                           (["base", "+form-share-update"], "没放开"), (["base", "+advperm-disable"], "没放开"),
                           (["sheets", "+workbook-import"], "没放开"), (["base", "+record-delete"], "bitable-delete"),
                           (["sheets", "+batch-update"], "拆开"), (["base", "+record-upsert"], "bitable-add"), (["base"], "开头")):
            self.bad(args, word)

    def test_flags_odo_controls(self):
        for a in ("--as", "--profile", "--yes", "--format", "--jq", "--output", "--output-path", "--file", "--dry-run"):
            self.bad(["base", "+view-list", *BT, a, "x"], a)
            self.bad(["base", "+view-list", *BT, f"{a}=x"], a)

    def test_no_local_files_or_stray_words(self):
        self.bad(["base", "+view-create", *BT, "--json", "@/data/odo.db"], "@文件")
        self.bad(["base", "+view-create", *BT, "--json=-"], "@文件")
        self.bad(["base", "+view-list", *BT, "extra", "x"], "参数名")
        self.bad(["base", "+view-list", "-q", "env"], "参数名")

    def test_value_cannot_smuggle_a_flag(self):
        """值一律跟参数粘在一起传：`--wait -qenv` 里的 -qenv 不会被当成 lark-cli 的 -q"""
        self.assertEqual(larkrun.canon(["base", "+table-copy", "--wait", "-qenv", "--name", "a b", "--wait"]),
                         ["base", "+table-copy", "--wait=-qenv", "--wait", "--name=a b"])

    def test_child_env_has_no_app_secret_and_output_hides_token(self):
        got = {}

        def fake(argv, **k):
            got.update(k)
            return mock.Mock(returncode=0, stdout='{"ok":true,"data":{"t":"u-secret"}}', stderr="u-secret")
        with mock.patch.object(larkrun, "_exec", ORIG_EXEC), mock.patch.object(larkrun.subprocess, "run", fake):
            code, out, err = larkrun._exec(["lark-cli"], "u-secret")
        self.assertNotIn("u-secret", out + err)
        self.assertNotIn("secret_test", json.dumps(got["env"]))
        self.assertEqual(got["env"]["LARKSUITE_CLI_USER_ACCESS_TOKEN"], "u-secret")
        self.assertTrue(got["cwd"].startswith(tempfile.gettempdir()) and got["env"]["HOME"] == got["cwd"])

    def test_every_delete_needs_confirm_and_yes(self):
        dels = {k for k, v in larkrun.KINDS.items() if v == larkrun.DELETE}
        self.assertTrue(dels <= larkrun.HIGH)
        self.assertEqual({k for k in larkrun.KINDS if "delete" in k[1] or "clear" in k[1]}, dels)
        self.assertEqual(sum(len(cs.split()) for ks in larkrun._LIST.values() for cs in ks.values()), len(larkrun.KINDS))


class Who(Base):
    def refused(self, word, **k):
        with self.assertRaises(ValueError) as e:
            self.run_(ADD_VIEW, **k)
        self.assertIn(word, str(e.exception))
        self.assertEqual(self.lark.calls, [])

    def test_message_must_be_his_own(self):
        self.say("把 B2 单独弄个视图", mid="om_o", who=OTHER)
        self.refused("不是 --user 本人", mid="om_o")
        self.say("x", mid="om_app", who=ME, kind="app")
        self.refused("不是 --user 本人", mid="om_app")
        self.refused("没找到", mid="om_none")

    def test_recalled_or_old(self):
        self.say("加个视图", mid="om_r", deleted=1)
        self.refused("撤回", mid="om_r")
        self.say("加个视图", mid="om_old", days=20)
        self.refused("天前", mid="om_old")
        r = larkrun.read(ME, "om_old", ["base", "+view-get", *BT, "--view-id", "vew1"])   # 只读不限多久
        self.assertEqual(r["data"]["view"]["name"], "全部")

    def test_told_not_to_touch_means_confirm(self):
        self.say("先别动，我想想要不要加个视图", mid="om_n")
        self.assertEqual(self.run_(ADD_VIEW, mid="om_n")["status"], "waiting_confirm")

    def test_private_chat_only_his_identity(self):
        run = ["lark", "run", "--user", OTHER, "--message", "om"]
        self.assertFalse(policy.strict_check(run, "reply", ME)[2])
        self.assertFalse(policy.strict_check(["lark", "read", "--user=" + OTHER], "reply", ME)[2])
        self.assertTrue(policy.strict_check(["lark", "run", "--user", ME], "reply", ME)[2])
        self.assertTrue(policy.strict_check(run, "todo", None)[2])
        self.assertTrue(policy.strict_check(["lark", "commands"], "reply", ME)[2])

    def test_tiers(self):
        self.assertEqual(policy.tool_of(["lark", "run", "--user", ME]), ("lark run", "business"))
        for c in ("read", "commands", "status", "list"):
            self.assertEqual(policy.tool_of(["lark", c])[1], "read")
        self.assertFalse(policy.dry_ok(["lark", "run"]) or policy.night_ok(["lark", "run"]) or policy.check("review", ["lark", "run"])[2])

    def test_guard_points_here(self):
        rule, _ = guard.check_shell("lark-cli base +field-delete --base-token x --table-id t --field-id f")
        self.assertIn("lark run", guard.TIPS[rule])
        self.assertIsNone(guard.check_shell("python3 -m odo lark run --user ou_1 --message om_1 --file /tmp/s.json --reason x --flow f --identity i"))
        self.assertIsNone(guard.check_shell("python3 -m odo lark read --user ou_1 --message om_1 -- base +view-list --base-token x"))
        self.assertIsNone(guard.check_shell("lark-cli skills read lark-base"))


class Add(Base):
    def test_add_runs_without_card(self):
        r = self.run_(ADD_VIEW)
        self.assertEqual((r["status"], self.fs.sent), ("done", []))
        self.assertEqual(self.lark.ran("+view-create")[0][4], "u-tok")
        self.assertIsNone(r.get("next"))

    def test_own_new_view_can_be_tuned_others_need_card(self):
        self.run_(ADD_VIEW)
        own = step("+view-set-visible-fields", "--view-id", "vew2", "--json", '{"visible_fields":["型号"]}')
        self.assertEqual(self.run_(own)["status"], "done")
        other = step("+view-set-visible-fields", "--view-id", "vew1", "--json", '{"visible_fields":["型号"]}')
        self.assertEqual(self.run_(other)["status"], "waiting_confirm")
        self.assertEqual(self.lark.views["vew1"]["visible"], ["型号", "备注"])
        self.say("再弄一下", mid="om_2")      # 换一条消息就不算刚建的
        self.assertEqual(self.run_(step("+view-set-visible-fields", "--view-id", "vew2", "--json", '{"visible_fields":[]}'), mid="om_2")["status"], "waiting_confirm")
        self.assertEqual(self.run_(step("+view-delete", "--view-id", "vew2"))["status"], "waiting_confirm")   # 自己建的，删也要确认

    def test_same_id_in_another_file_is_not_own(self):
        self.run_(ADD_VIEW)
        made = larkrun._made(ME, ASK)
        self.assertEqual(made, {f"{B}/vew2"})
        self.assertFalse(larkrun._is_own(["base", "+view-rename", "--base-token", "bascnOTHER", "--table-id", T, "--view-id", "vew2"], made))

    def test_sheet_range_cannot_reach_other_sheet(self):
        made = {"sht/s9"}
        at = ["--spreadsheet-token", "sht", "--sheet-id", "s9"]
        own = lambda *a: larkrun._is_own(["sheets", *a[:1], *at, *a[1:]], made)
        self.assertTrue(own("+cells-set", "--range", "A1", "--cells", "[]"))
        self.assertFalse(own("+cells-set", "--range", "别的!A1", "--cells", "[]"))
        self.assertFalse(own("+cells-set", "--writes", '[{"sheet_id":"s1"}]'))
        self.assertFalse(own("+cells-set", "--range", "A1", "--copy-to-range", "别的!A1:A9"))
        self.assertFalse(own("+range-move", "--source-range", "A1", "--target-range", "A2"))

    def test_rows_only_into_new_table(self):
        rows = lambda t: step("+record-batch-create", "--json", "{}", at=["--base-token", B, "--table-id", t])
        with self.assertRaises(ValueError) as e:
            self.run_(rows(T))
        self.assertIn("bitable-add", str(e.exception))
        self.run_(step("+table-create", "--name", "新表", at=["--base-token", B]))
        self.assertEqual(self.run_(rows("tblNEW"))["status"], "done")

    def test_same_request_not_done_twice(self):
        a, b = self.run_(ADD_VIEW), self.run_(ADD_VIEW)
        self.assertEqual((a["id"], len(self.lark.ran("+view-create"))), (b["id"], 1))
        self.assertIn("没再做", b["again"])

    def test_bad_params_found_before_anything(self):
        real = self.lark.exec

        def ex(argv, token):
            if "--dry-run" in argv and argv[2] == "+view-create":
                return 1, "", '{"ok":false,"error":{"type":"validation","message":"unknown flag"}}'
            return real(argv, token)
        with mock.patch.object(larkrun, "_exec", ex):
            r = self.run_(step("+field-create", "--json", '{"name":"新"}'), ADD_VIEW)
        self.assertEqual(r["status"], "failed")
        self.assertIn("第 2 步", r["error"])
        self.assertEqual(self.lark.ran("+field-create"), [])

    def test_one_file_one_doc(self):
        with self.assertRaises(ValueError):
            self.run_(ADD_VIEW, step("+view-create", "--json", "{}", at=["--base-token", "bascnOTHER", "--table-id", T]))
        for bad in ([], [{"args": ADD_VIEW["args"]}], [step("+view-list")]):
            with self.assertRaises(ValueError):
                self.run_(*bad)

    def test_dry_run_writes_nothing(self):
        r = self.run_(DEL, dry_run=True)
        self.assertEqual((r["status"], r["confirm"], r["authorized"]), ("dry_run", True, True))
        self.assertEqual((self.fs.sent, self.lark.ran("+field-delete"), larkrun.listing()), ([], [], []))


class Confirm(Base):
    def test_delete_card_facts_undo_and_result(self):
        r = self.run_(DEL)
        self.assertEqual((r["status"], self.lark.ran("+field-delete")), ("waiting_confirm", []))
        card = self.fs.text()
        for w in ("项目跟进删掉「备注」列？", "「项目」的「备注」列，现在 1 行有内容", "确认删除", "先不动", "danger", "https://x/base/1"):
            self.assertIn(w, card)
        self.assertEqual(self.fs.sent[-1]["to"], ME)
        p = larkrun._undo_path(r["id"])
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(larkrun.get(r["id"], before=True)["before"][0]["rows"]["data"], [["急"], [None]])
        r = self.click(r["id"], "确认删除")
        self.assertEqual((r["status"], r["steps"][0]["check"]), ("done", "gone"))
        self.assertTrue(self.lark.ran("+field-delete")[0][3])      # 带了 --yes
        self.assertIn("已办好", self.fs.updated[-1][1])
        self.assertEqual(len(self.fs.sent), 1)      # 结果写回原卡，不另发
        self.assertIn("不用再发", r["next"])

    def test_other_person_cannot_confirm(self):
        r = self.run_(DEL)
        r = self.click(r["id"], "确认删除", who=OTHER)
        self.assertEqual((r["status"], self.lark.ran("+field-delete")), ("waiting_confirm", []))

    def test_cancel(self):
        r = self.click(self.run_(DEL)["id"], "先不动")
        self.assertEqual((r["status"], self.lark.ran("+field-delete")), ("cancelled", []))
        self.assertEqual(self.run_(DEL)["status"], "waiting_confirm")      # 改主意了可以再来

    def test_field_update_says_what_goes_away(self):
        self.run_(OPT)
        self.assertIn("去掉选项「B2」，1 行正在用", self.fs.text())
        self.assertIn("确认修改", self.fs.text())

    def test_changed_after_card_stops(self):
        r = self.run_(DEL)
        self.lark.rows["rec2"]["备注"] = "刚写的"
        r = self.click(r["id"], "确认删除")
        self.assertEqual((r["status"], self.lark.ran("+field-delete")), ("failed", []))
        self.assertIn("有人动过", self.fs.updated[-1][1])

    def test_new_blank_row_is_not_a_change(self):
        r = self.run_(DEL)
        self.lark.rows["rec3"] = {"型号": "A1", "备注": None}
        self.assertEqual(self.click(r["id"], "确认删除")["status"], "done")

    def test_no_snapshot_no_card(self):
        self.lark.errors["+record-list"] = {"type": "api", "code": 1, "message": "坏了"}
        r = self.run_(DEL)
        self.assertEqual((r["status"], self.fs.sent), ("failed", []))

    def test_too_many_rows_refused(self):
        self.lark.rows = {f"rec{i}": {"型号": "A1", "备注": "x"} for i in range(600)}
        with mock.patch.object(larkrun, "ROW_CAP", 400):
            r = self.run_(DEL)
        self.assertEqual((r["status"], self.fs.sent), ("failed", []))
        self.assertIn("自己删", r["error"])
        self.assertEqual(self.run_(DEL)["status"], "waiting_confirm")
        self.assertIn("现在 600 行有内容", self.fs.text())      # 翻页读全了

    def test_not_written_is_said(self):
        self.lark.noop.add("+field-update")
        r = self.click(self.run_(OPT)["id"], "确认修改")
        self.assertEqual(r["steps"][0]["check"], "unchanged")
        self.assertIn("没看到变化", self.fs.updated[-1][1])

    def test_partial(self):
        self.lark.errors["+field-delete"] = {"type": "api", "code": 91403, "message": "Forbidden"}
        r = self.click(self.run_(ADD_VIEW, DEL)["id"], "确认删除")
        self.assertEqual(r["status"], "partial")
        card = self.fs.updated[-1][1]
        for w in ("第 2 步「删掉「备注」列」没办成", "没有编辑权限", "前面 1 步已经改好了"):
            self.assertIn(w, card)
        self.assertNotIn("Forbidden", card)

    def test_busy_is_retried_write_timeout_is_not(self):
        busy = {"type": "api", "code": 1254291, "message": "write conflict"}
        self.lark.errors["+field-delete"] = [busy, busy]
        self.assertEqual(self.click(self.run_(DEL)["id"], "确认删除")["status"], "done")
        self.lark.errors["+view-create"] = {"type": "network", "message": "EOF"}
        r = self.run_(ADD_VIEW)
        self.assertEqual((r["status"], len(self.lark.ran("+view-create"))), ("failed", 1))
        self.assertIn("不确定", r["error"])

    def test_sheet_cells(self):
        r = self.run_(step("+cells-set", "--range", "B2:B2", "--cells", '[[{"value":12}]]', dom="sheets", at=S, say="A1 改成 12"), title="调拨表改数量")
        self.assertIn("子表「12月」 B2:B2，现在是「9」；新内容：12", self.fs.text())
        self.lark.cells = "10"
        self.assertEqual(self.click(r["id"], "确认修改")["status"], "failed")
        r = self.run_(step("+cells-set", "--range", "B2:B2", "--cells", '[[{"value":12}]]', dom="sheets", at=S, say="A1 改成 12"), title="调拨表改数量")
        self.assertEqual((self.click(r["id"], "确认修改")["status"], self.lark.cells), ("done", "12"))

    def test_view_only_sheet_stops_before_card(self):
        self.lark.errors["+history-list"] = {"type": "api", "code": 40403, "message": "no permission"}
        r = self.run_(step("+cells-set", "--range", "B2", "--cells", '[[{"value":12}]]', dom="sheets", at=S), title="改数量")
        self.assertEqual((r["status"], self.fs.sent, self.lark.cells), ("failed", [], "9"))

    def test_sheet_rows_delete_shows_content(self):
        self.run_(step("+dim-delete", "--ranges", '["2:2","3:3"]', dom="sheets", at=S), title="删两行")
        self.assertIn("2:2、3:3，1 行有内容，第一行是「A1,9」", self.fs.text())


class Auth(Base):
    def test_no_token_then_resume_tells_him(self):
        self.token(None)
        r = self.run_(ADD_VIEW)
        self.assertEqual((r["status"], len(self.fs.sent), self.lark.calls), ("waiting_auth", 1, []))
        self.token(ALL)
        larkrun.resume(ME)
        r = larkrun.get(r["id"])
        self.assertEqual((r["status"], len(self.fs.sent)), ("done", 2))
        self.assertIn("办好了", self.fs.text())
        self.assertIn("不用再发", r["next"])

    def test_old_grant_lacks_view_scope(self):
        self.token([s for s in ALL if s not in LARK_SCOPES.split()] + ["offline_access"])
        self.assertEqual(self.run_(ADD_VIEW)["status"], "waiting_auth")
        self.assertEqual(self.lark.calls, [])
        larkrun.resume(ME)      # 还没授：不动
        self.assertEqual(self.lark.calls, [])

    def test_feishu_says_missing_but_granted(self):
        self.lark.errors["+view-create"] = {"type": "authorization", "subtype": "missing_scope", "message": "缺", "missing_scopes": ["base:view:write_only"]}
        r = self.run_(ADD_VIEW)
        self.assertEqual((r["status"], self.fs.sent), ("failed", []))      # 他授过了，再发卡也没用

    def test_missing_scope_hint_not_passed_on(self):
        self.lark.errors["+view-create"] = {"type": "authorization", "subtype": "missing_scope", "code": 99991679, "message": "缺", "missing_scopes": ["base:view:write_only"],
                                            "hint": "run `lark-cli auth login --scope x`"}
        self.assertNotIn("auth login", self.run_(ADD_VIEW)["error"])
        self.lark.errors["+view-create"] = {"type": "api", "code": 800010503, "message": "重名", "hint": "换个名字"}
        self.assertIn("换个名字", self.run_(ADD_VIEW)["error"])

    def test_sheet_write_needs_its_own_scope(self):
        style = step("+cells-set-style", "--range", "A1:B1", "--font-weight", "bold", dom="sheets", at=S)
        self.token([s for s in ALL if s not in LARK_SCOPES.split()] + ["offline_access"])
        self.assertEqual(self.run_(style)["status"], "waiting_auth")
        self.assertEqual(larkrun.need_scopes(["sheets", "+cells-get"]), "sheets:spreadsheet")

    def test_expired_token_asks_again(self):
        self.lark.errors["+view-create"] = [{"type": "authentication", "subtype": "token_invalid", "code": 99991668, "message": "x"}]
        self.assertEqual(self.run_(ADD_VIEW)["status"], "waiting_auth")

    def test_granted_people_not_asked_again(self):
        extra = set(LARK_SCOPES.split()) - {"offline_access"}
        self.assertTrue(extra <= set(larkrun.FULL_SCOPES.split()))
        for k in larkrun.KINDS:
            args = [*k, "--x", "y"]
            self.assertTrue(set(larkrun.need_scopes(args).split()) <= set(larkrun.FULL_SCOPES.split()), k)

    def test_read(self):
        with self.assertRaises(ValueError):
            larkrun.read(ME, ASK, DEL["args"])
        self.token(["offline_access", "im:message"])
        self.assertEqual(larkrun.read(ME, ASK, ["--", "base", "+view-get", *BT, "--view-id", "vew1"])["status"], "waiting_auth")
        self.assertEqual(self.lark.calls, [])


class Restart(Base):
    def test_draining_pauses_then_goes_on(self):
        r = self.run_(ADD_VIEW, DEL)
        self.lark.on["+view-create"] = lambda: setattr(drain, "_draining", True)
        r = self.click(r["id"], "确认删除")
        self.assertEqual((r["status"], len(self.lark.ran("+view-create")), self.lark.ran("+field-delete")), ("confirmed", 1, []))
        drain._draining = False
        larkrun.recover(store.now() + 5)
        r = larkrun.get(r["id"])
        self.assertEqual((r["status"], len(self.lark.ran("+view-create")), len(self.lark.ran("+field-delete"))), ("done", 1, 1))

    def test_killed_mid_step_not_redone(self):
        r = self.run_(ADD_VIEW, DEL)
        store.db().execute("UPDATE lark_runs SET status='running', confirmed_at=created_at, step=1, result='[]' WHERE id=?", (r["id"],))
        store.db().commit()
        larkrun.recover(store.now() + 5)
        r = larkrun.get(r["id"])
        self.assertEqual((r["status"], self.lark.ran("+view-create")), ("failed", []))
        self.assertIn("进表看一眼", r["error"])

    def test_killed_before_writing(self):
        r = self.run_(DEL)
        store.db().execute("UPDATE lark_runs SET status='running', confirmed_at=created_at WHERE id=?", (r["id"],))
        store.db().commit()
        larkrun.recover(store.now() + 5)
        self.assertEqual(larkrun.get(r["id"])["status"], "done")

    def test_pending_from_dead_turn_fails(self):
        with mock.patch.object(larkrun, "_guarded"):
            r = self.run_(ADD_VIEW)
        larkrun.recover(store.now() + 5)
        self.assertEqual((larkrun.get(r["id"])["status"], self.lark.calls), ("failed", []))
        self.assertEqual(self.run_(ADD_VIEW)["status"], "done")

    def test_clicked_while_down(self):
        r = self.run_(DEL)
        with mock.patch.object(larkrun, "on_choice"):
            self.click(r["id"], "确认删除")
        self.assertEqual(larkrun.get(r["id"])["status"], "waiting_confirm")
        larkrun.recover(store.now() + 5)
        self.assertEqual(larkrun.get(r["id"])["status"], "done")

    def test_old_undo_pruned(self):
        r = self.run_(DEL)
        p = larkrun._undo_path(r["id"])
        larkrun._prune()
        self.assertTrue(os.path.exists(p))
        os.utime(p, (0, 0))
        larkrun._prune()
        self.assertFalse(os.path.exists(p))


ORIG_EXEC = larkrun._exec

if __name__ == "__main__":
    unittest.main()
