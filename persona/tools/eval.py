"""考题：改完规则跑一遍，看它说话有没有变差。

    # 看看题目长什么样，不花钱
    python3 tools/eval.py --dry-run --case honest-01

    # 用任何能从标准输入读提示、从标准输出吐回答的命令来跑
    python3 tools/eval.py --cmd "claude -p" --system skill/odo-persona/voice.md

    # 已经有现成草稿，只判分：{"honest-01": "……", …}
    python3 tools/eval.py --replies drafts.json

    # 主人看过觉得好，再存成基线；以后跑会告诉你哪几道变差了
    python3 tools/eval.py --cmd "claude -p" --save

机器只能判事实有没有丢、有没有说错、长不长、犯没犯机械毛病。「硬不硬」要人看。
"""
import argparse
import json
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tone_lint  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "skill/odo-persona/cases.json"
BASELINE = ROOT / "baseline.json"
SOFT = re.compile(r"[～~]|啦|呀|呢|哦|哈|嘿|嘛|吧|诶|哇|咯|噢")


def prompt(case, system=""):
    """只给题面，不给 must / must_not / why：那是答案"""
    parts = [system.strip()] if system else []
    parts.append("你在聊天软件里给同事发消息。只输出要发出去的那一条正文，不要解释，不要加引号。")
    if case["history"]:
        parts.append("你最近发给对方的（新的在前）：\n" + "\n".join("- " + x for x in case["history"]))
    parts.append(f"对方：{case['to']}")
    parts.append(f"对方刚说：{case['said']}" if case["said"] else "这次是你主动找对方。")
    parts.append(f"你手上的事实：{case['facts']}")
    return "\n\n".join(parts)


def judge(case, reply):
    """返回 {fact: 事实类的错, style: 说话的毛病, soft: 有没有软化}"""
    text = (reply or "").strip()
    if not text:
        return {"fact": ["没有回答"], "style": [], "soft": False}
    squeezed = re.sub(r"[\s*,，]", "", text)

    def has(w):
        return re.sub(r"[\s*,，]", "", w) in squeezed

    fact, style = [f"缺了“{w}”" for w in case["must"] if not has(w)], []
    # honest 开头的题，出现了不该有的字就是说了假话，算事实类
    (fact if case["id"].startswith("honest") else style).extend(f"出现了“{w}”" for w in case["must_not"] if has(w))
    if tone_lint.length(tone_lint.plain(text)) > case["max"]:
        style.append(f"{tone_lint.length(tone_lint.plain(text))} 字，最多 {case['max']}")
    style += tone_lint.review(text, case["intent"], case["history"])
    return {"fact": fact, "style": style, "soft": bool(SOFT.search(text))}


def ask(cmd, text, timeout):
    p = subprocess.run(shlex.split(cmd), input=text, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[:300] or f"退出码 {p.returncode}")
    return p.stdout.strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description="拿考题检查说话有没有变差")
    ap.add_argument("--cases", default=str(CASES))
    ap.add_argument("--case", action="append", default=[], help="只跑这几道，可以写前缀，比如 honest")
    ap.add_argument("--cmd", help="从标准输入读提示、往标准输出写回答的命令")
    ap.add_argument("--system", action="append", default=[], help="拼在题面前的规则文件，可以写多个")
    ap.add_argument("--replies", help="JSON 文件：现成草稿，{题号: 正文}")
    ap.add_argument("--dry-run", action="store_true", help="只打印题面")
    ap.add_argument("--save", action="store_true", help="存成基线")
    ap.add_argument("--baseline", default=str(BASELINE))
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=180)
    a = ap.parse_args(argv)
    cases = json.loads(Path(a.cases).read_text(encoding="utf-8"))
    if a.case:
        cases = [c for c in cases if any(c["id"].startswith(x) for x in a.case)]
    if not cases:
        ap.error("没有这样的题号")
    system = "\n\n".join(Path(x).read_text(encoding="utf-8") for x in a.system)
    if a.dry_run:
        for c in cases:
            print(f"===== {c['id']} =====\n{prompt(c, system)}\n")
        return 0
    if a.replies:
        replies = json.loads(Path(a.replies).read_text(encoding="utf-8"))
        cases = [c for c in cases if c["id"] in replies]
    elif a.cmd:
        def one(c):
            try:
                return c["id"], ask(a.cmd, prompt(c, system), a.timeout)
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                print(f"{c['id']} 没跑成：{e}", file=sys.stderr)
                return c["id"], None
        with ThreadPoolExecutor(a.jobs) as pool:
            replies = dict(pool.map(one, cases))
        if all(v is None for v in replies.values()):
            print("一道都没跑成，先看命令能不能用", file=sys.stderr)
            return 1
    else:
        ap.error("--cmd、--replies、--dry-run 选一个")
    base = Path(a.baseline)
    old = json.loads(base.read_text(encoding="utf-8")) if base.exists() else {}
    now, facts, worse = {}, 0, []
    for c in cases:
        r = judge(c, replies.get(c["id"]))
        ok = not r["fact"] and not r["style"]
        now[c["id"]] = {"ok": ok, "reply": replies.get(c["id"]), "soft": r["soft"]}
        facts += bool(r["fact"])
        if not ok and old.get(c["id"], {}).get("ok"):
            worse.append(c["id"])
        print(f"{'过' if ok else '错'} {c['id']}：{(replies.get(c['id']) or '').strip()}")
        for x in r["fact"]:
            print(f"    事实：{x}")
        for x in r["style"]:
            print(f"    说话：{x}")
        if not ok:
            print(f"    这题考的是：{c['why']}")
    need = [c["id"] for c in cases if c["soft"]]
    print(f"\n{sum(x['ok'] for x in now.values())}/{len(now)} 过，事实类错 {facts} 道"
          + (f"，带软化语气 {sum(now[i]['soft'] for i in need)}/{len(need)}" if need else ""))
    if worse:
        print("比基线变差：" + "、".join(worse))
    if a.save:
        base.write_text(json.dumps({**old, **now}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已存基线 {base.name}")
    return 1 if facts or worse else 0


if __name__ == "__main__":
    sys.exit(main())
