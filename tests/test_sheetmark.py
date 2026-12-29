"""sheet-update 整行标红、还原，sheet-write 照搬表头：假表格 + 假颜色。

    python3 -m unittest tests.test_sheetmark -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import io
import json
import unittest
import zipfile
from unittest import mock

from odo import msginfo, sheetmark, sheetstyle, sheetupdate, store, userauth, userbitable, usersheet  # noqa: E402
from test_sheetupdate import ME, OTHER, Base  # noqa: E402

RED, PINK = sheetmark.RED, sheetmark.PINK


def xlsx(title="预估"):
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    files = {
        "xl/workbook.xml": f'<workbook {ns}><sheets><sheet name="别的" sheetId="1" r:id="rId1"/><sheet name="{title}" sheetId="2" r:id="rId2"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                      '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>',
        "xl/styles.xml": f'<styleSheet {ns}><fonts><font><color theme="1"/></font><font><b val="true"/><color rgb="FFF54A45"/></font></fonts>'
                         '<fills><fill><patternFill patternType="none"><fgColor/></patternFill></fill><fill><patternFill patternType="solid"><fgColor rgb="FFFFF258"/></patternFill></fill></fills>'
                         '<cellXfs><xf fontId="0" fillId="0"/><xf fontId="1" fillId="1"><alignment horizontal="center"/></xf></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": f'<worksheet {ns}><sheetData/></worksheet>',
        "xl/worksheets/sheet2.xml": f'<worksheet {ns}><cols><col min="2" max="3" width="24.169014084507044"/><col min="6" max="6" width="7.605633802816901"/></cols>'
                                    '<sheetData><row r="1"><c r="A1" s="1"/></row><row r="3"><c r="A3" s="0"/><c r="AB3" s="1"/></row></sheetData></worksheet>',
    }
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, t in files.items():
            z.writestr(n, t)
    return b.getvalue()


class ParseTest(unittest.TestCase):
    def test_styles_and_widths(self):
        p = sheetstyle.parse(xlsx(), "预估", 1, 2, [3])
        self.assertEqual(p["cells"], {(1, 3): {"fg": None, "bg": None, "bold": False, "align": None},
                                      (28, 3): {"fg": RED, "bg": "#FFF258", "bold": True, "align": "center"}})
        self.assertEqual(p["widths"], {2: 220, 3: 220, 6: 73})

    def test_truncated_title_by_position_else_error(self):
        self.assertTrue(sheetstyle.parse(xlsx("被截短的"), "被截短的名字", 1, 2, [3])["cells"])
        with self.assertRaises(usersheet.SheetError):
            sheetstyle.parse(xlsx(), "没有这页", 1, 3, [3])
        with self.assertRaises(usersheet.SheetError):
            sheetstyle.parse(b"not a zip", "x", 0, 1, [1])

    def test_ranges(self):
        self.assertEqual(sheetstyle.ranges({(2, 5), (3, 5), (5, 5), (2, 6)}), ["B5:C5", "E5:E5", "B6:B6"])


class MarkBase(Base):
    def setUp(self):
        super().setUp()
        self.sheet.rows = [["分类", "单号", "定价", "数量", ""], ["", "", "", "1月", "2月"],
                           ["支撑", "S1", 10, 5, "=D3"], ["", "S2", 20, 6, "=D4"], ["", "S3", 30, 7, "=D5"], ["合计", "", "", "=SUM(D3:D5)", ""]]
        self.colors = {"C3": [None, "#FFF258"], "C4": [None, "#FFF258"], "B4": ["#0000FF", "#FFFFFF"]}
        self.merges = [(1, 1, 1, 2), (4, 1, 5, 1), (1, 3, 1, 5)]
        self.painted, self.drop_paint, self.patches = [], False, []

        def tab(token, obj, sid):
            return {"title": "预估", "index": 0, "count": 1, "rows": len(self.sheet.rows), "cols": 8, "frozen": 2, "merges": list(self.merges)}

        def read(token, obj, info, rows):
            return {"widths": {}, "cells": {sheetmark._ref(k): {"fg": v[0], "bg": v[1]} for k, v in self.colors.items() if sheetmark._ref(k)[1] in set(rows)}}

        def paint(token, obj, sid, styles):
            self.painted.append(styles)
            if not self.drop_paint:
                self.colors.update({sheetmark._key(k): [v["foreColor"], v["backColor"]] for k, v in styles.items()})
        for target, name, fn in ((sheetstyle, "tab", tab), (sheetstyle, "read", read), (sheetstyle, "paint", paint),
                                 (sheetupdate, "_rect", lambda t, o, s, rng, render: self.sheet.get(t, o, f"{s}!{rng}")),
                                 (userbitable, "_update_confirm_done", lambda row, title, line, extra, **k: self.results.append((title, [line], k)) or row["confirm_message_id"]),
                                 (sheetmark.time, "sleep", lambda s: None)):
            p = mock.patch.object(target, name, fn)
            p.start()
            self.patches.append(p)

    def tearDown(self):   # 先撤自己的、再让 Base 还原：反过来会把 Base 的假函数留给后面的测试
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def req(self, rows=((4, "S2"),), **kw):
        e = {"mark": {"rows": [{"row": r, "has": h} for r, h in rows]}}
        return sheetupdate.request(ME, "shtX", "s1", sheetupdate.norm_edits(e), "她让标红", "t.x", settle=0, **kw)


class NormTest(MarkBase):
    def test_validation(self):
        for bad in ({}, {"rows": []}, {"rows": [{"row": 3}]}, {"rows": [{"row": 0, "has": "x"}]}, {"rows": [{"row": 3, "has": "a"}, {"row": 3, "has": "b"}]},
                    {"rows": [{"row": 3, "has": "a"}], "columns": "A1:B2"}, {"undo": "x"}, {"undo": 3, "rows": []}):
            with self.assertRaises(ValueError, msg=bad):
                sheetupdate.norm_edits({"mark": bad})
        self.assertEqual(sheetupdate.norm_edits({"mark": {"rows": [{"row": "5", "has": "b"}, {"row": 4, "has": 7}], "columns": "a:ah"}}),
                         {"mark": {"rows": [{"row": 4, "has": "7"}, {"row": 5, "has": "b"}], "columns": [1, 34]}})


class MarkTest(MarkBase):
    def test_confirm_then_mark_whole_row(self):
        r = self.req()
        self.assertEqual(r["status"], "waiting_confirm")
        self.assertIn("这 1 行标红", self.cards[0]["title"])
        self.assertEqual(self.painted, [])
        self.click(r["confirm_message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["verified"]), ("done", ["第 4 行"]))
        self.assertEqual({k: v for k, v in self.colors.items() if k.endswith("4")},
                         {"B4": [RED, PINK], "C4": [RED, "#FFF258"], "D4": [RED, PINK], "E4": [RED, PINK]})   # 黄底留着；A4 在跨行合并格里，不标
        self.assertEqual(self.colors["C3"], [None, "#FFF258"])
        self.assertEqual(r["plan"]["mark"]["before"]["B4"], ["#0000FF", "#FFFFFF"])
        self.assertEqual(self.sheet.puts, [])                # 内容一格没写
        self.assertEqual(self.results[-1][1][0], "改完又看了一遍，颜色都对，内容没动")

    def test_merge_inside_marked_rows_is_marked(self):
        p = sheetupdate.build_plan("t", "o", "s1", sheetupdate.norm_edits({"mark": {"rows": [{"row": i, "has": f"S{i - 2}"} for i in (3, 4, 5)]}}))
        self.assertEqual((p["mark"]["skipped"], p["mark"]["count"], p["mark"]["kept"]), ([], 15, 2))

    def test_wrong_row_fails_before_card(self):
        r = self.req([(4, "S3")])
        self.assertEqual(r["status"], "failed")
        self.assertIn("第 4 行现在没有「S3」", r["error"])
        self.assertEqual((self.cards, self.painted), ([], []))

    def test_row_moved_after_card(self):
        r = self.req()
        self.sheet.rows.insert(2, ["新插的"])
        self.click(r["confirm_message_id"], "confirm")
        self.assertEqual(sheetupdate.get(r["id"])["status"], "conflict")
        self.assertEqual(self.painted, [])
        self.assertEqual(self.results[-1][0], "这次颜色没有改")

    def test_already_red_no_card(self):
        self.colors = {k: [RED, PINK] for k in ("B4", "C4", "D4", "E4")}
        r = self.req()
        self.assertEqual((r["status"], self.cards), ("done", []))
        self.assertIn("已经是红的", r["error"])

    def test_not_painted_reported(self):
        self.drop_paint = True
        r = self.req()
        self.click(r["confirm_message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], r["result"]["mismatch"][0]["ref"]), ("failed", "第 4 行"))

    def test_export_fails_after_paint_not_called_done(self):
        real, n = sheetstyle.read, []

        def read(*a):
            n.append(1)
            if len(n) > 2:
                raise usersheet.SheetError("导出超时")
            return real(*a)
        with mock.patch.object(sheetstyle, "read", read):
            r = self.req()
            self.click(r["confirm_message_id"], "confirm")
        r = sheetupdate.get(r["id"])
        self.assertEqual((r["status"], len(self.painted)), ("failed", 1))
        self.assertIn("颜色改了，回头核对时没读到", r["result"]["mismatch"][0]["actual"])

    def test_recover_before_paint_is_not_done(self):
        r = self.req()
        sheetupdate._set(r["id"], status="running")
        sheetupdate.recover()
        self.assertEqual(sheetupdate.get(r["id"])["status"], "failed")

    def test_undo_restores_only_our_colors(self):
        r = self.req()
        self.click(r["confirm_message_id"], "confirm")
        self.colors["D4"] = ["#00AA00", PINK]                # 后来有人改过
        u = sheetupdate.request(ME, "shtX", "s1", sheetupdate.norm_edits({"mark": {"undo": r["id"]}}), "她说不用标了", "t.x", settle=0, asked="om_x")
        self.assertEqual(u["status"], "waiting_confirm")     # 还原一律发卡
        self.assertIn("颜色还原", self.cards[-1]["title"])
        self.click(u["confirm_message_id"], "confirm")
        self.assertEqual(sheetupdate.get(u["id"])["status"], "done")
        self.assertEqual([self.colors[k] for k in ("B4", "C4", "D4", "E4")],
                         [["#0000FF", "#FFFFFF"], ["#000000", "#FFF258"], ["#00AA00", PINK], ["#000000", "#FFFFFF"]])
        bad = sheetupdate.request(ME, "shtX", "s2", {"mark": {"undo": r["id"]}}, "x", "t.x", settle=0)
        self.assertIn("不是这一页", bad["error"])


class AskedTest(MarkBase):
    def say(self, text, who=ME, mid="om_say"):
        store.db().execute("INSERT OR REPLACE INTO messages(message_id, chat_id, msg_type, create_time, sender_type, sender_id, content, deleted) "
                           "VALUES(?,?,?,?,?,?,?,0)", (mid, "oc_p", "text", store.now() * 1000, "user", who, json.dumps({"text": text}, ensure_ascii=False)))
        store.db().commit()
        return mid

    def test_asked_marks_without_card(self):
        r = self.req(asked=self.say("不合理的这几行整行帮我标红"))
        self.assertEqual((r["status"], self.cards, self.results), ("done", [], []))
        self.assertEqual(self.colors["B4"], [RED, PINK])

    def test_not_asked_gets_card(self):
        for text, who in (("帮我加班填一下表", ME), ("先别标红，我再看看", ME), ("整行标红", OTHER)):
            self.assertEqual(self.req(asked=self.say(text, who))["status"], "waiting_confirm", text)
        self.assertEqual(self.painted, [])

    def test_分别标红不是别标红(self):
        self.assertEqual(self.req(asked=self.say("这两行分别标红"))["status"], "done")
        for t in ("分别先别标红", "分别别标红", "分别不要标红", "这部分别标红"):
            self.assertFalse(msginfo.asked(self.say(t), ME, sheetmark.ASK, sheetmark.NOT_ASK), t)

    def test_mark_wording_does_not_open_cell_writes(self):
        self.assertFalse(msginfo.asked(self.say("这几行标红"), ME))

    def test_cumulative_cap(self):
        mid = self.say("整行标红")
        with mock.patch.object(sheetmark, "ASKED_ROWS", 1):
            self.assertEqual(self.req(asked=mid)["status"], "done")
            self.assertEqual(self.req([(5, "S3")], asked=mid)["status"], "waiting_confirm")


class HeaderTest(MarkBase):
    H = {"rows": 2, "cols": 5, "merges": [(1, 1, 1, 2), (4, 1, 5, 1)], "widths": {1: 80, 4: 84},
         "text": [["分类", "单号", "定价", "数量", ""], ["", "", "", "1月", "2月"]],
         "cells": {(1, 1): {"fg": None, "bg": "#D9F5D6", "bold": True, "align": "center"}}}

    def test_header_reads_source(self):
        h = sheetstyle.header("t", {"spreadsheet": "o", "sheet": "s1", "rows": 2})
        self.assertEqual((h["cols"], h["merges"], h["text"]), (5, self.H["merges"], self.H["text"]))
        self.merges.append((2, 1, 2, 3))
        with self.assertRaises(usersheet.SheetError):
            sheetstyle.header("t", {"spreadsheet": "o", "sheet": "s1", "rows": 2})

    def test_text_must_match(self):
        sheetstyle.check_header(self.H, [["分类", "单号", "定价", "数量"], ["", "", "", "1月", "2月"], ["x"]], "新页")
        with self.assertRaisesRegex(usersheet.SheetError, "B1"):
            sheetstyle.check_header(self.H, [["分类", "名称", "定价", "数量"], ["", "", "", "1月", "2月"]], "新页")

    def test_sheet_write_header_mismatch_creates_nothing(self):
        tab = {"title": "新页", "rows": [["分类", "名称"], ["", ""]], "header_from": {"spreadsheet": "o", "sheet": "s1", "rows": 2}}
        with mock.patch.object(usersheet, "_token", return_value="t"), mock.patch.object(userauth, "_ureq", side_effect=AssertionError("不该调接口")):
            with self.assertRaisesRegex(usersheet.SheetError, "表头要一样"):
                usersheet.write_private_spreadsheet(ME, "新表", [tab], "x", "t.x")
            with self.assertRaisesRegex(usersheet.SheetError, "header_from"):
                usersheet.write_private_spreadsheet(ME, "新表", [dict(tab, header_from={"sheet": "s1"})], "x", "t.x")

    def test_apply_and_read_back(self):
        calls = []
        with mock.patch.object(userauth, "_ureq", lambda t, m, p, step, **k: calls.append((p.rsplit("/", 1)[-1], k.get("json"))) or {}):
            self.assertEqual(sheetstyle.apply_header("t", "o", "s9", self.H), [])
            self.merges = [(1, 1, 1, 2)]
            self.assertEqual(sheetstyle.apply_header("t", "o", "s9", self.H), ["D1:E1 没合并上"])
        self.assertEqual([c[1]["range"] for c in calls if c[0] == "merge_cells"][:2], ["s9!A1:A2", "s9!D1:E1"])
        w = [c[1] for c in calls if c[0] == "dimension_range"][0]
        self.assertEqual((w["dimension"]["startIndex"], w["dimension"]["endIndex"], w["dimensionProperties"]), (1, 1, {"fixedSize": 80}))
        self.assertEqual(self.painted[0][(1, 1)], {"font": {"bold": True}, "foreColor": "#000000", "backColor": "#D9F5D6", "hAlign": 1})


if __name__ == "__main__":
    unittest.main()
