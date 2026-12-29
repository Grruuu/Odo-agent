"""base-build：搭多维表 + 公式列 + 仪表盘。假飞书：表、列、行、图都存在内存里。

    python3 -m unittest tests.test_basebuild -v
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  先清掉本机凭证再导入 odo（见 _isolate.py）
import copy
import json
import re
import unittest
from unittest import mock

from odo import basebuild as bb, policy, store  # noqa: E402
from odo.feishu import FeishuError  # noqa: E402

ME, OM = "ou_me", "om_ask"


def col(name, typ="text", **kw):
    return {"name": name, "type": typ, **kw}


def formula(name, exp):
    return col(name, "formula", expression=exp)


def chart(name, table, series, group, typ="column", pos=(0, 0, 12, 6), **cfg):
    return {"name": name, "type": typ, "position": list(pos),
            "data_config": {"table_name": table, "series": [{"field_name": s, "rollup": "SUM"} for s in series],
                            "group_by": [{"field_name": g, "mode": "integrated"} for g in group], **cfg}}


def spec(**kw):
    return {"name": "领用表", "tables": [
        {"name": "目标", "fields": [col("月份"), col("目标件数", "number"), formula("差距", "[实际]-[目标件数]"),
                                  formula("实际", "[领用].FILTER(CurrentValue.[领用月份]=[月份]).[件数].SUM()")],
         "rows": [{"月份": "2027-01", "目标件数": 10}, {"月份": "2027-02"}]},
        {"name": "领用", "fields": [col("客户ID"), col("型号"), col("件数", "number"), col("领用日期", "datetime"),
                                  formula("领用月份", 'TEXT([领用日期],"YYYY-MM")')]}],
        "dashboards": [{"name": "仪表盘", "blocks": [chart("每月领用", "目标", ["目标件数", "实际"], ["月份"]),
                                                chart("按型号", "领用", ["件数"], ["领用月份", "型号"], pos=(0, 6, 12, 6))]}],
        "sample": {"领用": [{"客户ID": "a", "型号": "BX-1024", "件数": 2, "领用日期": "2027-01-05 00:00:00"}]}, **kw}


class Feishu:
    """bases[app] = {tables: {名: {id, fields, rows}}, boards: {名: {id, blocks}}, owner, perm, public}"""
    def __init__(self):
        self.bases, self.calls, self.n, self.fail, self.code = {}, [], 0, {}, 800004000

    def new(self, name, perm=None):
        self.n += 1
        app = f"bas{self.n}"
        self.bases[app] = {"name": name, "tables": {"数据表": {"id": f"tbl_d{self.n}", "fields": [col("文本")], "rows": []}}, "boards": {},
                           "owner": "app", "perm": perm or {"app": "full_access"}, "public": {"link_share_entity": "tenant_readable"}}
        return app

    def id(self, p):
        self.n += 1
        return f"{p}{self.n}"

    def request(self, method, path, step, params=None, json=None, **kw):
        self.calls.append((method, step))
        nth = sum(1 for c in self.calls if c[1] == step)
        if (step, nth) in self.fail:
            raise self.fail[(step, nth)]
        body = copy.deepcopy(json or {})
        if path == "/base/v3/bases":
            return {"base_token": self.new(body["name"]), "url": "u"}
        if path == "/drive/v1/metas/batch_query":
            app = body["request_docs"][0]["doc_token"]
            return {"metas": [{"owner_id": self.bases[app]["owner"], "url": f"u/{app}", "title": self.bases[app]["name"]}]}
        app = re.search(r"/(bas\d+)", path).group(1)
        if app not in self.bases:
            raise FeishuError(step, 404, "没有了")
        b = self.bases[app]
        tail = path.split(app, 1)[1]
        if path.startswith("/drive/v1/files/"):
            del self.bases[app]
            return {}
        if path.startswith("/drive/"):
            return self.drive(b, method, tail, params or {}, body)
        by_id = {t["id"]: t for t in b["tables"].values()}
        if tail == "":
            return {"app": {"is_advanced": b.get("advanced", False)}}
        m = re.match(r"/tables/(\w+)(?:/views(?:/(\w+)(?:/(\w+))?)?)$", tail)
        if m:
            return self.view(by_id[m.group(1)], method, m.group(2), m.group(3), body)
        if tail.endswith("/records") and (params or {}).get("view_id"):
            return self.view_rows(by_id[tail.split("/")[2]], params)
        if tail == "/copy":
            new = self.new(body["name"])
            self.bases[new]["tables"] = copy.deepcopy(b["tables"])
            for t in self.bases[new]["tables"].values():
                t["rows"] = []
            self.bases[new]["boards"] = copy.deepcopy(b["boards"])
            return {"base_token": new}
        if tail == "/tables":
            if method == "POST":
                b["tables"][body["name"]] = {"id": self.id("tbl"), "fields": [], "rows": []}
                for f in body["fields"]:
                    self.field(b, b["tables"][body["name"]], f)
                return {"id": b["tables"][body["name"]]["id"]}
            return {"tables": [{"name": n, "id": t["id"]} for n, t in b["tables"].items()]}
        m = re.match(r"/tables/(\w+)/fields/(\w+)$", tail)
        if m:
            assert method == "PUT" and "relink" not in body
            f = next(x for x in by_id[m.group(1)]["fields"] if x["id"] == m.group(2))
            assert (f["type"] == "link") == (body["type"] == "link")
            f.update({**body, "link_table": b["tables"][body["link_table"]]["id"]} if body["type"] == "link" else body)
            return {}
        m = re.match(r"/tables/(\w+)(/fields|/records/batch_create|/records)?$", tail)
        if m:
            t = by_id[m.group(1)]
            if method == "DELETE":
                b["tables"] = {n: x for n, x in b["tables"].items() if x is not t}
            elif m.group(2) == "/fields" and method == "POST":
                self.field(b, t, body)
            elif m.group(2) == "/fields" and path.startswith("/bitable/"):
                return {"items": [{"field_name": f["name"], "is_primary": i == 0} for i, f in enumerate(t["fields"])]}
            elif m.group(2) == "/fields":
                return {"fields": copy.deepcopy(t["fields"])}
            elif m.group(2) == "/records/batch_create":
                t["rows"] += [dict(zip(body["fields"], r)) for r in body["rows"]]
            else:
                return {"items": [{"record_id": f"rec_{t['id']}_{i}", "fields": r} for i, r in enumerate(t["rows"])]}
            return {}
        return self.dash(b, method, tail, body)

    def views(self, t):
        return t.setdefault("views", [{"id": self.id("vew"), "name": "表格", "type": "grid", "visible": None, "group": []}])

    def view(self, t, method, vid, part, body):
        if not vid:
            return {"views": [{k: v[k] for k in ("id", "name", "type")} for v in self.views(t)]}
        v = next(x for x in self.views(t) if x["id"] == vid)
        if method == "PUT":
            v[{"visible_fields": "visible"}.get(part, part)] = body[{"group": "group_config"}.get(part, part)]
        if part == "visible_fields":
            return list(v["visible"] or [f["name"] for f in t["fields"]])
        return list(v["group"]) if part == "group" else {k: v[k] for k in ("id", "name", "type")}

    def view_rows(self, t, params):
        """看得见的列在前，分组用的隐藏列在后；公式照写法出一个固定的字；一页最多 2 行，好走到翻页"""
        v = next(x for x in self.views(t) if x["id"] == params["view_id"])
        head = list(v["visible"] or [f["name"] for f in t["fields"]])
        head += [g["field"] for g in v["group"] if g["field"] not in head]
        exp = {f["name"]: f.get("expression") for f in t["fields"]}
        rows = [r for r in t["rows"] if not v.get("only") or r.get(v["only"][0]) == v["only"][1]]
        for g in v["group"]:
            rows = sorted(rows, key=lambda r: str(r.get(g["field"])))
        at = params["offset"]
        page = rows[at:at + 2]
        self.late = max(getattr(self, "late", 0) - 1, 0)
        return {"fields": head, "data": [[(None if self.late else f"={exp[c]}") if exp.get(c) else copy.deepcopy(r.get(c)) for c in head] for r in page],
                "has_more": at + 2 < len(rows)}

    def field(self, b, t, f):
        """飞书建列时就认名字：用到的表和列得先有；关联和查找引用存成编号"""
        every = {x["name"] for y in b["tables"].values() for x in y["fields"]} | set(b["tables"])
        lost = bb._refs(f.get("expression")) - every
        assert not lost, f"公式建早了：{lost}"
        f = {**f, "id": self.id("fld")}
        if f["type"] == "link":
            f["link_table"] = b["tables"][f["link_table"]]["id"]
        if f["type"] == "lookup":
            src = b["tables"][f["from"]]
            f.update({"from": src["id"], "select": next(x["id"] for x in src["fields"] if x["name"] == f["select"])})
        t["fields"].append(f)

    def dash(self, b, method, tail, body):
        if tail == "/dashboards":
            if method == "POST":
                b["boards"][body["name"]] = {"id": self.id("blk"), "blocks": []}
                return {"dashboard_id": b["boards"][body["name"]]["id"]}
            return {"items": [{"name": n, "dashboard_id": d["id"]} for n, d in b["boards"].items()], "has_more": False}
        m = re.match(r"/dashboards/blocks/(\w+)/data$", tail)
        blocks = [x for d in b["boards"].values() for x in d["blocks"]]
        if m:
            cfg = next(x for x in blocks if x["block_id"] == m.group(1))["data_config"]
            if "progress" in cfg:
                return {"dimensions": [], "measures": [], "main_data": [{a: {"value": self.end(b, cfg["progress"][k])} for a, k in (("cur", "current"), ("target", "target"))}]}
            rows = next(t for n, t in b["tables"].items() if n == cfg["table_name"])["rows"]
            g = [x["field_name"] for x in cfg["group_by"]]
            s = [x["field_name"] for x in cfg["series"]]
            return {"dimensions": [{"alias": f"dim_{x}", "field_name": x} for x in g], "measures": [{"alias": f"me_{x}", "field_name": x} for x in s],
                    "main_data": [{**{f"dim_{x}": {"value": r.get(x)} for x in g}, **{f"me_{x}": {"value": r.get(x)} for x in s}} for r in rows]}
        m = re.match(r"/dashboards/(\w+)/blocks(?:/(\w+))?$", tail)
        d = next(x for x in b["boards"].values() if x["id"] == m.group(1))
        if method == "DELETE":
            d["blocks"] = [x for x in d["blocks"] if x["block_id"] != m.group(2)]
            return {}
        if method == "PATCH":      # 没提到的设置留着旧的；给空才清掉；筛选值存成列表
            assert "type" not in body
            x = next(x for x in d["blocks"] if x["block_id"] == m.group(2))
            cfg = body.pop("data_config", {})
            for c in (cfg.get("filter") or {}).get("conditions") or []:
                c["value"] = c["value"] if isinstance(c["value"], list) else [c["value"]]
            x.update(body)
            x["data_config"] = {k: v for k, v in {**x["data_config"], **cfg}.items() if v is not None}
            return {"block": copy.deepcopy(x)}
        if method == "POST":
            x = {**body, "block_id": self.id("cht")}
            for g in x["data_config"].get("group_by") or []:   # 飞书会自己补默认排序和显示设置
                g.setdefault("sort", {"type": "group"})
            ends = [v for v in (x["data_config"].get("progress") or {}).values() if isinstance(v, dict)]
            for c in [c for y in (x["data_config"], *ends) for c in (y.get("filter") or {}).get("conditions") or []]:   # 筛选值交一个，存成列表
                if "value" in c and not isinstance(c["value"], list):
                    c["value"] = [c["value"]]
            x["data_config"].setdefault("viewModel", {})
            d["blocks"].append(x)
            return {"block": {"block_id": x["block_id"]}}
        if m.group(2):
            return {"block": copy.deepcopy(next(x for x in d["blocks"] if x["block_id"] == m.group(2)))}
        return {"items": [{k: x.get(k) for k in ("name", "block_id", "type", "position")} for x in d["blocks"]], "has_more": False}

    def end(self, b, src):
        """进度图一头的数：没有行、没填的，飞书给 0"""
        if src["type"] == "custom":
            return src["value"]
        conds = (src.get("filter") or {}).get("conditions") or []
        rows = [r for r in b["tables"][src["table_name"]]["rows"] if all(r.get(c["field_name"]) in c["value"] for c in conds)]
        return sum(r.get(src["series"][0]["field_name"]) or 0 for r in rows)

    def drive(self, b, method, tail, params, body):
        if tail == "/members/auth":
            return {"auth_result": b["perm"].get("app") in bb.EDIT}
        if tail == "/members/transfer_owner":
            assert params["remove_old_owner"] == "false" and params["old_owner_perm"] == "full_access"
            b["owner"] = body["member_id"]
            b["perm"][body["member_id"]] = "full_access"
            return {}
        if tail == "/members":
            return {"items": [{"member_id": k, "perm": v} for k, v in b["perm"].items()]}
        if method == "PATCH":
            b["public"].update(body)
        return {"permission_public": b["public"]}


class Case(unittest.TestCase):
    def setUp(self):
        self.f = Feishu()
        for p in (mock.patch.object(bb, "client", lambda: self.f), mock.patch.object(bb.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        store.db().execute("DELETE FROM meta")
        store.db().execute("DELETE FROM user_writes")
        store.db().commit()

    def go(self, s=None, om=OM, **kw):
        return bb.build(ME, om, s or spec(), "搭表", "odo.base", **kw)

    def theirs(self, perm=None):
        """他自己的一份：目标表填了数，领用表填了一行"""
        app = self.f.new("他的表", perm or {ME: "edit", "app": "edit"})
        self.f.bases[app].update(owner=ME, tables={
            "目标": {"id": "tblA", "fields": [col("月份"), col("目标件数", "number")], "rows": [{"月份": "2027-01", "目标件数": 88}]},
            "领用": {"id": "tblB", "fields": [col("客户ID"), col("型号"), col("件数", "number"), col("领用日期", "datetime")], "rows": [{"客户ID": "x", "件数": 3}]}})
        return app


class NewBase(Case):
    def test_build_verify_hand_over(self):
        r = self.go()
        self.assertEqual((r["status"], r["problems"]), ("done", []))
        b = self.f.bases[r["app"]]
        self.assertEqual(sorted(b["tables"]), ["目标", "领用"])   # 自带的空表删掉了
        self.assertEqual([f["name"] for f in b["tables"]["目标"]["fields"]], ["月份", "目标件数", "实际", "差距"])   # 差距用到实际，只好排到它后面
        self.assertEqual(b["tables"]["目标"]["rows"], [{"月份": "2027-01", "目标件数": 10}, {"月份": "2027-02", "目标件数": None}])
        self.assertEqual(b["tables"]["领用"]["rows"], [])   # sample 不进真表
        self.assertEqual((b["owner"], b["public"]["link_share_entity"], b["perm"]["app"]), (ME, "closed", "full_access"))
        self.assertTrue(r["owner_is_user"])
        self.assertEqual(r["charts"][0]["points"][0], {"月份": "2027-01", "目标件数": 10, "实际": None})
        self.assertEqual(store.db().execute("SELECT open_id, app_token, status FROM user_writes").fetchone()[:], (ME, r["app"], "done"))

    def test_rerun_same_message_adds_nothing(self):
        a = self.go()
        b = self.go()
        self.assertEqual(a["app"], b["app"])
        self.assertEqual(len(self.f.bases), 1)
        self.assertEqual(sum(len(v) for v in b["added"].values()), 0)
        self.assertEqual(len(self.f.bases[a["app"]]["tables"]["目标"]["rows"]), 2)
        self.assertEqual(sum(1 for c in self.f.calls if c[1] == "把多维表转给本人"), 1)

    def test_filter_value_read_back_as_list(self):
        s = spec()
        s["dashboards"][0]["blocks"][0]["data_config"]["filter"] = {"conjunction": "and", "conditions": [{"field_name": "月份", "operator": "is", "value": "2027-01"}]}
        self.assertEqual(self.go(s)["problems"], [])

    def test_resume_after_break(self):
        """断在写行之前：重跑接着来，行补上，不另建一份"""
        self.f.fail[("写行", 1)] = FeishuError("写行", 500, "断了")
        with self.assertRaises(FeishuError):
            self.go()
        self.assertEqual(next(iter(self.f.bases.values()))["owner"], "app")   # 没建完不转给他
        r = self.go()
        self.assertEqual((r["status"], len(self.f.bases)), ("done", 1))
        self.assertEqual(len(self.f.bases[r["app"]]["tables"]["目标"]["rows"]), 2)

    def test_dashboard_not_ready_is_retried(self):
        self.f.fail[("建图「每月领用」", 1)] = FeishuError("建图", 800004014, "GetLatestDashboardSnapshot fail")
        self.assertEqual(self.go()["status"], "done")

    def test_read_limited_is_retried_and_nothing_built_twice(self):
        """实测：读回核对时被飞书限流（800004135 … limited），图都建好了却报失败"""
        for n in (1, 2, 5):
            self.f.fail[("读图表设置", n)] = FeishuError("读图表设置", 800004135, "the method：GenericInvokeForBaseSDK limited")
        r = self.go()
        self.assertEqual((r["status"], r["problems"], r["owner_is_user"]), ("done", [], True))
        self.assertEqual(sum(1 for c in self.f.calls if c[1].startswith("建图")), 2)

    def test_timeout_only_reads_are_retried(self):
        """实测：读列时飞书内部超时（800100001）；写的超时不知道成没成，不能再写一次"""
        slow = lambda s: FeishuError(s, 800100001, "internal_error: request timeout")
        self.f.fail[("读列", 2)] = slow("读列")
        self.assertEqual(self.go()["status"], "done")
        self.f.fail[("加列「目标.实际」", 2)] = slow("加列")
        with self.assertRaises(FeishuError):
            self.go(spec(name="另一份"), om="om_2")
        self.assertEqual(sum(1 for c in self.f.calls if c[1] == "加列「目标.实际」"), 2)

    def test_chart_lost_filter_is_reported_and_not_handed_over(self):
        s = spec()
        s["dashboards"][0]["blocks"][1]["data_config"]["filter"] = {"conjunction": "and", "conditions": [{"field_name": "领用日期", "operator": "isNotEmpty"}]}
        real = self.f.dash

        def drop(b, method, tail, body):
            (body.get("data_config") or {}).pop("filter", None)
            return real(b, method, tail, body)
        with mock.patch.object(self.f, "dash", drop):
            r = self.go(s)
        self.assertEqual(r["status"], "failed")
        self.assertIn("筛选", r["problems"][0])
        self.assertEqual(self.f.bases[r["app"]]["owner"], "app")


class Links(Case):
    def shops(self):
        """日更表排在前面、门店和总额排在后面，关联和查找引用都要等它们"""
        look = {"from": "总额", "select": "总GMV", "where": {"logic": "and", "conditions": [["日期", "==", {"type": "field_ref", "field": "日期"}]]}}
        return {"name": "日更", "tables": [
            {"name": "门店", "fields": [col("店名")], "rows": [{"店名": "PH"}, {"店名": "VN"}]},
            {"name": "日更", "fields": [col("日期", "datetime"), col("门店", "link", link_table="门店"), col("本币"), formula("数字", "VALUE([本币])"),
                                      col("总GMV", "lookup", **look), formula("占比", "[数字]/[总GMV]"), col("视频数", "number")],
             "rows": [{"日期": "2027-01-01 00:00:00", "门店": "VN", "本币": "3"}, {"日期": "2027-01-02 00:00:00"}]},
            {"name": "总额", "fields": [col("日期", "datetime"), col("总GMV", "number")]}]}

    def test_column_order_is_kept(self):
        r = self.go(self.shops())
        self.assertEqual((r["status"], r["problems"]), ("done", []))
        t = self.f.bases[r["app"]]["tables"]
        self.assertEqual([f["name"] for f in t["日更"]["fields"]], ["日期", "门店", "本币", "数字", "总GMV", "占比", "视频数"])
        self.assertEqual([x["门店"] for x in t["日更"]["rows"]], [[{"id": f"rec_{t['门店']['id']}_1"}], None])
        self.assertEqual(sum(1 for c in self.f.calls if c[1].startswith("加列")), 3)   # 前四列跟表一起建，总额没建好之前后面的都等着
        self.assertEqual(sum(len(v) for v in self.go(self.shops())["added"].values()), 0)

    def test_link_to_missing_row_or_table(self):
        s = self.shops()
        s["tables"][1]["rows"][0]["门店"] = "TH"
        with self.assertRaisesRegex(bb.BuildError, "TH"):
            self.go(s)
        s = self.shops()
        s["tables"][1]["fields"][4]["select"] = "没有"
        with self.assertRaises(bb.BuildError) as e:
            self.go(s, om="om_2")
        self.assertIn("总额.没有", e.exception.extra["problems"][0])

    def test_link_to_other_table_is_conflict(self):
        r = self.go(self.shops())
        s = {**self.shops(), "app": r["app"]}
        s["tables"][1]["fields"][1]["link_table"] = "总额"
        with self.assertRaises(bb.BuildError) as e:
            self.go(s)
        self.assertIn("连的是别的表", e.exception.extra["conflicts"][0])


class Existing(Case):
    def more(self, app):
        s = spec(app=f"https://x.feishu.cn/base/{app}?table=tblA")
        return s

    def test_only_adds(self):
        app = self.theirs()
        before = copy.deepcopy(self.f.bases[app])
        r = self.go(self.more(app))
        b = self.f.bases[app]
        self.assertEqual(r["status"], "done")
        for t in ("目标", "领用"):
            self.assertEqual(b["tables"][t]["rows"], before["tables"][t]["rows"])   # 他填的一行没动，rows 也不往已有的表里写
            self.assertEqual(b["tables"][t]["fields"][:len(before["tables"][t]["fields"])], before["tables"][t]["fields"])
        self.assertEqual((b["public"], b["owner"]), (before["public"], ME))
        self.assertNotIn("把多维表转给本人", [c[1] for c in self.f.calls])

    def test_handover_keeps_share_setting(self):
        app = self.theirs()
        self.f.bases[app]["owner"] = "app"
        r = self.go(self.more(app), handover=True)
        self.assertTrue(r["owner_is_user"])
        self.assertEqual(self.f.bases[app]["public"]["link_share_entity"], "tenant_readable")

    def test_conflict_changes_nothing(self):
        app = self.theirs()
        self.f.bases[app]["tables"]["目标"]["fields"].append(formula("实际", "1+1"))
        before = copy.deepcopy(self.f.bases[app])
        with self.assertRaises(bb.BuildError) as e:
            self.go(self.more(app))
        self.assertIn("是别的公式", e.exception.extra["conflicts"][0])
        self.assertEqual(self.f.bases[app], before)

    def test_same_formula_other_spacing_is_kept(self):
        app = self.theirs()
        self.f.bases[app]["tables"]["领用"]["fields"].append(formula("领用月份", 'TEXT( [领用日期], "YYYY-MM" )'))
        self.assertIn("领用.领用月份", self.go(self.more(app))["already"])

    def test_who_may(self):
        for perm, word in (({ME: "view", "app": "edit"}, "没看到他能编辑"), ({"app": "edit"}, "没看到他能编辑"), ({ME: "edit", "app": "view"}, "只能看")):
            app = self.theirs(perm)
            with self.assertRaisesRegex(bb.BuildError, word):
                self.go(self.more(app), dry_run=True)

    def test_dry_run_writes_nothing(self):
        app = self.theirs()
        before = copy.deepcopy(self.f.bases)
        r = self.go(self.more(app), dry_run=True)
        self.assertEqual(r["add"]["fields"], ["目标.差距", "目标.实际", "领用.领用月份"])
        self.assertEqual(self.f.bases, before)


class CopyView(Case):
    """照视图复制成一张新表"""
    SEEN = ["客户", "链接", "负责人", "互动率", "点赞", "日期"]

    def source(self, **kw):
        app = self.f.new("总览", {ME: "full_access", "app": "edit"})
        fields = [col("客户"), col("邮箱"), col("地址"), col("进度", "select", options=[{"name": "已发布"}]), col("点赞", "number"),
                  col("日期", "datetime", style={"format": "yyyy/MM/dd"}), col("链接"), col("月份", "select", options=[{"name": "10"}, {"name": "12"}]),
                  col("负责人", "user", multiple=True, default_value=[{"id": "ou_me"}]), formula("互动率", "[点赞]*2"), formula("热度", "[地址]")]
        rows = [{"客户": f"[k{i}](https://x/{i})", "邮箱": "secret@x", "地址": "secret 路", "进度": ["已发布"] if i != 3 else ["待发布"], "点赞": n,
                 "日期": "2026-12-01T00:00:00.000+08:00" if n else None, "链接": f"https://y/{i}\nhttps://z/{i}", "月份": [m],
                 "负责人": [{"id": "ou_a", "name": "甲"}]} for i, (n, m) in enumerate([(5, "12"), (0, "10"), (None, "12"), (9, "12"), (7, "10")])]
        self.f.bases[app].update(owner=ME, tables={"名单": {"id": "tblS", "fields": [{**f, "id": f"fldS{i}"} for i, f in enumerate(fields)], "rows": rows,
            "views": [{"id": "vewS", "name": "交付", "type": "grid", "visible": list(self.SEEN), "group": [{"field": "月份", "desc": False}], "only": ("进度", ["已发布"]), **kw}]}})
        return app

    def one(self, app, name="附表", link=None):
        return {"app": app, "tables": [{"name": name, "copy_view": link or f"https://x.feishu.cn/base/{app}?table=tblS&view=vewS"}]}

    def test_same_columns_rows_and_order(self):
        app = self.source()
        before = copy.deepcopy(self.f.bases[app]["tables"]["名单"])
        r = self.go(self.one(app))
        self.assertEqual((r["status"], r["problems"]), ("done", []))
        t = self.f.bases[app]["tables"]["附表"]
        self.assertEqual({f["name"] for f in t["fields"]}, {*self.SEEN, "月份"})
        self.assertEqual((t["views"][0]["visible"], t["views"][0]["group"]), (self.SEEN, [{"field": "月份", "desc": False}]))   # 月份只用来分组，照样看不见
        self.assertEqual([x["客户"][:3] for x in t["rows"]], ["[k1", "[k4", "[k0", "[k2"])   # 跟页面上一样的顺序，没发布的不带
        self.assertEqual([x["点赞"] for x in t["rows"]], [0, 7, 5, None])                    # 0 和空着是两回事
        self.assertNotIn("secret", str(t))
        self.assertNotIn("default_value", str(t["fields"]))
        self.assertEqual(self.f.bases[app]["tables"]["名单"], before)
        got = r["copied"][0]
        self.assertEqual((got["rows"], got["columns"], got["cells_checked"], got["same"]), (4, self.SEEN, 28, True))
        self.assertIn(f"table={t['id']}", got["url"])

    def test_dry_run_shows_what_and_writes_nothing(self):
        app = self.source()
        before = copy.deepcopy(self.f.bases)
        r = self.go(self.one(app), dry_run=True)["copy"][0]
        self.assertEqual((r["from_view"], r["columns"], r["hidden_for_group"], r["rows"]), ("交付", self.SEEN, ["月份"], 4))
        self.assertEqual(r["not_copied"], ["邮箱", "地址", "进度", "热度"])
        self.assertEqual(r["first_rows"][0][0], "[k1](https://x/1)")
        self.assertNotIn("secret", str(r))
        self.assertEqual(self.f.bases, before)

    def test_trial_leaves_people_blank_and_deletes(self):
        app = self.source()
        seen, real = [], self.f.request

        def spy(method, path, step, **kw):
            if step == "写行":
                seen.append(copy.deepcopy(kw["json"]))
            return real(method, path, step, **kw)
        with mock.patch.object(self.f, "request", spy):
            r = self.go(self.one(app), try_only=True)
        self.assertEqual((r["status"], r["problems"], r["copied"][0]["same"]), ("trial", [], True))
        self.assertNotIn("ou_a", str(seen))
        self.assertEqual((list(self.f.bases), list(self.f.bases[app]["tables"])), ([app], ["名单"]))

    def test_wrong_cell_is_reported(self):
        app = self.source()
        real = self.f.request

        def lose(method, path, step, **kw):
            if step == "写行":
                kw["json"]["rows"][1][kw["json"]["fields"].index("点赞")] = None
            return real(method, path, step, **kw)
        with mock.patch.object(self.f, "request", lose):
            r = self.go(self.one(app))
        self.assertEqual((r["status"], r["problems"]), ("failed", ["「附表」第 2 行「点赞」：源 7，新表 None"]))

    def test_formula_not_ready_is_waited(self):
        app = self.source()
        real = self.f.request

        def slow(method, path, step, **kw):
            if step == "设分组":
                self.f.late = 3
            return real(method, path, step, **kw)
        with mock.patch.object(self.f, "request", slow):
            self.assertEqual(self.go(self.one(app))["status"], "done")

    def test_rerun_leaves_his_edits_alone(self):
        app = self.source()
        self.go(self.one(app))
        self.f.bases[app]["tables"]["附表"]["rows"][0]["点赞"] = 999
        self.f.bases[app]["tables"]["名单"]["views"][0]["visible"].append("地址")
        before = copy.deepcopy(self.f.bases)
        r = self.go(self.one(app))
        self.assertEqual((r["status"], r["already"]), ("done", ["附表"]))
        self.assertEqual(self.f.bases, before)

    def test_break_before_rows_then_rerun(self):
        app = self.source()
        self.f.fail[("写行", 1)] = FeishuError("写行", 500, "断了")
        with self.assertRaises(FeishuError):
            self.go(self.one(app))
        r = self.go(self.one(app))
        self.assertEqual((r["status"], len(self.f.bases[app]["tables"]["附表"]["rows"])), ("done", 4))

    def test_stops_before_writing(self):
        def stop(word, link=None, name="附表", **view):
            app = self.source(**view)
            before = copy.deepcopy(self.f.bases)
            with self.assertRaises(bb.BuildError) as e:
                self.go(self.one(app, name, link and link.format(app=app)))
            self.assertIn(word, str(e.exception) + "；".join(e.exception.extra.get("problems") or []))
            self.assertEqual(self.f.bases, before)
        stop("已经有叫「名单」", name="名单")
        stop("没写 name", name="")
        stop("app 这份文件里", link="https://x.feishu.cn/base/basOther?table=tblS&view=vewS")
        stop("table= 和 view=", link="https://x.feishu.cn/base/{app}?table=tblS")
        stop("不是表格视图", type="kanban")
        stop("公式列「热度」用到了没带过去的「地址」", visible=["客户", "热度"])

    def test_column_that_cannot_be_copied(self):
        app = self.source(visible=["客户", "截图", "国家"])
        self.f.bases[app]["tables"]["名单"]["fields"] += [col("截图", "attachment"), col("国家", "select", dynamic_options_source={"table_id": "t"})]
        with self.assertRaises(bb.BuildError) as e:
            self.go(self.one(app))
        self.assertEqual(e.exception.extra["problems"], ["「截图」是 attachment 列", "「国家」的选项是从别的表带过来的"])

    def test_advanced_permission_needs_manager(self):
        app = self.source()
        self.f.bases[app].update(advanced=True, perm={ME: "edit", "app": "edit"})
        with self.assertRaisesRegex(bb.BuildError, "高级权限"):
            self.go(self.one(app), dry_run=True)
        self.f.bases[app]["perm"][ME] = "full_access"
        self.assertEqual(self.go(self.one(app), dry_run=True)["status"], "dry_run")

    def test_needs_app(self):
        with self.assertRaisesRegex(bb.BuildError, "app 这份文件里"):
            self.go({"name": "新的", "tables": self.one("bas1")["tables"]})


class Change(Case):
    """改已有的图、去掉图"""
    IS = {"conjunction": "and", "conditions": [{"field_name": "月份", "operator": "is", "value": "2027-01"}]}

    def setUp(self):
        super().setUp()
        self.app = self.theirs()
        self.go(spec(app=self.app), om="om_first")

    def board(self):
        return {b["name"]: b for b in self.f.bases[self.app]["boards"]["仪表盘"]["blocks"]}

    def edit(self, blocks=(), remove=(), om="om_edit", **kw):
        return self.go({"app": self.app, "dashboards": [{"name": "仪表盘", "blocks": list(blocks), "remove": list(remove)}]}, om=om, **kw)

    def test_change_name_filter_and_place(self):
        was = self.board()
        new = {**chart("每月领用实际", "目标", ["实际"], ["月份"], pos=(0, 12, 6, 6), filter=self.IS), "replace": "每月领用"}
        r = self.edit([new])
        self.assertEqual((r["status"], r["problems"], r["added"]["changed"]), ("done", [], ["仪表盘.每月领用实际"]))
        now = self.board()
        x = now["每月领用实际"]
        self.assertEqual((x["block_id"], x["position"], len(x["data_config"]["series"])), (was["每月领用"]["block_id"], dict(zip("xywh", (0, 12, 6, 6))), 1))
        self.assertEqual(now["按型号"], was["按型号"])
        again = self.edit([new])
        self.assertEqual(sum(len(v) for v in again["added"].values()), 0)

    def test_old_filter_is_cleared(self):
        base = chart("每月领用", "目标", ["目标件数", "实际"], ["月份"])
        self.edit([{**chart("每月领用", "目标", ["目标件数", "实际"], ["月份"], filter=self.IS), "replace": "每月领用"}])
        self.assertIn("filter", self.board()["每月领用"]["data_config"])
        r = self.edit([{**base, "replace": "每月领用"}], om="om_back")
        self.assertEqual(r["problems"], [])
        self.assertNotIn("filter", self.board()["每月领用"]["data_config"])

    def test_only_number_format(self):
        card = lambda n, **kw: {"name": "本月", "type": "statistics", "data_config": {"table_name": "目标", "series": [{"field_name": "实际", "rollup": "SUM"}], "group_by": [],
                                                                                    "number_format": {"formatName": "digital", "precision": n}}, **kw}
        self.edit([card(0)], om="om_card")
        self.assertEqual(self.edit([card(2, replace="本月")])["added"]["changed"], ["仪表盘.本月"])
        self.assertEqual(self.board()["本月"]["data_config"]["number_format"]["precision"], 2)

    def test_remove_keeps_tables_and_undo(self):
        was, tables = self.board()["按型号"], copy.deepcopy(self.f.bases[self.app]["tables"])
        r = self.edit(remove=["按型号"])
        self.assertEqual((r["status"], r["added"]["removed"], list(self.board())), ("done", ["仪表盘.按型号"], ["每月领用"]))
        self.assertEqual(self.f.bases[self.app]["tables"], tables)
        undo = json.loads(store.db().execute("SELECT result FROM user_writes ORDER BY id DESC LIMIT 1").fetchone()[0])["undo"]
        self.assertEqual((undo[0]["name"], undo[0]["type"], undo[0]["data_config"]), ("按型号", "column", was["data_config"]))
        self.assertEqual(sum(len(v) for v in self.edit(remove=["按型号"])["added"].values()), 0)      # 同一条消息重跑：去掉过了，不算写错
        with self.assertRaises(bb.BuildError) as e:
            self.edit(remove=["按型号"], om="om_other")
        self.assertIn("现在是：每月领用", e.exception.extra["conflicts"][0])

    def test_break_halfway_then_rerun(self):
        new = {**chart("改名了", "目标", ["实际"], ["月份"]), "replace": "每月领用"}
        self.f.fail[("改图「改名了」", 1)] = FeishuError("改图", 500, "断了")
        with self.assertRaises(FeishuError):
            self.edit([new], ["按型号"])
        r = self.edit([new], ["按型号"])
        self.assertEqual((r["status"], r["problems"], list(self.board())), ("done", [], ["改名了"]))
        key = next(k for k in (f"base_build:om_edit:{ME}:{self.app}",) if store.get_meta(k))
        self.assertEqual([u["name"] for u in store.get_meta(key)["undo"]], ["每月领用", "按型号", "每月领用"])

    def test_refused(self):
        was = copy.deepcopy(self.f.bases[self.app])
        for kw, word in ((dict(blocks=[{**chart("x", "目标", ["实际"], ["月份"]), "replace": "没这张"}]), "要改的图「没这张」没有"),
                         (dict(remove=["没这张"]), "要去掉的图「没这张」没有"),
                         (dict(blocks=[{**chart("每月领用", "目标", ["实际"], ["月份"], typ="line"), "replace": "每月领用"}]), "类型改不了"),
                         (dict(blocks=[{**chart("按型号", "目标", ["实际"], ["月份"]), "replace": "每月领用"}]), "已经有一张了"),
                         (dict(blocks=[chart("每月领用", "目标", ["实际"], ["月份"])]), '加 "replace"')):
            with self.assertRaises(bb.BuildError) as e:
                self.edit(**kw)
            self.assertIn(word, e.exception.extra["conflicts"][0])
        for kw in (dict(blocks=[{**chart("每月领用", "目标", ["实际"], ["月份"]), "replace": "每月领用"}], remove=["每月领用"]), dict(remove=["按型号", "按型号"])):
            with self.assertRaises(bb.BuildError) as e:
                self.edit(**kw)
            self.assertIn("写了两遍", e.exception.extra["problems"][0])
        self.assertEqual(self.f.bases[self.app], was)

    def test_dry_run_and_trial_leave_theirs_alone(self):
        was = copy.deepcopy(self.f.bases)
        new = {**chart("改名了", "目标", ["实际"], ["月份"]), "replace": "每月领用"}
        d = self.edit([new], ["按型号"], dry_run=True)
        self.assertEqual((d["add"]["changed"], d["add"]["removed"], [u["name"] for u in d["now"]]), (["仪表盘.改名了"], ["仪表盘.按型号"], ["每月领用", "按型号"]))
        t = self.edit([new], ["按型号"], try_only=True)
        self.assertEqual((t["status"], t["problems"]), ("trial", []))
        self.assertEqual(self.f.bases, was)

    def test_pushed_aside_is_put_back_or_reported(self):
        """改的过程里别的图被顶开：再摆一次；怎么都摆不到位就报出来"""
        new = {**chart("每月领用", "目标", ["目标件数", "实际"], ["月份"], pos=(0, 6, 12, 6)), "replace": "每月领用"}
        real, stuck = self.f.dash, []

        def push(b, method, tail, body):
            if method == "PATCH" and "position" in body and (stuck or not self.pushed):
                self.pushed = True
                body["position"] = {"x": 0, "y": 40, "w": 12, "h": 6}
            return real(b, method, tail, body)
        self.pushed = False
        with mock.patch.object(self.f, "dash", push):
            self.assertEqual(self.edit([new])["problems"], [])
            self.assertEqual(self.board()["每月领用"]["position"]["y"], 6)
            stuck.append(1)
            new["position"] = [0, 3, 12, 6]
            self.assertIn("没改成", self.edit([new], om="om_stuck")["problems"][0])


class Progress(Case):
    """进度图"""
    def bar(self, month="2027-01", name="本月进度", look=None, **ends):
        src = lambda f: {"type": "field", "table_name": "目标", "series": [{"field_name": f, "rollup": "SUM"}],
                         "filter": {"conjunction": "and", "conditions": [{"field_name": "月份", "operator": "is", "value": month}]}}
        rules = {"progress": {"shape": "bar", "color": "#3370FF"}, "theme": {"fontColor": "#F5222D"}} if look is None else look
        return {"name": name, "type": "progress", "position": [0, 0, 4, 2],
                "data_config": {"progress": {"type": "value", "current": src("实际件数"), "target": src("目标件数"), **ends}, "viewModel": {"rules": rules}}}

    def board(self, *blocks, remove=(), **kw):
        return {"name": "领用表", "tables": [{"name": "目标", "fields": [col("月份"), col("目标件数", "number"), col("实际件数", "number")],
                                            "rows": [{"月份": "2027-01", "目标件数": 100, "实际件数": 84}, {"月份": "2027-02", "目标件数": 100, "实际件数": 150}, {"月份": "2027-03", "实际件数": 5}]}],
                "dashboards": [{"name": "盘", "blocks": list(blocks), **({"remove": list(remove)} if remove else {})}], **kw}

    def test_under_over_and_no_target(self):
        r = self.go(self.board(self.bar(), self.bar("2027-02", "超额"), self.bar("2027-03", "没填目标"), self.bar(name="固定目标", target={"type": "custom", "value": 200})))
        self.assertEqual((r["status"], r["problems"]), ("done", []))
        self.assertEqual([c["points"] for c in r["charts"]], [[{"当前": 84, "目标": 100}], [{"当前": 150, "目标": 100}], [{"当前": 5, "目标": 0}], [{"当前": 84, "目标": 200}]])
        self.assertEqual(sum(len(v) for v in self.go(self.board(self.bar()))["added"].values()), 0)

    def test_number_cards_become_one_bar(self):
        card = lambda f: {"name": f, "type": "statistics", "position": [0, 0, 3, 3], "data_config": {"table_name": "目标", "series": [{"field_name": f, "rollup": "SUM"}], "group_by": []}}
        app = self.go(self.board(card("目标件数"), card("实际件数")))["app"]
        self.f.bases[app]["perm"][ME] = "full_access"
        s = {"app": app, "dashboards": [{"name": "盘", "blocks": [self.bar()], "remove": ["目标件数", "实际件数"]}]}
        r = self.go(s, om="om_2")
        self.assertEqual((r["status"], [b["type"] for b in self.f.bases[app]["boards"]["盘"]["blocks"]]), ("done", ["progress"]))

    def test_lost_part_is_reported(self):
        """读回来跟交的不一样：哪一头、丢了什么都要说出来，不能当成建好了"""
        want = self.bar()
        for path, value, word in ((("progress", "target", "filter"), {}, "目标的筛选"), (("progress", "current", "table_name"), "别的", "当前的来源表"),
                                  (("progress", "target", "type"), "custom", "目标"), (("viewModel", "rules", "progress", "color"), "#FFA53D", "条的颜色"),
                                  (("viewModel", "rules", "theme"), {}, "字的颜色")):
            got = copy.deepcopy(want)
            at = got["data_config"]
            for k in path[:-1]:
                at = at[k]
            at[path[-1]] = value
            self.assertIn(word, bb._block_diff(want, got))
        self.assertEqual(bb._block_diff(self.bar(look={}), want), [])      # 没写样式的不比

    def test_change_color_and_source(self):
        app = self.go(self.board(self.bar()))["app"]
        edit = lambda b, om: self.go({"app": app, "dashboards": [{"name": "盘", "blocks": [{**b, "replace": "本月进度"}]}]}, om=om)
        r = edit(self.bar(look={"progress": {"shape": "circle", "color": "#ffa53d"}}), "om_2")
        self.assertEqual((r["problems"], r["added"]["changed"]), ([], ["盘.本月进度"]))
        r = edit(self.bar(target={"type": "custom", "value": 90}, look={}), "om_3")
        self.assertEqual((r["problems"], r["charts"][0]["points"]), ([], [{"当前": 84, "目标": 90}]))

    def test_refused(self):
        src = self.bar()["data_config"]["progress"]["current"]
        for b, word in ((self.bar(target=None), "目标（target）要写来源"), (self.bar(target={"type": "custom", "value": "100"}), "是个数字"),
                        (self.bar(current={**src, "table_name": "没有"}), "当前（current）的来源表「没有」"), (self.bar(current={**src, "count_all": True}), "只能写一个"),
                        (self.bar(current={**src, "series": src["series"] * 2}), "series 只能写一个"),
                        (self.bar(target={**src, "filter": {"conditions": [{"field_name": "没这列"}]}}), "没这列"), (self.bar(type="date"), "要写 value"),
                        (self.bar(look={"progress": {"shape": "ring"}}), "shape 只能是"), (self.bar(look={"theme": {"fontColor": "red"}}), "#3370FF 这样")):
            with self.assertRaises(bb.BuildError) as e:
                self.go(self.board(b))
            self.assertIn(word, "；".join(e.exception.extra["problems"]))
        self.assertEqual(self.f.bases, {})


class Relink(Links):
    """关联的那张表被删了（例如「门店列表」），重新建上再连回去"""
    def lost(self):
        s = self.shops()
        app = self.go(s)["app"]
        t = self.f.bases[app]["tables"]
        del t["门店"]
        t["日更"]["rows"] = [{"日期": "她填的"}]
        return {**s, "app": app, "tables": [s["tables"][0], {"name": "日更", "fields": [s["tables"][1]["fields"][1]]}]}, t

    def test_relink(self):
        s, t = self.lost()
        fid = next(f["id"] for f in t["日更"]["fields"] if f["name"] == "门店")
        with self.assertRaises(bb.BuildError) as e:
            self.go(s, om="om_2")
        self.assertIn('加 "relink": true', e.exception.extra["conflicts"][0])
        s["tables"][1]["fields"][0]["relink"] = True
        for kw in ({"try_only": True}, {}):
            r = self.go({**s, "sample": {"日更": [{"门店": "PH"}]}}, om="om_2", **kw)
            self.assertEqual(r["problems"], [])
        t = self.f.bases[s["app"]]["tables"]
        f = next(f for f in t["日更"]["fields"] if f["name"] == "门店")
        self.assertEqual((f["id"], f["link_table"], r["added"]["relinked"]), (fid, t["门店"]["id"], ["日更.门店"]))
        self.assertEqual((t["日更"]["rows"], [x["店名"] for x in t["门店"]["rows"]]), ([{"日期": "她填的"}], ["PH", "VN"]))
        self.assertEqual(sum(len(v) for v in self.go(s, om="om_2")["added"].values()), 0)

    def test_live_link_is_never_moved(self):
        s = self.shops()
        app = self.go(s)["app"]
        f = {**s["tables"][1]["fields"][1], "link_table": "总额", "relink": True}
        with self.assertRaises(bb.BuildError) as e:
            self.go({"app": app, "tables": [{"name": "日更", "fields": [f]}]}, om="om_2")
        self.assertIn("连的是别的表", e.exception.extra["conflicts"][0])

    def test_rows_to_dead_link_say_why(self):
        """试建时报 404 page not found，看不出是那张表没了"""
        s, _ = self.lost()
        with self.assertRaisesRegex(bb.BuildError, "连的那张表已经没有了"):
            self.go({"app": s["app"], "tables": [{"name": "日更", "fields": [col("新列")]}], "sample": {"日更": [{"门店": "PH"}]}}, om="om_2", try_only=True)


class LikeView(Case):
    """已有的表照另一份文件里的视图对齐表头"""
    ORDER = ["日期", "门店", "本币", "转化率", "客户数", "视频数", "本币数字", "人民币", "总GMV", "占比"]
    RMB = formula("人民币", "SUM(IF([门店]=\"PH\",[本币数字]*0.1,0))")

    def setUp(self):
        super().setUp()
        ids = lambda fields, k: [{**f, "id": f"fld{k}{i}"} for i, f in enumerate(fields)]
        self.src = self.f.new("参考", {ME: "view", "app": "view"})
        self.f.bases[self.src].update(tables={"日更": {"id": "tblS", "fields": ids([
            col("日期", "datetime"), col("门店", "link", link_table="tblShop"), col("本币"), col("客户数", "number"), col("视频数", "number"), col("本币数字", "formula", expression="VALUE([本币])"),
            formula("人民币", "IF([门店]=\"PH\",[本币数字]*0.1,0)"), col("总GMV", "lookup", **{"from": "tblDay", "select": "fldX"}), formula("占比", "[人民币]/[总GMV]"),
            col("转化率", default_value="0%"), col("没露出来的")], "S"), "rows": [{"本币": "他们的数"}],
            "views": [{"id": "vewS", "name": "PH", "type": "grid", "visible": list(self.ORDER), "group": []}]}})
        self.app = self.f.new("他的表", {ME: "full_access", "app": "full_access"})
        self.f.bases[self.app].update(owner=ME, tables={
            "日更": {"id": "tblA", "rows": [{"本币": "5"}], "fields": ids([col("日期", "datetime"), col("门店", "link", link_table="tblB"), col("本币"), col("文本 4"), col("视频数", "number"),
                                                                       formula("本币数字", "VALUE( [本币] )"), col("转化率", "number")], "A"),
                   "views": [{"id": i, "name": n, "type": k, "visible": None, "group": []} for i, n, k in (("vewA", "表格", "grid"), ("vewB", "PH", "grid"), ("vewC", "他自己排的", "grid"), ("vewD", "看板", "kanban"))]},
            "门店列表": {"id": "tblB", "rows": [{"店名": "PH"}], "fields": ids([col("店名")], "B")},
            "月度": {"id": "tblC", "rows": [], "fields": ids([col("月份"), formula("件数", "[日更].FILTER(CurrentValue.[日期]=[月份]).[视频数].SUM()"),
                                                           {**formula("实际", "[日更].FILTER(CurrentValue.[日期]=[月份]).[无效引用].SUM()"), "style": {"type": "number", "precision": 2}}], "C")}})

    def one(self, fields=None, link=None, views=("PH", "表格"), more=(), **kw):
        return {"app": self.app, "tables": [{"name": "日更", "like_view": link or f"https://x.feishu.cn/base/{self.src}?table=tblS&view=vewS", "views": list(views),
                                             "fields": [self.RMB, col("总GMV", "number")] if fields is None else fields, **kw}, *more]}

    FIX = {"name": "月度", "fields": [{**formula("实际", "[日更].FILTER(CurrentValue.[日期]=[月份]).[人民币].SUM()"), "relink": True}]}

    def table(self, name="日更"):
        return self.f.bases[self.app]["tables"][name]

    def refused(self, s, word, key="conflicts"):
        was = copy.deepcopy(self.f.bases)
        with self.assertRaises(bb.BuildError) as e:
            self.go(s)
        self.assertIn(word, str(e.exception) + "；".join(e.exception.extra.get(key) or []))
        self.assertEqual(self.f.bases, was)

    def test_header_and_order_like_the_page(self):
        src, link = copy.deepcopy(self.f.bases[self.src]), copy.deepcopy(self.table()["fields"][1])
        r = self.go(self.one(more=[self.FIX]))
        self.assertEqual((r["status"], r["problems"]), ("done", []))
        t = self.table()
        seen = {v["name"]: v["visible"] for v in t["views"]}
        self.assertEqual((seen["PH"], seen["表格"], seen["他自己排的"]), (self.ORDER, self.ORDER, None))      # 没点名的视图不动
        f = {x["name"]: x for x in t["fields"]}
        self.assertEqual((f["转化率"]["type"], f["转化率"]["id"], f["客户数"]["type"], f["总GMV"]["type"]), ("text", "fldA6", "number", "number"))
        self.assertEqual((f["门店"], t["rows"]), (link, [{"本币": "5"}]))      # 关联还连着他自己的门店，行没动，也没带他们的数
        self.assertIn("文本 4", f)      # 多出来的只隐藏
        x = next(x for x in self.table("月度")["fields"] if x["name"] == "实际")
        self.assertEqual((x["id"], x["expression"], x["style"]["precision"]), ("fldC2", self.FIX["fields"][0]["expression"], 2))
        self.assertEqual(self.f.bases[self.src], src)
        a = r["aligned"][0]
        self.assertEqual((a["columns"], a["add"], a["retype"], a["hidden"], a["same_name_other_formula"]), (self.ORDER, ["客户数", "人民币", "总GMV", "占比"], ["转化率"], ["文本 4"], []))
        self.assertIn("view=vewB", a["views"]["PH"])
        undo = json.loads(store.db().execute("SELECT result FROM user_writes ORDER BY id DESC LIMIT 1").fetchone()[0])["undo"]
        self.assertEqual({next(iter(u.values())) for u in undo}, {"日更.转化率", "日更.PH", "日更.表格", "月度.实际"})
        self.assertEqual(sum(len(v) for v in self.go(self.one(more=[self.FIX]))["added"].values()), 0)

    def test_dry_run_and_trial_leave_both_alone(self):
        was = copy.deepcopy(self.f.bases)
        a = self.go(self.one(more=[self.FIX]), dry_run=True)
        self.assertEqual((a["align"][0]["retype"], a["add"]["relinked"], a["add"]["ordered"]), (["转化率"], ["月度.实际"], ["日更.PH", "日更.表格"]))
        t = self.go(self.one(more=[self.FIX]), try_only=True)
        self.assertEqual((t["status"], t["problems"], self.f.bases), ("trial", [], was))

    def test_order_only(self):
        """列都齐了只差顺序；再来一次什么都不动"""
        self.go(self.one())
        self.table()["views"][1]["visible"] = list(reversed(self.ORDER))
        r = self.go(self.one(), om="om_2")
        self.assertEqual({k: v for k, v in r["added"].items() if v}, {"ordered": ["日更.PH"]})
        self.refused(self.one(fields=[]), "「总GMV」现在是 number 列，参考是 lookup 列", "problems")

    def test_type_is_not_changed_when_in_use(self):
        self.table()["rows"][0]["转化率"] = 0
        self.refused(self.one(), "「日更.转化率」的类型跟参考不一样，里面已经有数据了")
        self.table()["rows"][0]["转化率"] = None
        self.table("月度")["fields"].append({**formula("均值", "[日更].[转化率].SUM()"), "id": "fldC3"})
        self.refused(self.one(), "月度.均值在用它")
        self.table("月度")["fields"].pop()
        src = {"type": "field", "table_name": "日更", "series": [{"field_name": "转化率", "rollup": "SUM"}]}
        for cfg in ({k: v for k, v in src.items() if k != "type"}, {"progress": {"type": "value", "current": src, "target": {"type": "custom", "value": 1}}}):
            self.f.bases[self.app]["boards"] = {"盘": {"id": "blk1", "blocks": [{"name": "转化", "block_id": "cht1", "type": "column", "position": {}, "data_config": cfg}]}}
            self.refused(self.one(), "图「转化」在用它")

    def test_other_formula_with_same_name_is_told(self):
        next(f for f in self.table()["fields"] if f["name"] == "本币数字")["expression"] = "VALUE([本币])*2"
        r = self.go(self.one())
        self.assertEqual((r["status"], r["aligned"][0]["same_name_other_formula"]), ("done", ["本币数字"]))

    def test_broken_formula(self):
        """只许换掉断的那一处；没坏的公式不许借 relink 改"""
        self.go(self.one())
        fix = lambda exp, **kw: {"app": self.app, "tables": [{"name": "月度", "fields": [{**formula("实际", exp), **kw}]}]}
        good = self.FIX["fields"][0]["expression"]
        self.refused(fix(good), '加 "relink": true')
        self.refused(fix(good.replace("[月份]", "[件数]"), relink=True), "是别的公式")
        self.refused(fix(good + "*2", relink=True), "是别的公式")
        self.assertEqual(self.go(fix(good, relink=True), om="om_2")["added"]["relinked"], ["月度.实际"])
        self.refused(fix(good.replace("人民币", "视频数"), relink=True), "是别的公式")

    def test_refused(self):
        self.refused(self.one(fields=[self.RMB]), "「总GMV」是 lookup 列", "problems")
        self.refused(self.one(fields=[self.RMB, col("总GMV", "number"), col("没有的")]), "参考视图里没有", "problems")
        self.refused(self.one(views=[]), "现在的表格视图有：表格、PH、他自己排的")
        self.refused(self.one(views=["看板"]), "要在 views 里写明")
        self.refused(self.one(rows=[{}, {"本币": "1"}]), "就不写 rows")
        self.refused(self.one(link="https://x.feishu.cn/wiki/abc?table=tblS&view=vewS"), "知识库")
        self.refused(self.one(link=f"https://x.feishu.cn/base/{self.src}?table=tblS"), "table= 和 view=")
        self.refused({"app": self.app, "tables": [{**self.one()["tables"][0], "name": "新表"}]}, "只对齐已有的表")
        v = self.f.bases[self.src]["tables"]["日更"]["views"][0]
        v["visible"] = ["门店", "日期"]
        self.refused(self.one(fields=[]), "不让主列挪位置", "problems")
        v["visible"] = ["日期", "人民币"]
        self.f.bases[self.src]["tables"]["日更"]["fields"][6]["expression"] = "[没露出来的]*2"
        self.refused(self.one(fields=[]), "没有的「没露出来的」", "problems")
        v["type"] = "kanban"
        self.refused(self.one(), "不是表格视图")

    def test_align_in_spec_is_ignored(self):
        """直接写 align 绕不过上面那些核对"""
        s = {"app": self.app, "tables": [{"name": "日更", "fields": [col("转化率")], "align": {"views": ["PH"], "order": ["日期"]}}]}
        self.refused(s, "这次写的是 text")

    def test_who_may_look(self):
        """参考那份他自己得看得了：协作者里有他，或者用他本人的授权读得到"""
        from odo import userauth, userbitable
        perm = self.f.bases[self.src]["perm"]
        del perm[ME]
        with mock.patch.object(userauth, "valid_token", lambda o: None):
            self.refused(self.one(), "没核实到他看得了参考那份")
        with mock.patch.object(userauth, "valid_token", lambda o: "t"):
            with mock.patch.object(userbitable, "list_fields", mock.Mock(side_effect=FeishuError("x", 91403, "Forbidden"))):
                self.refused(self.one(), "没核实到他看得了参考那份")
            with mock.patch.object(userbitable, "list_fields", lambda *a: [{"field_name": "日期"}]):
                self.assertEqual(self.go(self.one(), dry_run=True)["status"], "dry_run")
        perm[ME] = "view"
        self.f.bases[self.src]["advanced"] = True
        self.refused(self.one(), "参考那份开了高级权限")

    def test_view_not_set_is_reported(self):
        real = self.f.view

        def drop(t, method, vid, part, body):
            return real(t, "GET" if vid == "vewB" else method, vid, part, body)
        with mock.patch.object(self.f, "view", drop):
            r = self.go(self.one())
        self.assertEqual((r["status"], r["problems"]), ("failed", ["「日更.PH」的列序没排对"]))


class Trial(Case):
    def test_trial_uses_copy_and_deletes_it(self):
        app = self.theirs()
        before = copy.deepcopy(self.f.bases)
        r = self.go(spec(app=app), try_only=True)
        self.assertEqual((r["status"], r["problems"]), ("trial", []))
        self.assertEqual(r["charts"][1]["points"], [{"领用月份": None, "型号": "BX-1024", "件数": 2}])   # 只有 sample，没有他填的那行
        self.assertEqual(self.f.bases, before)

    def test_trial_reports_measure_without_any_number(self):
        self.assertEqual(self.go(try_only=True)["empty"], ["图「每月领用」的「实际」一个数都没有"])   # 假飞书不算公式

    def test_trial_new_then_real(self):
        self.assertEqual(self.go(try_only=True)["status"], "trial")
        self.assertEqual(self.f.bases, {})
        self.assertEqual(self.go()["status"], "done")

    def test_trial_deletes_even_when_it_breaks(self):
        self.f.fail[("建仪表盘", 1)] = FeishuError("建仪表盘", 1, "x")
        with self.assertRaises(FeishuError):
            self.go(try_only=True)
        self.assertEqual(self.f.bases, {})

    def test_leftover_is_reported(self):
        self.f.fail[("删掉试建的那份", 1)] = FeishuError("删", 403, "x")
        self.assertIn("没删掉", self.go(try_only=True)["note"])


class Check(Case):
    def bad(self, s):
        with self.assertRaises(bb.BuildError) as e:
            self.go(s)
        self.assertEqual(self.f.bases, {})
        return "；".join(e.exception.extra.get("problems") or [str(e.exception)])

    def test_problems(self):
        def with_block(**kw):
            s = spec()
            s["dashboards"][0]["blocks"][0].update(kw)
            return s

        def cfg(**kw):
            s = spec()
            s["dashboards"][0]["blocks"][0]["data_config"].update(kw)
            return s
        s = spec()
        s["tables"][0]["fields"][2]["expression"] = "[没这列]+1"
        for sp, word in ((s, "没这列"), (with_block(type="heatmap"), "不认识"), (with_block(position=[6, 0, 8, 3]), "12 格"),
                         (cfg(table_name="没有"), "来源表"), (cfg(count_all=True), "只能写一个"), (cfg(series=[{"field_name": "目标件数", "rollup": "sum"}]), "rollup"),
                         (cfg(group_by=[{"field_name": "没有列"}]), "没有列"), (cfg(group_by=[{"field_name": "月份"}] * 3), "两列"),
                         (spec(sample={"领用": [{"谁": 1}]}), "谁"), (spec(name=""), "name"), ({"name": "x"}, "都是空的"),
                         (spec(app="https://x.feishu.cn/wiki/abc"), "知识库")):
            self.assertIn(word, self.bad(sp))

    def test_table_named_like_a_column_in_formula(self):
        """实测：表和列都叫「门店」，公式里的 [门店] 被当成表，不报错、整列是空的"""
        s = spec()
        s["tables"].append({"name": "目标件数", "fields": [col("x")]})
        self.assertIn("既是表名又是", self.bad(s))

    def test_circular_formula(self):
        s = spec()
        s["tables"][0]["fields"][3]["expression"] = "[差距]+1"
        with self.assertRaisesRegex(bb.BuildError, "绕成圈"):
            self.go(s)

    def test_number_style_hint(self):
        self.f.fail[("加列「目标.实际」", 1)] = FeishuError("x", 800010701, "Number formatting requires a numeric formula result.")
        with self.assertRaisesRegex(bb.BuildError, r"SUM\("):
            self.go(try_only=True)

    def test_text_inside_quotes_is_not_a_column(self):
        self.assertEqual(bb._refs('IF([a]="[b]",1,0)'), {"a"})
        self.assertNotEqual(bb._norm('"a b"'), bb._norm('"ab"'))

    def test_tier(self):
        self.assertEqual(policy.TOOL_TIER["base-build"], "business")


if __name__ == "__main__":
    unittest.main()
