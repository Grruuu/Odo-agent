"""codexhealth.py：本机 Codex 智力 / 降智监控与被动遥测（主人 11-30）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import datetime
import json
import os
import random
import sqlite3
import tempfile
import unittest
from unittest import mock

from odo import codexhealth as ch, healthbank, healthjudge as hj, hubclient, policy, runs, store  # noqa: E402


BASE = {"items": 60, "pass_rate": 0.97, "families": {f: {"n": n, "median": 800, "count": 12} for f, n in ch.EXAM}}


def _items(count, ok=True, reasoning=800):
    return [{"family": ch.EXAM[i % 5][0], "n": ch.EXAM[i % 5][1], "ok": ok, "reasoning": reasoning} for i in range(count)]


def _rec(conn="ok", route="ok", exam=(), **kw):
    return dict({"model": "gpt-6.2-astra", "detail": {"v": ch.VERSION, "exam": list(exam), "lights": {
        "conn": {"status": conn, "text": "c"}, "route": {"status": route, "text": "r"}}}}, **kw)


class BankTest(unittest.TestCase):
    def test_same_seed_same_question(self):
        for f, n in ch.EXAM:
            a, b, c = (healthbank.make(f, n, random.Random(s)) for s in (1, 1, 2))
            self.assertEqual(a, b)
            self.assertNotEqual(a["prompt"], c["prompt"])
            self.assertIn("Do not show any work", a["prompt"])

    def test_knapsack_matches_brute_force(self):
        import itertools
        import re
        for seed in range(5):
            q = healthbank.make("约束组合", 9, random.Random(seed))
            it = [tuple(map(int, m)) for m in re.findall(r"weight (\d+), value (\d+)", q["prompt"])]
            cap = int(re.search(r"at most (\d+)", q["prompt"]).group(1))
            bad = [tuple(int(x) - 1 for x in m) for m in re.findall(r"\((\d+),(\d+)\)", q["prompt"])]
            best = max(sum(it[i][1] for i in c) for r in range(10) for c in itertools.combinations(range(9), r)
                       if sum(it[i][0] for i in c) <= cap and not any(x in c and y in c for x, y in bad))
            self.assertEqual(q["expected"], best)

    def test_grade(self):
        self.assertTrue(healthbank.grade("FINAL: 1,234", 1234))
        self.assertTrue(healthbank.grade("FINAL：-7", -7))
        self.assertFalse(healthbank.grade("1234", 1234))
        self.assertFalse(healthbank.grade("", 0))
        self.assertFalse(healthbank.grade("FINAL: ,", 0))


class JudgeTest(unittest.TestCase):
    def test_too_few_is_not_green(self):
        self.assertEqual(hj.judge(_items(9), BASE)["status"], "none")
        self.assertEqual(hj.judge(_items(15), None)["status"], "none")

    def test_errors_do_not_count_as_wrong(self):
        its = _items(15) + [{"family": ch.EXAM[0][0], "n": ch.EXAM[0][1], "ok": None, "error": "429"}] * 30
        r = hj.judge(its, BASE)
        self.assertEqual((r["status"], r["correct"], r["n"]), ("ok", 15, 15))

    def test_weak_model_and_low_effort_and_truncation(self):
        self.assertEqual(hj.judge(_items(15, ok=False), BASE)["status"], "bad")
        self.assertEqual(hj.judge(_items(15, reasoning=500), BASE)["status"], "bad")  # 全对但思考变少
        self.assertEqual(hj.judge(_items(15, reasoning=0), BASE)["status"], "bad")
        self.assertEqual(hj.judge(_items(15, reasoning=2000), BASE)["status"], "bad")
        self.assertEqual(hj.judge(_items(15, reasoning=640), BASE)["status"], "warn")
        self.assertEqual(hj.judge(_items(15, reasoning=780), BASE)["status"], "ok")

    def test_one_wrong_is_not_alarm(self):
        self.assertEqual(hj.judge(_items(1, ok=False) + _items(14), BASE)["status"], "ok")

    def test_changed_difficulty_is_ignored(self):
        its = [dict(i, n=i["n"] + 1) for i in _items(15)]
        self.assertEqual(hj.judge(its, BASE)["n"], 0)

    def test_shipped_baseline_covers_exam(self):
        b = hj.load_baseline("gpt-6.2-astra", ch.EXAM_EFFORT)
        self.assertEqual({f: v["n"] for f, v in b["families"].items()}, dict(ch.EXAM))


class LightsTest(unittest.TestCase):
    OK = {"ok": True, "ttft_ms": 900, "stream_buffered": False}

    def test_conn(self):
        self.assertEqual(ch.conn_light(self.OK, _items(5))["status"], "ok")
        self.assertEqual(ch.conn_light({"ok": False, "error": "HTTP 429"}, [])["status"], "bad")
        self.assertEqual(ch.conn_light(dict(self.OK, stream_buffered=True), [])["status"], "warn")
        err = [{"ok": None, "error": "timeout"}]
        self.assertEqual(ch.conn_light(self.OK, _items(4) + err)["status"], "warn")
        self.assertEqual(ch.conn_light(self.OK, _items(2) + err * 3)["status"], "bad")
        # 吐字速度与近期 429 占比纳入连通灯
        px_ok = {"med_tps": 55.5, "tps_samples": 20, "recent_med_tps": 56.0, "recent_tps_samples": 15,
                 "recent_hours": 4, "recent_requests": 100, "recent_limited": 1, "recent_limited_pct": 1.0}
        ok_res = ch.conn_light(self.OK, _items(5), px_ok)
        self.assertEqual(ok_res["status"], "ok")
        self.assertIn("56.0 tok/s", ok_res["text"])
        self.assertEqual(ch.conn_light(self.OK, _items(5), dict(px_ok, recent_med_tps=25.0))["status"], "warn")
        self.assertEqual(ch.conn_light(self.OK, _items(5), dict(px_ok, recent_med_tps=15.0))["status"], "bad")
        lim_res = ch.conn_light(self.OK, _items(5), dict(px_ok, recent_limited=20, recent_limited_pct=20.0))
        self.assertEqual(lim_res["status"], "warn")
        self.assertIn("限流 20/100", lim_res["text"])
        self.assertEqual(ch.EXAM_WORKERS, 2)

    def test_route(self):
        px = {"hours": 24, "requests": 10, "matched": 10, "unknown": 0, "swapped": {}}
        self.assertEqual(ch.route_light("m", {"m"}, px)["status"], "ok")
        self.assertEqual(ch.route_light("m", {"m", "x"}, px)["status"], "bad")
        self.assertEqual(ch.route_light("m", {"m"}, dict(px, swapped={"x": 1}))["status"], "warn")
        self.assertEqual(ch.route_light("m", {"m"}, dict(px, swapped={"x": 3}))["status"], "bad")
        self.assertEqual(ch.route_light("m", {None}, None)["status"], "none")

    def test_proxy_stats(self):
        now = 1_800_000_000
        def row(served="m", st=200, rt=None, req="m", ago=60, out_tok=None, gen_ms=None):
            d = {"timestamp": (now - ago) * 1000, "requestedModel": req, "servedModel": served, "status": st}
            u = {}
            if rt:
                u["reasoningOutputTokens"] = rt
            if out_tok is not None:
                u["outputTokens"] = out_tok
            if u:
                d["usage"] = u
            if gen_ms is not None:
                d["genStartMs"] = 1000
                d["lastOutputMs"] = 1000 + gen_ms
            return json.dumps(d)
        p = os.path.join(tempfile.mkdtemp(), "u.jsonl")
        with open(p, "w") as f:
            f.write("\n".join([row(rt=516, out_tok=100, gen_ms=2000)] * 6 + [row(rt=510, out_tok=120, gen_ms=2000), row(served="x"), row(served=None), row(served=None, st=429), row(st=502),
                                                  row(req="other"), row(ago=90000), "{坏行", "[]"]))
        r = ch.proxy_stats("m", path=p, now=now)
        self.assertEqual((r["requests"], r["matched"], r["swapped"], r["unknown"], r["limited"]), (11, 7, {"x": 1}, 1, 1))
        self.assertEqual((r["cutoff"], r["neighbors"], r["cutoff_spike"]), (6, 1, True))
        self.assertEqual((r["med_tps"], r["tps_samples"], r["recent_limited"], r["recent_limited_pct"]), (50.0, 7, 1, 9.1))
        self.assertIsNone(ch.proxy_stats("m", path=p + ".no"))

    def test_run_exam_error_is_none(self):
        with mock.patch.object(ch, "_call_responses", return_value={"ok": False, "error": "HTTP 429", "total_ms": 3}):
            self.assertEqual([i["ok"] for i in ch.run_exam("u", "", "", "m")], [None] * 5)
        half = {"ok": True, "completed": False, "text": "", "reasoning_tokens": 0, "served_model": "m", "total_ms": 3}
        with mock.patch.object(ch, "_call_responses", return_value=half):
            self.assertEqual([i["ok"] for i in ch.run_exam("u", "", "", "m")], [None] * 5)


class StorageAlertAndReqTest(unittest.TestCase):
    def setUp(self):
        ch.db().execute("DELETE FROM codex_health")
        ch.db().execute("DELETE FROM codex_quota_log")
        store.set_meta(ch.REQ_KEY, None)
        store.set_meta(ch.QUOTA_REQ_KEY, None)
        store.set_meta(ch.LIVE_KEY, None)
        store.set_meta(ch.ALERT_KEY, None)
        store.set_meta("codex_heartbeat", {"at": 1000})
        ch._live_dirty = False
        ch._last_live_push = 0.0
        ch._last_live_sig = None
        for p in (mock.patch.object(ch, "_on_mac", return_value=False), mock.patch.object(hj, "load_baseline", return_value=BASE)):
            p.start()
            self.addCleanup(p.stop)

    def test_request_take_finish(self):
        r = ch.request(mode="deep", now=1010)
        self.assertEqual((r["status"], r["mode"]), ("waiting", "deep"))
        self.assertEqual(ch.request(mode="light", now=1012)["id"], r["id"])
        t = ch.take(now=1020)
        self.assertEqual((t["id"], t["status"]), (r["id"], "running"))
        self.assertIsNone(ch.take(now=1021))
        f = ch.finish(r["id"], True, "正常", record_id=9, now=1040)
        self.assertEqual((f["status"], f["record_id"]), ("done", 9))

    def test_mind_pools_history_of_same_model(self):
        mind = lambda r: r["detail"]["lights"]["mind"]
        self.assertEqual(mind(ch.save(_rec(exam=_items(5))))["status"], "none")
        ch.save(_rec(exam=_items(5), model="别的模型"))
        r = ch.save(_rec(exam=_items(5)))
        self.assertEqual((mind(r)["n"], r["status"]), (10, "ok"))

    def test_old_records_hidden(self):
        ch.save({"model": "gpt-6.2-astra", "status": "ok", "score": 100, "summary": "正常 100 分"})
        self.assertEqual(ch.listing(), [])
        self.assertEqual(ch.dashboard()["overall"], "none")

    def test_lights_alert_separately(self):
        ch.save(_rec(conn="bad", exam=_items(10)))
        self.assertFalse(ch.alert_check()["notify"])
        r = _rec(conn="bad")
        r["detail"]["fallbacks"] = [{"model": "gpt-6.2-sol", "ok": True}]
        ch.save(r)
        al = ch.alert_check()
        self.assertTrue(al["notify"])
        self.assertIn("连通", al["text"])
        self.assertIn("gpt-6.2-sol", al["text"])
        self.assertNotIn("智力", al["text"])
        self.assertFalse(ch.alert_check()["notify"])
        ch.save(_rec())
        al = ch.alert_check()
        self.assertEqual(al["kind"], "recovered")
        self.assertIn("连通", al["text"])

    def test_auto_slot_not_retried_on_error(self):
        st = {}
        odo = mock.Mock(return_value=mock.Mock(returncode=0, stdout="null"))
        with mock.patch.object(ch, "due_slot", side_effect=lambda last: None if last == "S" else "S"), \
                mock.patch.object(ch, "run_local", side_effect=RuntimeError("x")) as run:
            for _ in range(3):
                ch.poll_and_run(odo, lambda m: None, None, lambda: st, st.update)
        self.assertEqual(run.call_count, 1)


    def test_live_quota_save_dedup_and_dashboard(self):
        now = int(datetime.datetime(2026, 12, 4, 15, 30, tzinfo=ch._BJ).timestamp())
        reset = now + 6 * 86400
        # 凌晨起点 25%，下午涨到 36%，微变动 36.2% 不重复记点，旧 rollout 不覆盖刚探测的值
        ch.save_live({"quota_used_pct": 25.0, "quota_reset_at": reset, "observed_at": now - 10 * 3600, "source": "rollout:odo"}, now=now - 10 * 3600)
        ch.save_live({"quota_used_pct": 36.0, "quota_reset_at": reset, "secondary_used_pct": 22.0, "secondary_window_mins": 300,
                      "observed_at": now, "source": "probe", "model": "gpt-6.2-astra", "served_model": "gpt-6.2-astra"}, now=now)
        ch.save_live({"quota_used_pct": 36.2, "quota_reset_at": reset + 2, "observed_at": now + 60, "source": "rollout:odo"}, now=now + 60)
        # 较旧时间戳的 rollout 不得覆盖更新的 probe（即使 reset_at 有 ±2 秒漂移也属同一周期）
        ch.save_live({"quota_used_pct": 30.0, "quota_reset_at": reset + 3, "observed_at": now - 300, "source": "rollout:user"}, now=now + 90)
        pts = ch.quota_history(days=7, now=now + 120)
        self.assertEqual(len(pts), 2)
        self.assertEqual([p["pct"] for p in pts], [25.0, 36.0])
        live = ch._live_view(None, pts, now=now + 120)
        self.assertEqual(live["quota_used_pct"], 36.2)
        self.assertEqual(live["secondary_used_pct"], 22.0)
        self.assertEqual(live["today_delta_pct"], 11.2)
        self.assertGreater(live["cycle_elapsed_pct"], 0)
        self.assertLess(live["cycle_elapsed_pct"], 30)

    def test_quota_request_take_finish_and_poll(self):
        q = ch.request_quota(now=1010)
        self.assertEqual(q["status"], "waiting")
        self.assertEqual(ch.request_quota(now=1012)["id"], q["id"])
        t = ch.take_quota(now=1015)
        self.assertEqual((t["id"], t["status"]), (q["id"], "running"))
        self.assertIsNone(ch.take_quota(now=1016))
        f = ch.finish_quota(q["id"], True, "实时额度已更新：37%", now=1020)
        self.assertEqual(f["status"], "done")

        # poll_and_run 优先接 quota-take，不触发 run_local 考题
        calls = []
        def fake_odo(*argv, **kw):
            calls.append(argv)
            if argv[:2] == ("codex-health", "quota-take"):
                return mock.Mock(returncode=0, stdout=json.dumps({"id": "q1", "model": "gpt-6.2-astra"}))
            return mock.Mock(returncode=0, stdout="{}")
        with mock.patch.object(ch, "probe_quota_local", return_value={"quota_used_pct": 37.0, "source": "probe"}) as probe, \
                mock.patch.object(ch, "run_local") as exam_run:
            ran = ch.poll_and_run(fake_odo, lambda m: None, None, lambda: {}, lambda s: None)
        self.assertTrue(ran)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(exam_run.call_count, 0)
        self.assertTrue(any(c[:2] == ("codex-health", "live-push") for c in calls))
        self.assertTrue(any(c[:3] == ("codex-health", "quota-finish", "q1") for c in calls))


class ScheduleRolloutAndRoutingTest(unittest.TestCase):
    def test_due_slot_workday_only(self):
        # 2026-11-30 周一 12:05 北京时间
        mon_noon = datetime.datetime(2026, 11, 30, 12, 5, tzinfo=ch._BJ).timestamp()
        self.assertEqual(ch.due_slot(None, now=mon_noon), "2026-11-30 12:00")
        self.assertIsNone(ch.due_slot("2026-11-30 12:00", now=mon_noon))
        # 周日 12:05 不跑
        sun_noon = datetime.datetime(2026, 11, 29, 12, 5, tzinfo=ch._BJ).timestamp()
        self.assertIsNone(ch.due_slot(None, now=sun_noon))

    def test_read_rollout_meta(self):
        d = tempfile.mkdtemp()
        ro = os.path.join(d, "rollout-1.jsonl")
        with open(ro, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.2-astra"}}) + "\n")
            f.write(json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": {"reasoning_output_tokens": 842}},
                    "rate_limits": {"primary": {"used_percent": 11.0, "resets_at": 1800000000}},
                },
            }) + "\n")
        con = sqlite3.connect(os.path.join(d, "state_5.sqlite"))
        con.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        con.execute("INSERT INTO threads VALUES ('th_1', ?)", (ro,))
        con.commit()
        con.close()
        m = ch.read_rollout_meta("th_1", home=d)
        self.assertEqual(m["served_model"], "gpt-6.2-astra")
        self.assertEqual(m["usage_reasoning"], 842)
        self.assertEqual(m["quota_used_pct"], 11.0)

    def test_read_latest_quota_across_homes(self):
        with tempfile.TemporaryDirectory() as h_odo, tempfile.TemporaryDirectory() as h_usr:
            p1 = os.path.join(h_odo, "sessions", "2026", "12", "04", "rollout-1.jsonl")
            p2 = os.path.join(h_usr, "sessions", "2026", "12", "04", "rollout-2.jsonl")
            os.makedirs(os.path.dirname(p1), exist_ok=True)
            os.makedirs(os.path.dirname(p2), exist_ok=True)
            with open(p1, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "timestamp": "2026-12-04T07:00:00Z", "type": "event_msg",
                    "payload": {"type": "token_count", "rate_limits": {"primary": {"used_percent": 34.0, "resets_at": 1800000000, "window_minutes": 10080}}},
                }) + "\n")
            with open(p2, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "timestamp": "2026-12-04T07:30:00Z", "type": "event_msg",
                    "payload": {"type": "token_count", "rate_limits": {
                        "primary": {"used_percent": 36.0, "resets_at": 1800000000, "window_minutes": 10080},
                        "secondary": {"used_percent": 18.0, "resets_at": 1796400000, "window_minutes": 300},
                    }},
                }) + "\n")
            got = ch.read_latest_quota(homes=(("rollout:odo", h_odo), ("rollout:user", h_usr)))
            self.assertEqual(got["quota_used_pct"], 36.0)
            self.assertEqual(got["secondary_used_pct"], 18.0)
            self.assertEqual(got["source"], "rollout:user")

    def test_policy_and_forward_rules(self):
        self.assertEqual(policy.tool_of(["codex-health", "status"]), ("codex-health status", "read"))
        self.assertEqual(policy.tool_of(["codex-health", "history"]), ("codex-health history", "read"))
        self.assertEqual(policy.tool_of(["codex-health", "request"]), ("codex-health request", "write"))
        self.assertEqual(policy.tool_of(["codex-health", "live-push"]), ("codex-health live-push", "write"))
        self.assertEqual(policy.tool_of(["codex-health", "quota-request"]), ("codex-health quota-request", "write"))
        self.assertEqual(policy.tool_of(["codex-health", "pool-alert-check"]), ("codex-health pool-alert-check", "write"))
        with mock.patch.dict(os.environ, {"ODO_HUB_URL": "http://x", "ODO_HUB_TOKEN": "t"}):
            os.environ.pop("ODO_LOCAL", None)
            try:
                self.assertFalse(hubclient.should_forward(["codex-health", "run"]))
                self.assertFalse(hubclient.should_forward(["codex-health", "calibrate"]))
                self.assertFalse(hubclient.should_forward(["codex-health", "live-collect"]))
                self.assertFalse(hubclient.should_forward(["codex-health", "quota-probe"]))
                self.assertTrue(hubclient.should_forward(["codex-health", "status"]))
                self.assertTrue(hubclient.should_forward(["codex-health", "live-push"]))
                self.assertTrue(hubclient.should_forward(["codex-health", "quota-request"]))
                self.assertTrue(hubclient.should_forward(["codex-health", "pool-alert-check"]))
            finally:
                os.environ["ODO_LOCAL"] = "1"


class PoolMonitorAndAlertTest(unittest.TestCase):
    def setUp(self):
        ch.db().execute("DELETE FROM codex_quota_log")
        store.set_meta(ch.LIVE_KEY, None)
        store.set_meta(ch.POOL_ALERT_KEY, None)

    def test_sanitize_proxy_url_strips_credentials(self):
        self.assertEqual(ch._sanitize_proxy_url("http://user:s3cr3t@127.0.0.1:17892/path?x=1"), "127.0.0.1:17892")
        self.assertEqual(ch._sanitize_proxy_url("socks5h://u:p@proxy.local:1080"), "proxy.local:1080")
        self.assertEqual(ch._sanitize_proxy_url("direct"), "direct")
        self.assertEqual(ch._sanitize_proxy_url(""), "")

    def test_collect_pool_local_aggregates_accounts_and_egress(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_p = os.path.join(d, "config.json")
            with open(cfg_p, "w", encoding="utf-8") as f:
                json.dump({
                    "accountPoolStrategy": "fill-first",
                    "autoSwitchThreshold": 90,
                    "codexPreserveSignedInAccount": True,
                    "codexAccounts": [
                        {"id": "acc_2", "alias": "pro2-179", "egress": {"proxy": "http://u:pw@127.0.0.1:17892"}},
                    ],
                }, f)
            plist_p = os.path.join(d, "com.opencodex.proxy.plist")
            import plistlib
            with open(plist_p, "wb") as f:
                plistlib.dump({"EnvironmentVariables": {"HTTP_PROXY": "http://127.0.0.1:7897"}}, f)
            ocx_fake = os.path.join(d, "ocx")
            with open(ocx_fake, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            os.chmod(ocx_fake, 0o755)
            ocx_out = json.dumps({
                "accounts": [
                    {
                        "id": "__main__", "slotKind": "native-main", "label": "pro", "email": "g***i@outlook.com",
                        "plan": "pro", "active": False, "paused": False, "health": "Healthy", "needsReauth": False,
                        "quota": {"weeklyPercent": 98, "weeklyResetAt": 1900000000},
                    },
                    {
                        "id": "acc_2", "slotKind": "pool", "label": "pro2-179", "email": "g***i@163.com",
                        "plan": "pro", "active": True, "paused": False, "health": "Healthy", "needsReauth": False,
                        "quota": {"weeklyPercent": 2, "weeklyResetAt": 1900259200},
                    },
                ],
                "notes": [],
            })
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=ocx_out)) as sp:
                pool = ch.collect_pool_local(refresh=True, ocx_bin=ocx_fake, config_path=cfg_p, plist_path=plist_p)
            self.assertIn("--refresh", sp.call_args[0][0])
            self.assertEqual(pool["total_accounts"], 2)
            self.assertEqual(pool["eligible_accounts"], 2)
            self.assertEqual(pool["pool_used_pct"], 50.0)
            self.assertEqual(pool["pool_remaining_pct"], 50.0)
            self.assertEqual(pool["remaining_units"], 1.0)
            self.assertEqual(pool["active_label"], "pro2-179")
            self.assertEqual(pool["next_reset_at"], 1900000000)
            self.assertEqual(pool["strategy"], "fill-first")
            self.assertEqual(pool["auto_switch_threshold"], 90)
            self.assertTrue(pool["preserve_signed_in"])
            self.assertEqual(pool["accounts"][0]["label"], "main")
            self.assertEqual(pool["accounts"][0]["egress"], "127.0.0.1:7897 (默认)")
            self.assertEqual(pool["accounts"][1]["egress"], "127.0.0.1:17892")

    def test_pool_alert_low_hysteresis_and_unhealthy(self):
        def push_pool(u1, u2, needs_reauth2=False, now_ts=1797600000):
            elig = [u for u, bad in ((u1, False), (u2, needs_reauth2)) if not bad]
            used = round(sum(elig) / len(elig), 1) if elig else None
            rem = round(100.0 - used, 1) if used is not None else None
            units = round(sum((100.0 - u) / 100.0 for u in elig), 2) if elig else None
            ch.save_live({
                "quota_used_pct": used, "quota_reset_at": now_ts + 86400, "observed_at": now_ts, "source": "pool",
                "pool": {
                    "total_accounts": 2, "eligible_accounts": len(elig),
                    "pool_used_pct": used, "pool_remaining_pct": rem, "remaining_units": units,
                    "next_reset_at": now_ts + 86400, "active_label": "pro2-179",
                    "accounts": [
                        {"id": "__main__", "label": "main", "email": "a***@x.com", "egress": "127.0.0.1:7897 (默认)",
                         "paused": False, "needs_reauth": False, "health": "Healthy", "weekly_used_pct": u1, "weekly_reset_at": now_ts + 86400},
                        {"id": "acc_2", "label": "pro2-179", "email": "b***@x.com", "egress": "127.0.0.1:17892",
                         "paused": False, "needs_reauth": needs_reauth2, "health": "Healthy", "weekly_used_pct": u2, "weekly_reset_at": now_ts + 259200},
                    ],
                },
            }, now=now_ts)

        # 剩余 50%：不报警
        push_pool(98, 2, now_ts=1797600000)
        self.assertFalse(ch.pool_alert_check(now=1797600001)["notify"])

        # 剩余 18%（<= 20%）：触发一次低余量预警
        push_pool(98, 66, now_ts=1797601000)
        a1 = ch.pool_alert_check(now=1797601001)
        self.assertTrue(a1["notify"])
        self.assertEqual(a1["kind"], "low")
        self.assertIn("不足 20%", a1["text"])
        self.assertIn("pro2-179", a1["text"])

        # 仍处于低余量（剩余 15%）：不重复刷屏
        push_pool(98, 72, now_ts=1797602000)
        self.assertFalse(ch.pool_alert_check(now=1797602001)["notify"])

        # 回滞区（剩余 26%，低于 35%）：还不报恢复
        push_pool(98, 50, now_ts=1797603000)
        self.assertFalse(ch.pool_alert_check(now=1797603001)["notify"])

        # 主号清零回升到剩余 60%（>= 35%）：发一次恢复通知，再查不重复
        push_pool(0, 80, now_ts=1797604000)
        a2 = ch.pool_alert_check(now=1797604001)
        self.assertTrue(a2["notify"])
        self.assertEqual(a2["kind"], "recovered")
        self.assertFalse(ch.pool_alert_check(now=1797604010)["notify"])

        # 某个号掉登录（needs_reauth=True）：触发异常预警；恢复后再报恢复
        push_pool(10, 20, needs_reauth2=True, now_ts=1797605000)
        a3 = ch.pool_alert_check(now=1797605001)
        self.assertTrue(a3["notify"])
        self.assertEqual(a3["kind"], "unhealthy")
        self.assertIn("需要重新登录", a3["text"])
        self.assertFalse(ch.pool_alert_check(now=1797605010)["notify"])

        push_pool(10, 20, needs_reauth2=False, now_ts=1797606000)
        a4 = ch.pool_alert_check(now=1797606001)
        self.assertTrue(a4["notify"])
        self.assertEqual(a4["kind"], "recovered")

    def test_live_view_enriches_pool_beijing_resets(self):
        ch.save_live({
            "quota_used_pct": 49.5, "quota_reset_at": 1797897627, "observed_at": 1797600000, "source": "pool",
            "pool": {
                "total_accounts": 2, "eligible_accounts": 2, "pool_used_pct": 49.5, "pool_remaining_pct": 50.5,
                "remaining_units": 1.01, "next_reset_at": 1797897627,
                "accounts": [
                    {"id": "__main__", "label": "main", "weekly_used_pct": 98, "weekly_reset_at": 1797897627},
                    {"id": "acc_2", "label": "pro2-179", "weekly_used_pct": 1, "weekly_reset_at": 1798162527},
                ],
            },
        }, now=1797600000)
        live = ch._live_view(None, ch.quota_history(now=1797600010), now=1797600010)
        self.assertEqual(live["pool"]["next_reset_bj"], "12-22 08:00")
        self.assertEqual(live["pool"]["accounts"][0]["weekly_reset_bj"], "12-22 08:00")
        self.assertEqual(live["pool"]["accounts"][1]["weekly_reset_bj"], "12-25 09:35")
        # 每个账号独立记入 codex_quota_log，dashboard 返回分账号曲线且不混入总览曲线
        with mock.patch.object(ch.time, "time", return_value=1797600010):   # 数据写死在 12-18，不固定时间过 7 天就查不到了
            dash = ch.dashboard(days=7)
        self.assertEqual(len(dash["quota_series_by_account"]["__main__"]), 1)
        self.assertEqual(dash["quota_series_by_account"]["__main__"][0]["pct"], 98.0)
        self.assertEqual(len(dash["quota_series_by_account"]["acc_2"]), 1)
        self.assertEqual(dash["quota_series_by_account"]["acc_2"][0]["pct"], 1.0)
        self.assertEqual([p["pct"] for p in dash["quota_series"]], [49.5])

    def test_proxy_stats_splits_by_account(self):
        now = 1_800_000_000
        def row(lbl=None, prov="openai", st=200, out_tok=100, gen_ms=2000, ago=60, served="m"):
            d = {"timestamp": (now - ago) * 1000, "requestedModel": "m", "servedModel": served,
                 "status": st, "provider": prov, "genStartMs": 1000, "lastOutputMs": 1000 + gen_ms,
                 "usage": {"outputTokens": out_tok}}
            if lbl is not None:
                d["accountLogLabel"] = lbl
            return json.dumps(d)

        p = os.path.join(tempfile.mkdtemp(), "u_multi.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join([
                row(None, "openai", st=200, out_tok=100, gen_ms=2000),            # main: 50 tok/s
                row("main", "openai", st=429),                                     # main: 429
                row("pe871cc", "openai-pe871cc", st=200, out_tok=200, gen_ms=2000),  # pro2: 100 tok/s
                row(None, "openai-pe871cc", st=200, out_tok=160, gen_ms=2000),     # pro2 via provider suffix: 80 tok/s
                row("olddead", "openai-olddead", st=200, out_tok=100, gen_ms=2000),  # deleted old account: ignored in by_account
            ]))
        r = ch.proxy_stats("m", path=p, now=now, label_map={"pe871cc": "acc_2"})
        self.assertEqual(r["requests"], 5)
        ba = r["by_account"]
        self.assertEqual(sorted(ba.keys()), ["__main__", "acc_2"])
        self.assertEqual((ba["__main__"]["requests"], ba["__main__"]["limited"], ba["__main__"]["med_tps"]), (2, 1, 50.0))
        self.assertEqual((ba["acc_2"]["requests"], ba["acc_2"]["limited"], ba["acc_2"]["med_tps"]), (2, 0, 90.0))

    def test_mind_window_and_alerts_isolated_per_account(self):
        ch.db().execute("DELETE FROM codex_health")
        store.set_meta(ch.ALERT_KEY, None)
        with mock.patch.object(hj, "load_baseline", return_value=BASE), \
                mock.patch.object(ch, "_on_mac", return_value=False):
            # main 跑满 10 题全部通过 → main 智力绿灯
            ch.save(_rec(exam=_items(5)))
            r_main = ch.save(_rec(exam=_items(5)))
            self.assertEqual((r_main["account_id"], r_main["detail"]["lights"]["mind"]["n"], r_main["detail"]["lights"]["mind"]["status"]),
                             ("__main__", 10, "ok"))

            # pro2 只跑 5 题 → 不混入 main 的 10 题，保持数据不足 (n=5)
            r_p2_1 = _rec(conn="bad", exam=_items(5))
            r_p2_1["detail"]["account"] = {"id": "acc_2", "label": "pro2-179", "egress": "127.0.0.1:17892"}
            s1 = ch.save(r_p2_1)
            self.assertEqual((s1["account_id"], s1["account_label"], s1["detail"]["lights"]["mind"]["n"], s1["detail"]["lights"]["mind"]["status"]),
                             ("acc_2", "pro2-179", 5, "none"))
            # pro2 只红 1 次不报警
            self.assertFalse(ch.alert_check()["notify"])

            # pro2 连续第 2 次连通变红 → 报警并带账号与出口标签，同时智力累计到 10 题判绿
            r_p2_2 = _rec(conn="bad", exam=_items(5))
            r_p2_2["detail"]["account"] = {"id": "acc_2", "label": "pro2-179", "egress": "127.0.0.1:17892"}
            s2 = ch.save(r_p2_2)
            self.assertEqual((s2["detail"]["lights"]["mind"]["n"], s2["detail"]["lights"]["mind"]["status"]), (10, "ok"))
            al = ch.alert_check()
            self.assertTrue(al["notify"])
            self.assertIn("pro2-179", al["text"])
            self.assertIn("127.0.0.1:17892", al["text"])

            # 多号池已保存时，单次 exam 的单号额度头不得覆盖全池聚合额度
            ch.save_live({
                "quota_used_pct": 50.0, "quota_reset_at": 1797897627, "observed_at": 1797600000, "source": "pool",
                "pool": {"total_accounts": 2, "eligible_accounts": 2, "pool_used_pct": 50.0, "pool_remaining_pct": 50.0,
                         "accounts": [{"id": "__main__", "weekly_used_pct": 98}, {"id": "acc_2", "weekly_used_pct": 2}]},
            }, now=1797600000)
            r_exam = _rec(exam=_items(5), quota_used_pct=2.0)
            r_exam["detail"]["account"] = {"id": "acc_2", "label": "pro2-179"}
            ch.save(r_exam)
            self.assertEqual(store.get_meta(ch.LIVE_KEY)["quota_used_pct"], 50.0)


if __name__ == "__main__":
    unittest.main()
