"""以本人身份改电子表格格子 / 插图片（sheet-update）：用内存里的假表格跑 计划 → 确认卡片 → 点确认 → 写 → 读回。

    python3 -m unittest tests.test_sheetupdate -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import json
import os
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from odo import choices, sheetupdate, store, userauth, userbitable, usersheet  # noqa: E402

ME, OTHER = "ou_james", "ou_other"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class FakeSheet:
    def __init__(self, rows):
        self.rows = [list(r) for r in rows]
        self.puts, self.images = [], []
        self.drop = set()        # 写了不生效的格子
        self.on_put = None       # 写之前插一脚（模拟别人同时在改）

    @staticmethod
    def rc(ref):
        m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
        col = 0
        for ch in m.group(1):
            col = col * 26 + ord(ch) - 64
        return int(m.group(2)), col

    def set(self, ref, v):
        r, c = self.rc(ref)
        while len(self.rows) < r:
            self.rows.append([])
        while len(self.rows[r - 1]) < c:
            self.rows[r - 1].append(None)
        self.rows[r - 1][c - 1] = v

    def get(self, token, obj, rng):
        a, b = rng.split("!")[1].split(":")
        (r1, c1), (r2, c2) = self.rc(a), self.rc(b)
        out = []
        for r in range(r1, r2 + 1):
            row = self.rows[r - 1] if r - 1 < len(self.rows) else []
            out.append([row[c - 1] if c - 1 < len(row) else None for c in range(c1, c2 + 1)])
        return out

    def put(self, token, obj, ranges):
        for x in ranges:
            ref = x["range"].split("!")[1].split(":")[0]
            self.puts.append((ref, x["values"][0][0]))
            if ref not in self.drop:
                self.set(ref, x["values"][0][0])

    def put_image(self, token, obj, sheet_id, ref, path, name):
        with open(path, "rb") as f:
            data = f.read()
        self.images.append((ref, name, len(data)))
        if ref not in self.drop:
            self.set(ref, {"type": "embed-image", "fileToken": f"ft_new_{len(self.images)}"})

    def meta(self, token, obj, sheet_id):
        return {"title": "调拨表", "rows": len(self.rows), "cols": max(len(r) for r in self.rows), "frozen": 1}


class Base(unittest.TestCase):
    def setUp(self):
        db = sheetupdate._db()
        for t in ("sheet_updates", "choice_cards", "user_writes"):
            db.execute(f"DELETE FROM {t}")
        db.commit()
        self.sheet = FakeSheet([
            ["SKU", "名称", "配件1", "配件2", "产品图"],
            ["UL-001", "云台", "", None, None],
            ["UL-002", "灯", "旧配件", "=A3", {"type": "embed-image", "fileToken": "ft_old"}],
            ["UL-003", "支架", "10", "", None],
        ])
        self.cards, self.results, self.auth = [], [], []
        self.formulas = {"D3": "=A3"}
        self.calc = {}
        self.saved = [(usersheet, "_meta"), (usersheet, "_get"), (usersheet, "_put"), (sheetupdate, "_put_image"),
                      (sheetupdate, "_formula"), (sheetupdate, "_calc"), (sheetupdate, "_title"), (sheetupdate, "send_card"),
                      (userauth, "valid_token"), (userauth, "token_scopes"), (userauth, "send_auth_card"),
                      (choices, "send_choice_card"), (userbitable, "_update_confirm_done")]
        self.orig = [getattr(m, n) for m, n in self.saved]
        usersheet._meta, usersheet._get, usersheet._put = self.sheet.meta, self._get, self._put
        # 公式格：ToString 读到的是去掉 = 的算式，算出来的值只有 _calc（UnformattedValue）读得到，跟飞书一样
        sheetupdate._calc = lambda token, obj, sid, ref: self.sheet.get(0, 0, f"{sid}!{ref}:{ref}")[0][0]
        sheetupdate._put_image = self.sheet.put_image
        sheetupdate._formula = lambda token, obj, sid, ref: self.formulas.get(ref)
        sheetupdate._title = lambda token, obj: "James 调拨"
        self.token, self.scopes = "u-tok", {"sheets:spreadsheet"}
        userauth.valid_token = lambda oid: self.token
        userauth.token_scopes = lambda oid: self.scopes
        userauth.send_auth_card = lambda *a, **k: self.auth.append((a, k)) or "om_auth"
        choices.send_choice_card = self._send_choice
        sheetupdate.send_card = lambda to, title, body, identity, flow=None, **k: self.results.append((title, body, k)) or {"message_id": "om_res"}
        userbitable._update_confirm_done = lambda row, title, line, extra, **k: self.results.append((title, [line] + list(extra), {"updated": True, **k})) or row["confirm_message_id"]
        self.tmp = tempfile.mkdtemp(prefix="odo-img-")

    def tearDown(self):
        for (m, n), v in zip(self.saved, self.orig):
            setattr(m, n, v)

    def _get(self, token, obj, rng):
        out = self.sheet.get(token, obj, rng)
        a = rng.split("!")[1].split(":")[0]
        if a == rng.split(":")[-1] and a in self.formulas and a != "D3":
            out = [[self.formulas[a].lstrip("=")]]
        return out

    def _put(self, token, obj, ranges):
        if self.sheet.on_put:
            self.sheet.on_put()
        plain = []
        for x in ranges:
            v = x["values"][0][0]
            ref = x["range"].split("!")[1].split(":")[0]
            if isinstance(v, dict) and v.get("type") == "formula":    # 原生公式：记下公式，格子显示算出来的值
                self.sheet.puts.append((ref, v))
                if ref not in self.sheet.drop:
                    self.formulas[ref] = v["text"]
                    self.sheet.set(ref, self.calc.get(ref, "0"))
            else:
                plain.append(x)
        self.sheet.put(token, obj, plain)

    def _send_choice(self, to, title, body, options, identity, flow, **k):
        mid = f"om_card{len(self.cards) + 1}"
        self.cards.append({"to": to, "title": title, "body": body, "options": options, "k": k, "message_id": mid})
        store.db().execute("INSERT INTO choice_cards(message_id, chat_id, flow, question, options, card, allowed, status, created_at) "
                           "VALUES(?,?,?,?,?,?,?, 'open', ?)", (mid, "oc_p2p", flow, title, json.dumps(options, ensure_ascii=False),
                                                              "{}", json.dumps(k.get("allowed")), store.now()))
        store.db().commit()
        return {"message_id": mid}

    def click(self, mid, value, operator=ME):
        store.db().execute("UPDATE choice_cards SET status='chosen', chosen_value=?, chosen_label='x', operator=?, chosen_at=? "
                           "WHERE message_id=?", (json.dumps(value), operator, store.now(), mid))
        store.db().commit()
        sheetupdate.on_choice(mid)

    def img(self, name="p.png", data=PNG):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def start(self, edits, images=(), **kw):
        kw.setdefault("settle", 0)
        return sheetupdate.request(ME, "shtTOKEN", "s1", sheetupdate.norm_edits(edits, list(images)),
                                   "补配件和产品图", "test.sheet_update", "Odo 是测试身份", **kw)

    def card_text(self, i=-1):
        return json.dumps(self.cards[i]["body"], ensure_ascii=False)


class NormTest(Base):
    def test_validation(self):
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"cell": "C2"}])                                   # 没有 value / image
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"cell": "C2", "value": "a", "image": "x.png"}])   # 两个都给
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"cell": "2C", "value": "a"}])
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"key": "UL-001", "value": "a"}])                  # 缺 key_column / column
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"cell": "E2", "image": "@2"}], [self.img()])      # 只带了一张
        e = sheetupdate.norm_edits([{"cell": "c2", "value": 3}])
        self.assertEqual(e, [{"cell": "C2", "value": 3}])

    def test_image_name_from_magic(self):
        # 转到服务端时 --image 变成没扩展名的临时文件：按文件头补扩展名
        p = self.img("f0")
        e = sheetupdate.norm_edits([{"cell": "E2", "image": "@1"}], [p])
        self.assertEqual(e[0]["image"]["name"], "image.png")

    def test_parse_target(self):
        self.assertEqual(sheetupdate.parse_target("https://x.feishu.cn/sheets/shtABC?sheet=s9"), ("shtABC", "s9"))
        self.assertEqual(sheetupdate.parse_target("shtABC", "s1"), ("shtABC", "s1"))
        with self.assertRaises(ValueError):
            sheetupdate.parse_target("https://x.feishu.cn/wiki/wikXYZ?sheet=s9")       # 知识库链接要 --title
        with self.assertRaises(ValueError):
            sheetupdate.parse_target("shtABC")                                         # 没 sheet


class PlanTest(Base):
    def test_cell_and_key_addressing_overwrite_and_unchanged(self):
        p = sheetupdate.build_plan("t", "o", "s1", sheetupdate.norm_edits([
            {"cell": "C2", "value": "新配件"},                                           # 空 → 填
            {"key_column": "SKU", "key": "UL-002", "column": "配件1", "value": "换配件"},   # 覆盖
            {"cell": "C4", "value": 10},                                               # 已经是 10
            {"key_column": "SKU", "key": "UL-404", "column": "配件1", "value": "x"},    # 找不到
            {"cell": "D3", "value": "盖掉公式"},
        ]))
        cells = {c["ref"]: c for c in p["cells"]}
        self.assertEqual(set(cells), {"C2", "C3", "D3"})
        self.assertFalse(cells["C2"]["overwrite"])
        self.assertTrue(cells["C3"]["overwrite"])
        self.assertEqual(cells["C3"]["before"], "旧配件")
        self.assertEqual(cells["C3"]["key"], {"column": "SKU", "value": "UL-002", "ref": "A3"})
        self.assertEqual(cells["D3"]["formula"], "=A3")
        self.assertEqual([u["ref"] for u in p["unchanged"]], ["C4"])
        self.assertEqual(p["missing"][0]["key"], "UL-404")

    def test_ambiguous_key_refused(self):
        self.sheet.set("A4", "UL-002")
        with self.assertRaises(sheetupdate.UpdateError):
            sheetupdate.build_plan("t", "o", "s1", sheetupdate.norm_edits(
                [{"key_column": "SKU", "key": "UL-002", "column": "配件1", "value": "x"}]))

    def test_duplicate_cell_refused(self):
        with self.assertRaises(sheetupdate.UpdateError):
            sheetupdate.build_plan("t", "o", "s1", sheetupdate.norm_edits(
                [{"cell": "C2", "value": "a"}, {"key_column": "SKU", "key": "UL-001", "column": "配件1", "value": "b"}]))

    def test_image_over_image_is_overwrite(self):
        p = sheetupdate.build_plan("t", "o", "s1", sheetupdate.norm_edits([{"cell": "E3", "image": self.img()}]))
        c = p["cells"][0]
        self.assertEqual((c["kind"], c["before"], c["sig"], c["overwrite"]), ("image", "图片", "img:ft_old", True))


class FlowTest(Base):
    def test_confirm_write_read_back(self):
        r = self.start([{"cell": "C2", "value": "新配件"},
                        {"key_column": "SKU", "key": "UL-002", "column": "配件1", "value": "换配件"}])
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertEqual(self.sheet.puts, [])                       # 点之前不写
        card = self.cards[0]
        self.assertEqual(card["to"], ME)
        self.assertEqual(card["k"]["allowed"], [ME])
        self.assertEqual(card["title"], "补配件和产品图，共 2 格？")
        text = self.card_text()
        self.assertIn("「James 调拨」的「调拨表」", text)
        self.assertIn("~~旧配件~~</font> → 换配件", text)
        self.assertIn("覆盖", text)
        self.assertIn("1 格原来有内容", text)

        self.click(card["message_id"], "confirm", operator=OTHER)    # 别人点的不算
        self.assertEqual(sheetupdate.get(r["id"])["status"], "waiting_confirm")
        self.click(card["message_id"], "confirm")
        r = sheetupdate.get(card["message_id"])
        self.assertEqual(r["status"], "done")
        self.assertEqual(sorted(r["result"]["verified"]), ["C2", "C3"])
        self.assertEqual(self.sheet.get(0, 0, "s1!C3:C3"), [["换配件"]])
        self.assertTrue(self.results[-1][2].get("updated"))           # 原地更新确认卡
        audit = store.db().execute("SELECT * FROM user_writes").fetchall()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["status"], "done")

    def test_cancel(self):
        r = self.start([{"cell": "C2", "value": "x"}])
        self.click(self.cards[0]["message_id"], "cancel")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "cancelled")
        self.assertEqual(self.sheet.puts, [])

    def test_changed_since_card_stops_everything(self):
        r = self.start([{"cell": "C2", "value": "新配件"}, {"cell": "C3", "value": "换配件"}])
        self.sheet.set("C3", "同事刚改的")                            # 发卡后别人改了一格
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "conflict")
        self.assertEqual(self.sheet.puts, [])                       # 整批都没写，C2 也不动
        self.assertEqual(r["result"]["conflict"][0]["ref"], "C3")
        self.assertEqual(r["result"]["conflict"][0]["now"], "同事刚改的")
        title, body, _ = self.results[-1]
        self.assertEqual(title, "这次没有改")
        self.assertIn("同事刚改的", json.dumps(body, ensure_ascii=False))

    def test_already_target_is_done_not_conflict(self):
        """主人 12-21：多维表那张「被别人改过、没改成」，电子表格同样判断，一起改"""
        r = self.start([{"cell": "C2", "value": "新配件"}])
        self.sheet.set("C2", "新配件")                              # 发卡后已经填成同一个值
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["written"], r["result"]["already"]), ("done", [], ["C2"]))
        self.assertEqual(self.sheet.puts, [])
        title, body, k = self.results[-1]
        self.assertIn("不用再改", title)
        self.assertIn("已经是 新配件", body[0])
        self.assertEqual(k["tag"], ("已填好", "green"))

    def test_already_cell_does_not_block_the_rest(self):
        r = self.start([{"cell": "C2", "value": "新配件"}, {"cell": "C3", "value": "换配件"}])
        self.sheet.set("C2", "新配件")
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["written"]), ("done", ["C3"]))
        self.assertEqual(self.sheet.get(0, 0, "s1!C3:C3"), [["换配件"]])
        self.assertIn("其中 1 格你点确认之前就填好了", json.dumps(self.results[-1][1], ensure_ascii=False))

    def test_already_cell_with_real_conflict_still_stops(self):
        r = self.start([{"cell": "C2", "value": "新配件"}, {"cell": "C3", "value": "换配件"}])
        self.sheet.set("C2", "新配件")
        self.sheet.set("C3", "同事刚改的")
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "conflict")
        self.assertEqual([m["ref"] for m in r["result"]["conflict"]], ["C3"])
        self.assertEqual(self.sheet.puts, [])

    def test_already_cell_plus_mismatch_not_counted_as_fixed(self):
        r = self.start([{"cell": "C2", "value": "新配件"}, {"cell": "D2", "value": "另一个"}])
        self.sheet.set("C2", "新配件")
        self.sheet.drop.add("D2")
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "partial")
        self.assertEqual(self.results[-1][0], "1 格要看一下")
        self.assertIn("1 格之前就填好了", self.results[-1][1][0])

    def test_recover_closes_rows_never_started(self):
        r = self.start([{"cell": "C2", "value": "x"}])
        boot = store.now()
        sheetupdate._set(r["id"], status="pending", created_at=boot - 5)
        sheetupdate.recover(boot)
        got = sheetupdate.get(r["id"])
        self.assertEqual((got["status"], got["error"]), ("failed", userbitable.LOST_START))
        self.assertEqual(self.sheet.puts, [])

    def test_row_moved_since_card(self):
        r = self.start([{"key_column": "SKU", "key": "UL-001", "column": "配件1", "value": "新配件"}])
        self.sheet.rows.insert(1, ["UL-NEW", "插进来的", "", None, None])   # 有人在上面插了一行，C2 还是空的
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "conflict")
        self.assertIn("挪了", r["result"]["conflict"][0]["why"])
        self.assertEqual(self.sheet.puts, [])

    def test_read_back_mismatch(self):
        r = self.start([{"cell": "C2", "value": "新配件"}, {"cell": "D2", "value": "另一个"}])
        self.sheet.drop.add("D2")
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["result"]["verified"], ["C2"])
        self.assertEqual(r["result"]["mismatch"], [{"ref": "D2", "actual": ""}])
        title, body, k = self.results[-1]
        self.assertEqual(title, "改好 1 格，1 格要看一下")
        self.assertEqual(k.get("mood"), "mixed")

    def test_image_edit(self):
        src = self.img("f0")                                        # 服务端上的临时文件：命令结束就没了
        r = self.start([{"cell": "E2", "image": "@1"}, {"cell": "E3", "image": "@1", "name": "新图.png"}], images=[src])
        os.remove(src)
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertIn("图片 image.png", self.card_text())
        self.assertIn("~~图片~~</font> → 图片 新图.png", self.card_text())
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual([(x[0], x[1]) for x in self.sheet.images], [("E2", "image.png"), ("E3", "新图.png")])
        self.assertFalse(os.path.exists(os.path.join(sheetupdate.IMG_DIR, str(r["id"]))))   # 写完删掉留存的图

    def test_image_not_replaced_is_mismatch(self):
        r = self.start([{"cell": "E3", "image": self.img()}])
        self.sheet.drop.add("E3")                                   # 还是原来那张
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["result"]["mismatch"][0]["ref"], "E3")

    def test_all_unchanged_no_card(self):
        r = self.start([{"cell": "C4", "value": "10"}])
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.cards, [])

    def test_missing_scope_sends_auth_then_status_resumes(self):
        self.scopes = {"sheets:spreadsheet:read"}
        r = self.start([{"cell": "C2", "value": "x"}])
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(len(self.auth), 1)
        self.assertEqual(self.auth[0][1]["scope"], "sheets:spreadsheet")
        self.assertEqual(self.cards, [])
        self.assertEqual(sheetupdate.status(r["id"])["status"], "waiting_auth")   # 还没授权：不再发卡
        self.assertEqual(len(self.auth), 1)
        self.scopes = {"sheets:spreadsheet"}
        self.assertEqual(sheetupdate.status(r["id"])["status"], "waiting_confirm")
        self.assertEqual(len(self.cards), 1)

    def test_reply_to_must_be_private(self):
        with self.assertRaises(ValueError):
            self.start([{"cell": "C2", "value": "x"}], reply_to="om_group_msg")

    def test_dispatched_from_choices(self):
        r = self.start([{"cell": "C2", "value": "新配件"}])
        store.db().execute("UPDATE choice_cards SET status='chosen', chosen_value=?, chosen_label='确认写入', operator=?, chosen_at=? "
                           "WHERE message_id=?", (json.dumps("confirm"), ME, store.now(), self.cards[0]["message_id"]))
        store.db().commit()
        choices._after_chosen(self.cards[0]["message_id"])
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")


class FormulaTest(Base):
    SUMIF = "=SUMIF(A3:A20,A24,I3:I20)"

    def test_norm(self):
        e = sheetupdate.norm_edits([{"cell": "b24", "formula": " =SUM(B24:B25) "}])
        self.assertEqual(e, [{"cell": "B24", "formula": "=SUM(B24:B25)"}])
        for bad in ("SUM(A1)", "=", 3, None):
            with self.assertRaises(ValueError):
                sheetupdate.norm_edits([{"cell": "B24", "formula": bad}])
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"cell": "B24", "formula": "=A1", "value": 1}])   # 只给一个

    def test_same_formula(self):
        self.assertTrue(sheetupdate.same_formula("=sumif(A3:A20, A24, I3:I20)", self.SUMIF))
        self.assertFalse(sheetupdate.same_formula('=COUNTIF(A1:A9,"a b")', '=COUNTIF(A1:A9,"ab")'))
        self.assertFalse(sheetupdate.same_formula(None, "=A1"))

    def test_same_formula_trailing_zeros(self):
        # 12-14：飞书存公式会去掉小数末尾的 0，写对了也报「跟要写的不一样」
        same = sheetupdate.same_formula
        for wrote, stored in (("=ROUND(759.00/$B$54,2)", "=ROUND(759/$B$54,2)"),
                              ("=ROUND(100.00+463195.90,2)", "=ROUND(100+463195.9,2)"),
                              ("=ROUND(0.00/$B$54,2)", "=ROUND(0/$B$54,2)"),
                              ("=SUM(1.050,20.00)", "=SUM(1.05,20)")):
            self.assertTrue(same(wrote, stored), wrote)
        for a, b in (("=A10", "=A1"), ("=100", "=1"), ("=1.05", "=1.5"), ("=759.01", "=759"), ("=10.00", "=1"),
                     ('=IF(A1="1.50",1,0)', '=IF(A1="1.5",1,0)'), ("='v1.50'!A1", "='v1.5'!A1")):
            self.assertFalse(same(a, b), a)

    def test_read_back_without_trailing_zeros_is_done(self):
        self.calc["B2"] = "113.28"
        r = self.start([{"cell": "B2", "formula": "=ROUND(759.00/6.70,2)"}])
        real = sheetupdate._formula
        with mock.patch.object(sheetupdate, "_formula", lambda *a: (real(*a) or "").replace("759.00/6.70", "759/6.7") or None):
            self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["mismatch"]), ("done", []))

    def test_write_native_formula_and_read_back_value(self):
        self.calc["B2"] = "1234.5"
        r = self.start([{"cell": "B2", "formula": self.SUMIF}])
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertIn("公式 =SUMIF(A3:A20,A24,I3:I20)", self.card_text())
        self.assertIn("~~云台~~", self.card_text())
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(self.sheet.puts, [("B2", {"type": "formula", "text": self.SUMIF})])
        self.assertEqual(r["result"]["values"], {"B2": "1234.5"})
        self.assertIn("= 1234.5", json.dumps(self.results[-1], ensure_ascii=False))

    def test_many_cells_fold_and_result_no_formula_repeat(self):
        # 18 格公式一格一行列两遍。超过 10 格折起来，结果只写算出来的值
        self.sheet.rows += [["", "", "", "", None] for _ in range(14)]
        edits = [{"cell": f"C{r}", "formula": f"=ROUND({r}00/6.7,2)"} for r in range(2, 14)]
        for e in edits:
            self.calc[e["cell"]] = "1.5"
        r = self.start(edits)
        body = self.cards[0]["body"]
        self.assertTrue(any(isinstance(b, dict) and b.get("tag") == "collapsible_panel" for b in body))
        self.assertIn("逐格看（12 格）", self.card_text())
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")
        res = json.dumps(self.results[-1], ensure_ascii=False)
        self.assertIn("算出来的值（12 格）", res)
        self.assertNotIn("ROUND", res)

    def test_fold_old_confirm_card(self):
        cells = [{"ref": f"F{r}", "label": "x", "kind": "formula", "after": "=1", "before": ""} for r in range(17, 30)]
        lines = "\n".join(f"**{c['ref']}**　公式 =1" for c in cells)
        card = {"body": {"elements": [{"tag": "markdown", "content": "改哪里"}, {"tag": "markdown", "content": lines}]}}
        out = sheetupdate.fold_confirm_card(card, {"cells": cells})
        self.assertEqual(out["body"]["elements"][1]["tag"], "collapsible_panel")
        self.assertIsNone(sheetupdate.fold_confirm_card(out, {"cells": cells}))      # 折过的不再动
        self.assertIsNone(sheetupdate.fold_confirm_card(card, {"cells": cells[:3]}))  # 格子少不折

    def test_existing_same_formula_only_checked(self):
        self.formulas["B3"] = "=sumif(A3:A20, A24, I3:I20)"
        r = self.start([{"cell": "B3", "formula": self.SUMIF}])
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.cards, [])
        self.assertEqual(self.sheet.puts, [])
        self.assertEqual(r["plan"]["unchanged"][0]["formula"], "=sumif(A3:A20, A24, I3:I20)")

    def test_existing_formula_with_error_value_is_failed(self):
        self.formulas["B3"] = self.SUMIF
        self.sheet.set("B3", "#REF!")
        r = self.start([{"cell": "B3", "formula": self.SUMIF}])
        self.assertEqual(r["status"], "failed")
        self.assertIn("错误值", r["error"])

    def test_error_value_after_write_is_mismatch(self):
        self.calc["B2"] = "#N/A"
        r = self.start([{"cell": "B2", "formula": "=VLOOKUP(Z1,A:B,2,0)"}])
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("#N/A", r["result"]["mismatch"][0]["actual"])

    def test_formula_dropped_is_mismatch(self):
        r = self.start([{"cell": "B2", "formula": "=SUM(C2:D2)"}])
        self.sheet.drop.add("B2")
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["result"]["mismatch"][0]["ref"], "B2")

    def test_recomputed_value_is_not_conflict_but_new_formula_is(self):
        self.formulas["D3"] = "=A3"
        r = self.start([{"cell": "D3", "formula": "=SUM(C3:C4)"}])
        self.assertIn("会换成新公式", self.card_text())
        self.sheet.set("D3", "别的格子变了，结果跟着变")                     # 公式没动，只是值重算
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")

        r = self.start([{"cell": "B4", "formula": "=1+1"}])
        self.formulas["B4"] = "=2"                                         # 发卡后有人填了别的公式
        self.click(self.cards[-1]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "conflict")
        self.assertEqual(r["result"]["conflict"][0]["now"], "=2")

    def test_same_formula_filled_after_card_is_done(self):
        r = self.start([{"cell": "B4", "formula": "=1+1"}])
        self.formulas["B4"] = "=1+1"
        self.sheet.set("B4", "2")
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["written"]), ("done", []))
        self.assertIn("已经是公式 =1+1", self.results[-1][1][0])

    def test_dry_run_lists_checked_formulas(self):
        self.formulas["B3"] = self.SUMIF
        self.sheet.set("B3", "88")
        f = os.path.join(self.tmp, "f.json")
        with open(f, "w", encoding="utf-8") as fh:
            json.dump([{"cell": "B3", "formula": self.SUMIF}, {"cell": "B4", "formula": "=SUM(B2:B3)"}], fh)
        code, out = sheetupdate.main(CliTest.args(self, file=f, dry_run=True))
        self.assertEqual(code, 0)
        self.assertEqual(out["checked"], [f"B3 已经是公式 {self.SUMIF}，现在算出来 88"])
        self.assertIn("公式 =SUM(B2:B3)", out["lines"][0])


class CliTest(Base):
    def args(self, **kw):
        base = dict(status=None, wait=0, user=ME, spreadsheet="shtTOKEN", sheet="s1", title=None, file=None, image=[],
                    reason="补配件", flow="test.sheet_update", identity="Odo 是测试身份", reply_to=None, requested_by=None,
                    settle=0, said=None, asked=None, dry_run=False, sheet_name=None)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_dry_run_and_status(self):
        f = os.path.join(self.tmp, "edits.json")
        with open(f, "w", encoding="utf-8") as fh:
            json.dump([{"cell": "C3", "value": "换配件"}], fh, ensure_ascii=False)
        code, out = sheetupdate.main(self.args(file=f, dry_run=True))
        self.assertEqual((code, out["status"]), (0, "dry_run"))
        self.assertIn("~~旧配件~~</font> → 换配件", out["lines"][0])
        self.assertEqual(self.cards, [])
        code, out = sheetupdate.main(self.args(file=f))
        self.assertEqual((code, out["status"]), (0, "waiting_confirm"))
        code, st = sheetupdate.main(self.args(status=out["plan"] and self.cards[0]["message_id"]))
        self.assertEqual(st["id"], out["id"])
        code, _ = sheetupdate.main(self.args(status="999"))
        self.assertEqual(code, 1)

    def test_missing_args(self):
        code, out = sheetupdate.main(self.args(file=None))
        self.assertEqual(code, 1)
        self.assertIn("--file", out["message"])


class OneCardTest(Base):
    """主人 12-11：一次要改的放一张卡；值是他自己说的、格子空着就不发卡"""

    def setUp(self):
        super().setUp()
        self.sheet.rows += [["", "", "", "", None] for _ in range(80)]
        orig = sheetupdate._rect
        self.addCleanup(setattr, sheetupdate, "_rect", orig)
        self.rects = []

        def rect(token, obj, sid, rng, render):
            self.rects.append((rng, render))
            a, b = rng.split(":")
            (r1, c1), (r2, c2) = self.sheet.rc(a), self.sheet.rc(b)
            grid = self.sheet.get(token, obj, f"{sid}!{rng}")
            if render == "Formula":
                for ref, f in self.formulas.items():
                    r, c = self.sheet.rc(ref)
                    if r1 <= r <= r2 and c1 <= c <= c2:
                        grid[r - r1][c - c1] = f
            return grid
        sheetupdate._rect = rect

    def said(self, text, sender=ME):
        mid = f"om_said_{abs(hash((text, sender)))}"
        store.upsert_message({"message_id": mid, "chat_id": "oc_p", "msg_type": "text", "create_time": "1",
                              "sender": {"sender_type": "user", "id": sender}, "body": {"content": json.dumps({"text": text}, ensure_ascii=False)}})
        store.db().commit()
        return mid

    def test_42_cells_one_card_batch_read(self):
        edits = [{"cell": f"{c}{r}", "value": f"v{c}{r}"} for r in range(2, 23) for c in "CD"]
        r = self.start(edits)
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertEqual(len(self.cards), 1)
        text = self.card_text()
        self.assertIn("逐格看（42 格）", text)
        self.assertTrue(all(f"**{e['cell']}**" in text for e in edits))
        self.assertIn("原来是公式", text)       # D3 整块读也认得出公式
        self.formulas.pop("D3")                  # 假表格写值时不清公式
        self.sheet.set("D3", "=A3")
        self.assertLessEqual(len(self.rects), 3)
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")
        self.assertEqual(len(self.sheet.puts), 42)

    def test_conflict_still_caught_in_batch(self):
        r = self.start([{"cell": f"C{n}", "value": f"v{n}"} for n in range(5, 40)])
        self.sheet.set("C20", "别人刚填的")
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "conflict")
        self.assertEqual(self.sheet.puts, [])

    def test_big_card_fits(self):
        self.start([{"cell": f"C{n}", "value": "很长的中文内容" * 12} for n in range(5, 80)] + [{"cell": f"D{n}", "value": "说明" * 40} for n in range(5, 30)])
        text = json.dumps(self.cards[0]["body"], ensure_ascii=False)
        self.assertLess(len(text.encode()), 28000)
        self.assertIn("**C79**", text)
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits([{"cell": f"C{n}", "value": 1} for n in range(1, 102)])

    def test_said_writes_without_card(self):
        r = self.start([{"cell": "C2", "value": "新配件"}], said=self.said("C2 填 新配件"))
        self.assertEqual(r["status"], "done", r)
        self.assertEqual((self.cards, self.results), ([], []))
        self.assertEqual(self.sheet.puts, [("C2", "新配件")])

    def test_said_but_overwrite_or_not_his_words_asks(self):
        mid = self.said("C3 填 新配件")
        self.assertEqual(self.start([{"cell": "C3", "value": "新配件"}], said=mid)["status"], "waiting_confirm")   # 原来有字
        self.assertEqual(self.start([{"cell": "C2", "value": "别的"}], said=mid)["status"], "waiting_confirm")
        self.assertEqual(self.start([{"cell": "C2", "value": "新配件"}], said=self.said("C2 填 新配件", OTHER))["status"], "waiting_confirm")


    def test_asked_fills_empty_cells_up_to_30_rows(self):
        mid = self.said("把配件那列没填的都补上")
        store.db().execute("UPDATE messages SET create_time=? WHERE message_id=?", (store.now() * 1000, mid))
        store.db().commit()
        r = self.start([{"cell": f"C{n}", "value": f"v{n}"} for n in range(5, 30)], asked=mid)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(self.cards, [])
        self.assertEqual(self.start([{"cell": f"C{n}", "value": "x"} for n in range(40, 50)], asked=mid)["status"], "waiting_confirm")  # 累计超了
        self.assertEqual(self.start([{"cell": "C3", "value": "x"}], asked=mid)["status"], "waiting_confirm")   # 原来有字


class AppendTest(Base):
    """往表末尾加行：按行出卡，表里已有的不加，点确认时重新找末尾、再查重复"""

    def setUp(self):
        super().setUp()
        self.sheet.rows = [["日期", None, "订单号", "SKU", "退款金额", "备注"],
                           ["2026/12/1", "全球站", "ACME1", "KA-201", 21.25, "美元"],
                           ["2026/12/1", "德国站", " #AB2", "KA-056", "5", "欧元"]] + [[] for _ in range(8)]
        self.sheet.meta = lambda token, obj, sid: {"title": "26年12月", "rows": len(self.sheet.rows), "cols": 6, "frozen": 0}
        usersheet._meta = self.sheet.meta

    def rows(self, *items):
        return {"append": [{"日期": "2026/12/10", "B": "全球站", "订单号": o, "SKU": k, "退款金额": a, "备注": "美元"}
                           for o, k, a in items],
                "notes": [f"依据 {o}" for o, _, _ in items], "keys": ["订单号", "SKU", "退款金额"],
                "review": ["ACME9 邮件里没写金额"]}

    def test_dups_skipped_and_rows_go_after_last(self):
        r = self.start(self.rows(("ACME1", "KA-201", "21.25"), ("AB2", "KA-056", "5.00"), ("ACME3", "KA-130", "60.18")))
        self.assertEqual(r["status"], "waiting_confirm")
        card = self.cards[0]
        self.assertEqual(card["title"], "往「James 调拨」加 1 行？")
        text = self.card_text()
        self.assertIn("ACME3 · KA-130 · 60.18", text)
        self.assertIn("依据 ACME3", text)
        self.assertIn("另有 2 行表里已经有了", text)
        self.assertIn("ACME9 邮件里没写金额", text)
        self.assertEqual(self.sheet.puts, [])
        self.click(card["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.sheet.get(0, 0, "s1!A4:F4"), [["2026/12/10", "全球站", "ACME3", "KA-130", "60.18", "美元"]])
        self.assertIn("第 4 行", json.dumps(self.results[-1], ensure_ascii=False))
        self.assertNotIn("ACME9", json.dumps(self.sheet.rows, ensure_ascii=False))   # 要看的不写

    def test_rows_added_while_waiting(self):
        r = self.start(self.rows(("ACME3", "KA-130", "60.18"), ("ACME4", "KA-083", "59.90")))
        self.sheet.set("A4", "2026/12/10")                     # 等卡片的工夫有人手填了一行一样的
        self.sheet.set("C4", "ACME4"), self.sheet.set("D4", "KA-083"), self.sheet.set("E4", 59.9)
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.sheet.get(0, 0, "s1!C5:C6"), [["ACME3"], [None]])
        self.assertEqual(r["result"]["late_dups"], 1)
        self.assertIn("已经有人填了 1 行一样的", json.dumps(self.results[-1], ensure_ascii=False))

    def test_rows_shifted_while_writing(self):
        """写的同时上面删了几行，加的行整块挪上去，读回原位置全空——找到挪后的位置就算对上"""
        r = self.start(self.rows(("ACME3", "KA-130", "60.18"), ("ACME4", "KA-083", "59.90")))
        put = usersheet._put

        def put_then_delete(*a):
            put(*a)
            del self.sheet.rows[1]      # 写完、读回之前有人删了第 2 行
        usersheet._put = put_then_delete
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["plan"]["append"]["start"], 3)
        self.assertEqual(r["result"]["verified"][0], "A3")
        self.assertIn("第 3–4 行（写的时候上面的行有增删", json.dumps(self.results[-1], ensure_ascii=False))

    def test_rows_lost_still_mismatch(self):
        r = self.start(self.rows(("ACME3", "KA-130", "60.18")))
        self.sheet.drop = {"A4", "B4", "C4", "D4", "E4", "F4"}
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "failed")

    def test_review_already_in_sheet_dropped(self):
        e = self.rows(("ACME3", "KA-130", "60.18"))
        e["review"] = [{"text": "ACME1 没写金额", "match": {"订单号": "ACME1"}},
                       {"text": "AB2 没写金额", "match": {"订单号": "#AB2"}},
                       {"text": "ACME8 没写金额", "match": {"订单号": "ACME8"}}]
        self.start(e)
        text = self.card_text()
        self.assertIn("ACME8 没写金额", text)
        self.assertNotIn("ACME1 没写金额", text)
        self.assertNotIn("AB2 没写金额", text)

    APART = [{"columns": ["细分原因", "积分"], "groups": [["credit", "积分"]]},
             {"columns": ["备注"], "groups": [["美元", "USD"], ["欧元", "EUR"]], "unknown": "any"}]

    def ledger(self, *items, **kw):
        """带细分原因、积分两列的登记表，按订单号、金额查重"""
        self.sheet.rows = [["日期", "细分原因", "订单号", "积分", "退款金额", "备注"],
                           ["2026/12/1", "退货挽留", "￼U1", None, 5, "美元"],
                           ["2026/12/1", None, "U2", "credit", "5", "欧元"],
                           ["2026/12/1", "store credit", "U3", None, "5", ""]] + [[] for _ in range(8)]
        return dict({"append": [{"订单号": o, "细分原因": c, "退款金额": a, "备注": b} for o, c, a, b in items],
                     "keys": ["订单号", "退款金额"], "apart": self.APART}, **kw)

    def added(self, edits):
        return [(r["values"]["订单号"], r["values"]["细分原因"], r["values"]["备注"]) for r in self.start(edits)["plan"]["append"]["rows"]]

    def test_refund_and_credit_of_one_order_are_two_rows(self):
        # 同一单同金额，退款和 store credit 各记一行；同类的照旧不重复加
        new = self.ledger(("U1", "", "5.00", "美元"), ("U1", "store credit", "5.00", "美元"),
                          ("U2", "store credit", "5", "欧元"), ("U2", "", "5", "欧元"),
                          ("U9", "", "5", "美元"), ("U9", "store credit", "5", "美元"), ("U9", "", "5", "美元"))
        self.assertEqual(self.added(new), [("U1", "store credit", "美元"), ("U2", "", "欧元"), ("U9", "", "美元"), ("U9", "store credit", "美元")])

    def test_currency_tells_apart_only_when_known(self):
        new = self.ledger(("U1", "", "5", "USD"), ("U1", "", "5", "欧元"), ("U1", "", "5", "PLN"), ("U3", "store credit", "5", "欧元"))
        self.assertEqual(self.added(new), [("U1", "", "欧元")])

    def test_apart_checked_again_after_click(self):
        r = self.start(self.ledger(("U1", "store credit", "5", "美元"), ("U8", "", "5", "美元")))
        self.sheet.set("C5", "U1"), self.sheet.set("D5", "credit"), self.sheet.set("E5", 5)   # 等点的工夫她手填了那笔 credit
        self.sheet.set("C6", "U8"), self.sheet.set("B6", "store credit"), self.sheet.set("E6", 5)   # 这笔是 U8 的另一笔
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["late_dups"]), ("done", 1))
        self.assertEqual(self.sheet.get(0, 0, "s1!C7:C8"), [["U8"], [None]])

    def test_review_credit_not_hidden_by_refund_row(self):
        self.start(self.ledger(("U9", "", "5", "美元"), review=[
            {"text": "U1 credit 没写金额", "match": {"订单号": "U1", "细分原因": "store credit"}},
            {"text": "U1 退款没写金额", "match": {"订单号": "U1", "细分原因": ""}},
            {"text": "U2 credit 没写 SKU", "match": {"订单号": "U2", "细分原因": "store credit"}}]))
        text = self.card_text()
        self.assertIn("U1 credit 没写金额", text)
        self.assertNotIn("U1 退款没写金额", text)
        self.assertNotIn("U2 credit 没写 SKU", text)

    # ---- 表头空了一列（12-28：26年12月的 G1「细分原因」没了，整批没发出来）----
    def lost_header(self, *past):
        """照退款登记那一页摆：B、F 本来就没表头；先正常加几行（她都点了确认），再把 G1 清掉"""
        self.sheet.rows = [["日期", None, "订单号", "下单日期", "原因", None, "细分原因", "SKU", "退款金额", "备注"],
                           ["2026/12/1", "全球站", "U0", "2026/11/1", "客户取消", None, None, "T1", "9", "美元"]] + [[] for _ in range(30)]
        self.sheet.meta = lambda token, obj, sid: {"title": "26年12月", "rows": len(self.sheet.rows), "cols": 10, "frozen": 0}
        usersheet._meta = self.sheet.meta
        self.click(self.start(self.refunds(*past))["confirm_message_id"], "confirm")
        self.sheet.set("G1", None)
        self.sent = len(self.cards)

    def refunds(self, *items, **kw):
        rows = [{"日期": "2026/12/24", "B": "全球站", "订单号": o, "下单日期": "2026/12/1", "原因": "其他", **({"细分原因": c} if c else {}),
                 "SKU": "T1", "退款金额": a, "备注": "美元"} for o, c, a in items]
        return dict({"append": rows, "keys": ["订单号", "退款金额"], "apart": self.APART}, **kw)

    PAST = (("P1", "退差价", "1"), ("P2", "store credit", "5"), ("P3", "商品破损", "3"), ("P4", "", "4"))

    def test_blank_header_located_by_past_rows(self):
        self.lost_header(*self.PAST)
        r = self.start(self.refunds(("N1", "买错", "7"), ("P1", "退差价", "1.00"), auto_after=3))
        self.assertEqual((r["status"], r["plan"]["append"]["located"]), ("waiting_confirm", {"细分原因": "G"}))   # 认出来的一律先确认
        self.assertIn("G 列表头空着，按以前写进去的认作「细分原因」", self.card_text())
        self.assertEqual(self.sheet.get(0, 0, "s1!C7:C7"), [[None]])
        self.click(r["confirm_message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")
        self.assertEqual(self.sheet.get(0, 0, "s1!A7:J7"), [["2026/12/24", "全球站", "N1", "2026/12/1", "其他", None, "买错", "T1", "7", "美元"]])
        self.assertIsNone(self.sheet.get(0, 0, "s1!G1:G1")[0][0])     # 表头不替她补

    def test_blank_header_follows_shifted_column(self):
        self.lost_header(*self.PAST)
        for row in self.sheet.rows:                                   # 她在前面插了一列，细分原因挪到 H
            row.insert(3, None)
        self.sheet.meta = lambda token, obj, sid: {"title": "26年12月", "rows": len(self.sheet.rows), "cols": 11, "frozen": 0}
        usersheet._meta = self.sheet.meta
        self.assertEqual(self.start(self.refunds(("N1", "买错", "7")))["plan"]["append"]["located"], {"细分原因": "H"})

    def test_blank_header_still_tells_credit_from_refund(self):
        # 这批没有一行带细分原因，也要认出那一列：不然 P2 的退款会被当成表里那笔 store credit 跳过
        self.lost_header(*self.PAST)
        r = self.start(self.refunds(("P2", "", "5"), ("P1", "", "1")))
        a = r["plan"]["append"]
        self.assertEqual(([x["values"]["订单号"] for x in a["rows"]], [x["values"]["订单号"] for x in a["dups"]]), (["P2"], ["P1"]))

    def failed(self, edits):
        r = self.start(edits)
        self.assertEqual((r["status"], len(self.cards)), ("failed", self.sent))
        return r["error"]

    def test_blank_header_not_sure_stops(self):
        why = "表头里找不到「细分原因」这一列，按以前写进去的值也认不准是哪一列"
        new = self.refunds(("N1", "买错", "7"))
        self.lost_header(*self.PAST)
        self.sheet.set("G3", "别的")                                  # 有一个值对不上
        self.assertEqual(self.failed(new), why)
        self.lost_header(*self.PAST)
        for i in range(2, 8):                                         # F 列也一模一样，分不出是哪列
            self.sheet.set(f"F{i}", self.sheet.get(0, 0, f"s1!G{i}:G{i}")[0][0])
        self.assertEqual(self.failed(new), why)
        self.lost_header(*self.PAST)
        self.sheet.set("G1", "处理人")                                # 那一列现在有别的表头，不认
        self.assertEqual(self.failed(new), why)
        store.db().execute("DELETE FROM sheet_updates")
        self.lost_header(*self.PAST[:2])                              # 对得上的太少
        self.assertEqual(self.failed(new), why)
        store.db().execute("DELETE FROM sheet_updates")
        self.assertEqual(self.failed(new), "表头里找不到「细分原因」这一列")   # 从没往这一页写过

    def test_missing_headers_named_exactly(self):
        self.lost_header(*self.PAST)
        self.sheet.set("E1", None)
        self.assertEqual(self.failed(self.refunds(("N1", "买错", "7"))), "表头里找不到这些列：原因、细分原因")
        self.lost_header(*self.PAST)
        self.sheet.set("G1", "细分原因"), self.sheet.set("H1", None)
        self.sheet.set("H3", "改过")
        self.assertIn("找不到「SKU」这一列", self.failed(self.refunds(("N1", "买错", "7"))))   # SKU 不能当成列字母
        self.sheet.set("H1", "SKU"), self.sheet.set("I1", None)
        self.assertEqual(self.failed(self.refunds(("N1", "买错", "7"))), "表头里找不到这些列：退款金额")   # 查重的列不猜

    def test_header_lost_again_after_click(self):
        self.lost_header(*self.PAST)
        r = self.start(self.refunds(("N1", "买错", "7")))
        before = len(self.sheet.puts)
        self.sheet.set("G4", "别的")
        self.click(r["confirm_message_id"], "confirm")
        self.assertEqual((sheetupdate.get(r["id"])["status"], len(self.sheet.puts)), ("failed", before))

    # ---- 已有卡不重发 ----
    def test_same_rows_on_open_card_not_sent_again(self):
        review = ["2026/12/24 U7 没写金额\n依据一"]
        e = self.rows(("ACME3", "KA-130", "60.18"))
        first = self.start(dict(e, review=review))
        r = self.start(dict(e, review=["2026/12/24 U7 没写金额\n依据换了个说法"]))
        self.assertEqual((r["status"], len(self.cards), self.results), ("done", 1, []))
        self.assertEqual(r["error"], f"1 行要加的、1 条要看的已经在之前发的卡里（#{first['id']}），没再发")
        both = self.rows(("ACME3", "KA-130", "60.18"), ("ACME4", "KA-083", "59.90"))
        r = self.start(dict(both, review=review))                     # 多出来的那行照发
        self.assertEqual([x["values"]["订单号"] for x in r["plan"]["append"]["rows"]], ["ACME4"])
        self.assertIn("另有 1 行在你还没点的那张卡里", self.card_text())

    def test_recalled_or_cancelled_card_sent_again(self):
        e = dict(self.rows(("ACME3", "KA-130", "60.18")), review=[])
        r = self.start(e)
        store.db().execute("INSERT OR REPLACE INTO messages(message_id, chat_id, deleted) VALUES(?, 'oc_p2p', 1)", (r["confirm_message_id"],))
        self.addCleanup(store.db().execute, "DELETE FROM messages WHERE message_id=?", (r["confirm_message_id"],))
        self.assertEqual(self.start(e)["status"], "waiting_confirm")
        self.click(self.cards[-1]["message_id"], "cancel")
        self.assertEqual(self.start(e)["status"], "waiting_confirm")
        self.assertEqual(len(self.cards), 3)

    def test_open_card_written_by_letter_and_credit_apart(self):
        # 直接写列字母 G；同单同额的 store credit 跟它不是一笔，照发
        self.lost_header(*self.PAST)
        by_letter = self.refunds(("N1", "", "5"), ("N2", "", "5"))
        by_letter["append"][0]["G"] = "store credit"
        by_letter["apart"] = [dict(self.APART[0], columns=["G", "积分"]), self.APART[1]]
        self.start(by_letter)
        r = self.start(self.refunds(("N1", "store credit", "5"), ("N1", "", "5"), ("N2", "退差价", "5")))
        a = r["plan"]["append"]
        self.assertEqual([(x["values"]["订单号"], x["values"].get("细分原因")) for x in a["held"]], [("N1", "store credit"), ("N2", "退差价")])
        self.assertEqual([(x["values"]["订单号"], x["values"].get("细分原因")) for x in a["rows"]], [("N1", None)])

    def test_review_only_card_not_sent_again(self):
        e = {"append": [], "keys": ["订单号"], "review": ["ACME9 邮件里没写金额"]}
        self.start(e)
        self.assertIn("没再发", self.start(e)["error"])
        self.assertEqual(len(self.results), 1)

    def test_apart_validation(self):
        for bad in ([{"columns": ["备注"]}], [{"columns": ["备注"], "groups": [["x"]], "unknown": "same"}]):
            with self.assertRaises(ValueError):
                sheetupdate.norm_edits({"append": [{"订单号": "x"}], "keys": ["订单号"], "apart": bad})
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits({"append": [{"订单号": "x"}], "apart": self.APART})

    def test_key_text_ignores_money_marks(self):
        k = sheetupdate._key_text
        self.assertEqual(k("€48.76"), k("48.76"))
        self.assertEqual(k("kr 1,038.75"), k("1038.75"))
        self.assertEqual(k("$45.20 "), k(45.2))
        self.assertEqual(k(" #JB2675"), k("JB2675"))
        self.assertNotEqual(k("ACD-59785"), k("ACME59785"))

    def test_only_review_sends_plain_card(self):
        r = self.start(self.rows(("ACME1", "KA-201", "21.25")))
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.cards, [])
        self.assertIn("1 条要你看一下", self.results[-1][0])

    def test_sheet_by_name_after_auth(self):
        orig = userauth._ureq
        userauth._ureq = lambda *a, **k: {"sheets": [{"sheet_id": "s0", "title": "26年11月"}, {"sheet_id": "s1", "title": "26年12月"}]}
        try:
            r = sheetupdate.request(ME, "shtTOKEN", None, sheetupdate.norm_edits(self.rows(("ACME3", "KA-130", "60.18"))),
                                    "退款登记", "test.append", "Odo 是测试身份", settle=0, sheet_name="26年12月")
            self.assertEqual((r["status"], r["sheet_id"]), ("waiting_confirm", "s1"))
            with self.assertRaises(sheetupdate.UpdateError):
                sheetupdate.sheet_by_name("t", "shtTOKEN", "27年1月")
        finally:
            userauth._ureq = orig

    def days(self, *items, auto=3):
        """每天加一行，前几天的 created_at 往前挪"""
        out = []
        for i, it in enumerate(items):
            r = self.start(dict(self.rows(it), auto_after=auto))
            out.append(r)
            if r["status"] == "waiting_confirm":
                self.click(r["confirm_message_id"], "confirm")
            sheetupdate._set(r["id"], created_at=store.now() - 86400 * (len(items) - i))
        return out

    def test_auto_after_clean_days(self):
        # 主人 12-11：连着几天她点过的都没改动，就直接加，发一张不用点的卡
        self.assertEqual([r["status"] for r in self.days(("U1", "A1", "1.10"), ("U2", "A2", "2.20"), ("U3", "A3", "3.30"))], ["waiting_confirm"] * 3)
        r = self.start(dict(self.rows(("U4", "A4", "4.40")), auto_after=3))
        self.assertEqual(r["status"], "done")
        self.assertEqual(len(self.cards), 3)
        title, body, _ = self.results[-1]
        self.assertIn("加好 1 行，1 条要你看", title)
        self.assertIn("从这次起直接加进表", json.dumps(body, ensure_ascii=False))
        self.assertIn("ACME9", json.dumps(body, ensure_ascii=False))
        sheetupdate._set(r["id"], created_at=store.now() - 3600)
        self.start(dict(self.rows(("U5", "A5", "5.50")), auto_after=3))
        self.assertNotIn("从这次起", json.dumps(self.results[-1], ensure_ascii=False))

    def test_auto_stops_when_she_fixed_a_row(self):
        self.days(("U1", "A1", "1.10"), ("U2", "A2", "2.20"), ("U3", "A3", "3.30"))
        self.sheet.set("E5", "9.99")   # 她把第二天加的那行金额改了
        self.assertEqual(self.start(dict(self.rows(("U4", "A4", "4.40")), auto_after=3))["status"], "waiting_confirm")

    def test_auto_needs_enough_days_and_no_cancel(self):
        self.days(("U1", "A1", "1.10"), ("U2", "A2", "2.20"))
        r = self.start(dict(self.rows(("U3", "A3", "3.30")), auto_after=3))
        self.assertEqual(r["status"], "waiting_confirm")
        self.click(r["confirm_message_id"], "cancel")
        self.assertEqual(self.start(dict(self.rows(("U4", "A4", "4.40")), auto_after=2))["status"], "waiting_confirm")
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits({"append": [{"订单号": "x"}], "auto_after": 3})

    def test_resume_after_auth(self):
        self.token = None
        r = self.start(self.rows(("ACME3", "KA-130", "60.18")))
        self.assertEqual(r["status"], "waiting_auth")
        self.assertEqual(self.cards, [])
        self.token = "u-tok"
        sheetupdate.resume(ME)
        self.assertEqual(sheetupdate.get(r["id"])["status"], "waiting_confirm")
        self.assertEqual(len(self.cards), 1)

    def test_validation(self):
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits({"append": [{"订单号": "x"}], "notes": ["a", "b"]})
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits({"append": [], "review": []})
        with self.assertRaises(ValueError):
            sheetupdate.norm_edits({"append": [{"订单号": {"x": 1}}]})


if __name__ == "__main__":
    unittest.main()
