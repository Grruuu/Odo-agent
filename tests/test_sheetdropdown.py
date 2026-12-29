"""sheet-update 设单选下拉：假表格 + 假下拉规则（照飞书试出来的脾气：新设的盖掉重叠部分、查询按区域截）。

    python3 -m unittest tests.test_sheetdropdown -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import json
import unittest

from odo import sheetdropdown, sheetupdate, store  # noqa: E402
from test_sheetupdate import ME, Base  # noqa: E402

OPTS = ["已完成", "未完成"]


class FakeRules:
    def __init__(self):
        self.rules = []     # [{options, colors, multiple, cells: set((col, row))}]
        self.sets = []
        self.drop = False   # 设了不生效

    def set(self, token, obj, sid, rng, options, colors):
        self.sets.append((rng, list(options), list(colors)))
        if self.drop:
            return
        cells = sheetdropdown._cells([sheetdropdown.parse_range(rng)])
        for r in self.rules:
            r["cells"] -= cells
        cmap = dict(zip(options, colors)) if colors else {}
        same = [r for r in self.rules if r["options"] == options and r["colors"] == cmap and not r["multiple"]]
        if same:
            same[0]["cells"] |= cells
        else:
            self.rules.append({"options": list(options), "colors": cmap, "multiple": False, "cells": set(cells)})
        self.rules = [r for r in self.rules if r["cells"]]

    def get(self, token, obj, sid, rng):
        box = sheetdropdown._cells([sheetdropdown.parse_range(rng)])
        out = []
        for r in self.rules:
            cells = r["cells"] & box
            if cells:
                out.append({"options": r["options"], "multiple": r["multiple"], "colors": r["colors"],
                            "ranges": [f"{sheetdropdown.col_name(c)}{row}" for c, row in sorted(cells)]})
        return out


class DropdownBase(Base):
    def setUp(self):
        super().setUp()
        head = ["负责人", "单号", "完成数", "01 产品型号", "02 附件≥4个", "03 验收说明", "备注"]
        self.sheet.rows = [head] + [[f"人{i}", f"S{i}", f"=COUNTIF(D{i + 2}:F{i + 2})", "", "", "", ""] for i in range(4)]
        self.formulas = {}
        self.dv = FakeRules()
        self.saved2 = [(sheetdropdown, "_dv_get"), (sheetdropdown, "_dv_set"), (sheetupdate, "_rect")]
        self.orig2 = [getattr(m, n) for m, n in self.saved2]
        sheetdropdown._dv_get, sheetdropdown._dv_set = self.dv.get, self.dv.set
        sheetupdate._rect = lambda token, obj, sid, rng, render: self.sheet.get(token, obj, f"{sid}!{rng}")

    def tearDown(self):
        for (m, n), v in zip(self.saved2, self.orig2):
            setattr(m, n, v)
        super().tearDown()

    def dd(self, **kw):
        kw.setdefault("options", OPTS)
        return {"dropdown": kw}

    def plan(self, **kw):
        return sheetupdate.build_plan("t", "o", "s1", sheetupdate.norm_edits(self.dd(**kw)))


class NormTest(DropdownBase):
    def test_validation(self):
        bad = [dict(range="D2:F5", options=[]), dict(range="D2:F5", options=["a,b", "c"]),
               dict(range="D2:F5", options=["已完成", "已完成"]), dict(range="D2:F5", options=["", "x"]),
               dict(options=OPTS), dict(range="D2:F5", **{"from": "01"}, options=OPTS),
               dict(**{"from": "01"}, options=OPTS), dict(range="2D", options=OPTS),
               dict(range="D2:F5", options=OPTS, colors=["#fff"]), dict(columns=["01"], rows="9-2", options=OPTS)]
        for b in bad:
            with self.assertRaises(ValueError, msg=b):
                sheetupdate.norm_edits({"dropdown": b})
        e = sheetupdate.norm_edits(self.dd(range="d2:f5"))["dropdown"]
        self.assertEqual((e["range"], e["options"], len(e["colors"])), ("D2:F5", OPTS, 2))
        self.assertEqual(sheetupdate.norm_edits(self.dd(range="D2:F5", colors=False))["dropdown"]["colors"], [])


class PlanTest(DropdownBase):
    def test_from_to_by_header_prefix_and_rows_to_last_filled(self):
        p = self.plan(**{"from": "01", "to": "03"})["dropdown"]
        self.assertEqual(p["ranges"], ["D2:F5"])
        self.assertEqual((p["rows"], p["cols"], p["count"]), (4, 3, 12))
        self.assertEqual(p["headers"], {"D": "01 产品型号", "E": "02 附件≥4个", "F": "03 验收说明"})
        self.assertFalse(p["same"])

    def test_columns_split_into_runs_and_explicit_rows(self):
        p = self.plan(columns=["01 产品型号", "03"], rows="2-3")["dropdown"]
        self.assertEqual(p["ranges"], ["D2:D3", "F2:F3"])

    def test_header_problems(self):
        with self.assertRaises(sheetdropdown.DropdownError):
            self.plan(**{"from": "09", "to": "14"})            # 找不到
        with self.assertRaises(sheetdropdown.DropdownError):
            self.plan(**{"from": "03", "to": "01"})            # 写反了
        self.sheet.set("G1", "01 产品型号2")
        self.plan(columns=["01 产品型号"])                      # 一模一样的优先
        self.sheet.set("G1", "01 别的")
        with self.assertRaises(sheetdropdown.DropdownError):
            self.plan(columns=["01"])                           # 前缀对上两列
        with self.assertRaises(sheetdropdown.DropdownError):
            self.plan(columns=["01 产品型号"], rows="1-3")       # 把表头算进去了
        with self.assertRaises(sheetdropdown.DropdownError):
            self.plan(range="D2:D99")                           # 超出表格

    def test_existing_rules_and_filled_cells(self):
        self.dv.set(0, 0, "s1", "D2:D3", ["甲", "乙"], [])
        self.sheet.set("D4", "已完成")
        self.sheet.set("E5", "进行中")
        p = self.plan(range="D2:F5")["dropdown"]
        self.assertEqual(p["replaced"], [{"options": ["甲", "乙"], "multiple": False, "where": "D2:D3", "count": 2}])
        self.assertEqual((p["filled"], p["outside_count"]), (2, 1))
        self.assertEqual(p["outside"], [{"ref": "E5", "value": "进行中"}])

    def test_same_rule_already(self):
        e = sheetupdate.norm_edits(self.dd(range="D2:F5"))["dropdown"]
        self.dv.set(0, 0, "s1", "C1:G9", OPTS, e["colors"])
        self.assertTrue(self.plan(range="D2:F5")["dropdown"]["same"])
        self.assertFalse(self.plan(range="D2:F5", colors=False)["dropdown"]["same"])   # 颜色不一样要重设


class FlowTest(DropdownBase):
    def start(self, **kw):
        return sheetupdate.request(ME, "shtTOKEN", "s1", sheetupdate.norm_edits(self.dd(**kw)),
                                   "进度改成两档下拉", "test.dropdown", "Odo 是测试身份", settle=0)

    def test_confirm_set_read_back(self):
        self.sheet.set("E5", "进行中")
        self.dv.set(0, 0, "s1", "D2:D2", ["甲", "乙"], [])
        r = self.start(**{"from": "01", "to": "03"})
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertEqual(len(self.dv.sets), 1)                       # 点之前没设（那一次是上面造旧规则）
        card = self.cards[0]
        self.assertEqual(card["title"], "给 4 行 × 3 列设下拉：已完成 / 未完成？")
        text = self.card_text()
        for s in ("D2:F5", "01 产品型号、02 附件≥4个、03 验收说明", "已完成 / 未完成", "D2 原来是另一个下拉（甲 / 乙）", "E5「进行中」"):
            self.assertIn(s, text)
        self.assertEqual(card["options"][0]["label"], "确认设置")
        self.click(card["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["result"]["verified"], ["D2:F5"])
        self.assertEqual(self.dv.sets[-1][0], "D2:F5")
        self.assertEqual(self.sheet.get(0, 0, "s1!E5:E5"), [["进行中"]])   # 原来填的留着
        self.assertIn("**已设好**", self.results[-1][1][0])
        self.assertTrue(self.results[-1][2].get("updated"))
        audit = store.db().execute("SELECT * FROM user_writes").fetchall()
        self.assertEqual(json.loads(audit[0]["updates"])[0]["after"], "下拉：已完成 / 未完成")

    def test_again_is_noop(self):
        r = self.start(range="D2:F5")
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")
        r2 = self.start(range="D2:F5")
        self.assertEqual(r2["status"], "done")
        self.assertIn("已经是这个下拉", r2["error"])
        self.assertEqual(len(self.cards), 1)                       # 不再发卡

    def test_header_moved_after_card(self):
        r = self.start(**{"from": "01", "to": "03"})
        self.sheet.set("E1", "新插的一列")
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "conflict")
        self.assertEqual(self.dv.sets, [])
        self.assertEqual(self.results[-1][0], "这次没有设")

    def test_new_fill_after_card_is_not_conflict(self):
        r = self.start(range="D2:F5")
        self.sheet.set("D3", "已完成")
        self.click(self.cards[0]["message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "done")

    def test_rule_not_applied_is_failed(self):
        r = self.start(range="D2:F5")
        self.dv.drop = True
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("没有这个下拉", r["result"]["mismatch"][0]["actual"])

    def test_values_touched_is_mismatch(self):
        r = self.start(range="D2:F5")
        real = self.dv.set
        self.dv.set = lambda *a: (real(*a), self.sheet.set("D2", "被冲掉"))
        sheetdropdown._dv_set = self.dv.set
        self.click(self.cards[0]["message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["result"]["mismatch"][0]["ref"], "D2")

    def test_dry_run(self):
        out = sheetupdate.preview(ME, "shtTOKEN", "s1", sheetupdate.norm_edits(self.dd(**{"from": "01", "to": "03"})))
        self.assertEqual(out["options"], OPTS)
        self.assertIn("D2:F5（4 行 × 3 列）", out["where"])
        self.assertFalse(out["already"])
        self.assertEqual(self.dv.sets, [])

    def test_said_never_skips_card(self):
        r = sheetupdate.request(ME, "shtTOKEN", "s1", sheetupdate.norm_edits(self.dd(range="D2:F5")),
                                "x", "test.dropdown", "Odo 是测试身份", settle=0, said="om_said")
        self.assertEqual(r["status"], "waiting_confirm")


if __name__ == "__main__":
    unittest.main()
