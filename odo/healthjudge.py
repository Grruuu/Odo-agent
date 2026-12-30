"""智力灯的判定：拿近几次考试合并成一个窗口，跟固定基线比（主人 12-01）。

两条腿，缺一不可：
- 正确率：抓换成弱模型（题目不许写过程，弱模型大面积答错）。
- 思考量：抓降档位、思考被截断。同难度的题，astra low / medium 照样能答对，但思考 token 明显变少；
  换成小模型则明显变多。逐题取 ln(思考 / 这类题的基线中位数)，看窗口的平均倍数。
单次考试不下结论：窗口不足 MIN_ITEMS 道就是「数据不足」，不给绿灯。
"""
import json
import math
import os
import statistics

BASELINE_FILE = os.path.join(os.path.dirname(__file__), "healthbaseline.json")
WINDOW = 15
MIN_ITEMS = 10
WINDOW_SECS = 4 * 86400  # 够跨一个周末
# 思考量倍数门槛，按校准数据定（见 docs/codex-health.md）
RATIO_WARN, RATIO_BAD = 0.85, 0.75
RATIO_HIGH_WARN, RATIO_HIGH_BAD = 1.3, 1.6
P_WARN, P_BAD = 0.02, 0.002


def load_baseline(model, effort="high", path=None):
    try:
        with open(path or BASELINE_FILE, encoding="utf-8") as f:
            return json.load(f).get(f"{model}/{effort}")
    except (OSError, ValueError):
        return None


def build_baseline(items):
    """items: [{family, n, ok, reasoning}] → {"items": N, "pass_rate": p, "families": {名字: {n, median, count}}}"""
    good = [i for i in items if i.get("ok") is not None and i.get("reasoning")]
    fam = {}
    for i in good:
        fam.setdefault((i["family"], i["n"]), []).append(i)
    return {
        "items": len(good),
        "pass_rate": round((sum(1 for i in good if i["ok"]) + 1) / (len(good) + 2), 4),  # 拉普拉斯平滑，不会是 100%
        "families": {f: {"n": n, "median": statistics.median(x["reasoning"] for x in v), "count": len(v)}
                     for (f, n), v in fam.items()},
    }


def binom_low(k, n, p):
    """P(答对 <= k)"""
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k + 1))


def judge(items, baseline):
    """items 从新到旧；只看最近 WINDOW 道有效题（报错的不算答错，归连通灯）。"""
    if not baseline:
        return {"status": "none", "text": "这个模型还没有基线", "n": 0}
    fams = baseline["families"]
    use = [i for i in items if i.get("ok") is not None and i["family"] in fams and fams[i["family"]]["n"] == i["n"]][:WINDOW]
    n = len(use)
    if n < MIN_ITEMS:
        return {"status": "none", "text": f"数据不足（{n}/{MIN_ITEMS} 题）", "n": n}
    k = sum(1 for i in use if i["ok"])
    p = binom_low(k, n, baseline["pass_rate"])
    # 思考为 0 按 1 算：完全不思考本身就是强信号，不能丢掉
    ratio = math.exp(statistics.fmean(math.log(max(1, i.get("reasoning") or 0) / fams[i["family"]]["median"]) for i in use))
    status, why = "ok", []
    if p < P_WARN:
        status = "bad" if p < P_BAD else "warn"
        why.append("正确率低于基线")
    if ratio < RATIO_WARN or ratio > RATIO_HIGH_WARN:
        if ratio < RATIO_BAD or ratio > RATIO_HIGH_BAD:
            status = "bad"
        elif status == "ok":
            status = "warn"
        why.append("思考量偏少，疑似降档或截断" if ratio < 1 else "思考量偏多，疑似换成别的模型")
    text = f"答对 {k}/{n} · 思考量为基线的 {round(ratio * 100)}%" + ("（" + "；".join(why) + "）" if why else "")
    return {"status": status, "text": text, "n": n, "correct": k, "p": round(p, 5), "ratio": round(ratio, 3), "why": why}
