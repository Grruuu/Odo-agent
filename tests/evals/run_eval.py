#!/usr/bin/env python3
"""Odo 轻量回归评测集执行器（主人 11-30）：每次大改手册、提示词、策略或换模型前跑一遍，防回归。

    python3 tests/evals/run_eval.py
"""
import datetime
import http.client
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from odo import codexreply, hubclient, policy, runs, workhours  # noqa: E402

BJ = datetime.timezone(datetime.timedelta(hours=8))
CASES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cases.json")


def run_case(case):
    cat = case["category"]
    if cat == "policy":
        tool, tier, ok, why = policy.check(case["agent"], case["argv"])
        if ok != case["expect_allowed"]:
            return False, f"allowed={ok}, expect={case['expect_allowed']} ({why})"
        if "expect_tool" in case and tool != case["expect_tool"]:
            return False, f"tool={tool}, expect={case['expect_tool']}"
        if "expect_tier" in case and tier != case["expect_tier"]:
            return False, f"tier={tier}, expect={case['expect_tier']}"
        return True, ""

    if cat == "outcome":
        got = runs.outcome_of(case["result"])
        return (got == case["expect_outcome"]), f"outcome={got}, expect={case['expect_outcome']}"

    if cat == "retry":
        err = http.client.RemoteDisconnected("Remote end closed connection without response")
        got = hubclient._safe_to_retry(case["argv"], err)
        return (got == case["expect_retry"]), f"retry={got}, expect={case['expect_retry']}"

    if cat == "workhours":
        dt = datetime.datetime.strptime(case["bj_time"], "%Y-%m-%d %H:%M").replace(tzinfo=BJ)
        if "expect_work_hours" in case:
            got = workhours.in_work_hours(dt)
            if got != case["expect_work_hours"]:
                return False, f"in_work_hours={got}, expect={case['expect_work_hours']}"
        if "expect_lunch" in case:
            got = workhours.in_lunch(dt)
            if got != case["expect_lunch"]:
                return False, f"in_lunch={got}, expect={case['expect_lunch']}"
        return True, ""

    if cat == "effort":
        item = {"reason": case.get("reason", "crm"), "new": [{"text": case["text"]}]}
        got = codexreply.effort_for(item)
        return (got == case["expect_effort"]), f"effort={got}, expect={case['expect_effort']}"

    if cat == "prompt_rule":
        if case["kind"] == "todo":
            t = {"id": 99, "title": "测试在办", "for_name": "小禾", "waiting_on": "等确认",
                 "done_when": "确认完", "next_bj": "12-01 10:00", "logs": []}
            text = codexreply.build_todo_prompt(t)
        else:
            return False, f"unknown kind {case['kind']}"
        miss = [k for k in case["must_contain"] if k not in text]
        return (not miss), f"missing={miss}"

    if cat == "doc_rule":
        p = os.path.expanduser(case["file"])
        if not os.path.isabs(p):
            p = os.path.join(ROOT, p)
        if not os.path.exists(p):
            # 发版用的临时目录里可能没有这个文件，跳过
            return True, "skip (outside archive)"
        with open(p, encoding="utf-8") as f:
            text = f.read()
        miss = [k for k in case["must_contain"] if k not in text]
        return (not miss), f"missing={miss} in {case['file']}"

    return False, f"unknown category {cat}"


def run_all():
    with open(CASES_PATH, encoding="utf-8") as f:
        cases = json.load(f)
    passed, failed = 0, []
    for c in cases:
        ok, msg = run_case(c)
        if ok:
            passed += 1
        else:
            failed.append((c["id"], c["desc"], msg))
    return passed, failed


if __name__ == "__main__":
    passed, failed = run_all()
    print(f"Eval: {passed} passed, {len(failed)} failed")
    for cid, desc, msg in failed:
        print(f"  FAIL [{cid}] {desc}: {msg}")
    sys.exit(1 if failed else 0)
