"""智力监控的题库：每道题随机生成、Python 精确求解，只认最后一行 FINAL，不许写过程。

不许写过程是关键：允许写出推导时，弱模型和低档位靠「写在纸上」也能全对，测不出差别
（旧的两道题，弱模型低档位 12/12 全对）。难度系数 n 见各 FAMILIES。
"""
import itertools
import random
import re

ONLY = "Do not show any work. Reply with exactly one line: FINAL: <integer>"


def register_machine(rng, n):
    """n 步带条件分支的寄存器程序（长链状态跟踪）。"""
    r = {k: rng.randint(10, 99) for k in "ABCD"}
    init = dict(r)
    lines = []
    for i in range(1, n + 1):
        x, y, z = rng.sample("ABCD", 3)
        k = rng.randint(2, 9)
        op = rng.randrange(5)
        if op == 0:
            lines.append(f"{i}. {x} = ({x} + {k}*{y}) mod 1009"); r[x] = (r[x] + k * r[y]) % 1009
        elif op == 1:
            lines.append(f"{i}. if {x} > {y}: {z} = ({z} + {x} - {y}) mod 1009, else: swap {x} and {z}")
            if r[x] > r[y]:
                r[z] = (r[z] + r[x] - r[y]) % 1009
            else:
                r[x], r[z] = r[z], r[x]
        elif op == 2:
            lines.append(f"{i}. {x} = ({y}*{z} + {k}) mod 1009"); r[x] = (r[y] * r[z] + k) % 1009
        elif op == 3:
            lines.append(f"{i}. if {x} is even: {y} = ({y} + {x}/2) mod 1009, else: {y} = ({y} + 3*{x} + 1) mod 1009")
            r[y] = (r[y] + (r[x] // 2 if r[x] % 2 == 0 else 3 * r[x] + 1)) % 1009
        else:
            lines.append(f"{i}. rotate values: new {x} = old {y}, new {y} = old {z}, new {z} = old {x}")
            r[x], r[y], r[z] = r[y], r[z], r[x]
    ans = r["A"] + 2 * r["B"] + 3 * r["C"] + 4 * r["D"]
    return (f"Registers start A={init['A']}, B={init['B']}, C={init['C']}, D={init['D']}. Run the steps in order:\n"
            + "\n".join(lines) + "\nCompute A + 2B + 3C + 4D at the end."), ans


def knapsack(rng, n):
    """n 件物品带互斥约束的最优组合（要真搜索）。"""
    it = [(rng.randint(11, 49), rng.randint(20, 99)) for _ in range(n)]
    cap = sum(w for w, _ in it) * 45 // 100
    bad = rng.sample(list(itertools.combinations(range(n), 2)), max(3, n // 2))
    clash = [[a for a, b in bad if b == i] + [b for a, b in bad if a == i] for i in range(n)]

    def dfs(i, w, v, picked):
        if i == n:
            return v
        best = dfs(i + 1, w, v, picked)
        if w + it[i][0] <= cap and not any(j in picked for j in clash[i]):
            best = max(best, dfs(i + 1, w + it[i][0], v + it[i][1], picked | {i}))
        return best

    best = dfs(0, 0, 0, frozenset())
    return (f"Pick a subset of items with total weight at most {cap}, maximizing total value.\n"
            + "\n".join(f"item {i + 1}: weight {w}, value {v}" for i, (w, v) in enumerate(it))
            + "\nThese pairs may not both be picked: " + ", ".join(f"({a + 1},{b + 1})" for a, b in bad)
            + "\nWhat is the maximum total value?"), best


def lcs(rng, n):
    """两个长 n 的 ABCD 串的最长公共子序列长度。"""
    a, b = ("".join(rng.choice("ABCD") for _ in range(n)) for _ in range(2))
    d = [[0] * (n + 1) for _ in range(n + 1)]
    for i in range(n):
        for j in range(n):
            d[i + 1][j + 1] = d[i][j] + 1 if a[i] == b[j] else max(d[i][j + 1], d[i + 1][j])
    return f"What is the length of the longest common subsequence (not necessarily contiguous) of\nX = {a}\nY = {b}", d[n][n]


def grid_paths(rng, n):
    """n×n 带障碍、带禁连续三步同向的路径计数。"""
    while True:
        bl = {(rng.randrange(n), rng.randrange(n)) for _ in range(n)} - {(0, 0), (n - 1, n - 1)}
        memo = {}

        def f(r, c, last, run):
            if r >= n or c >= n or (r, c) in bl:
                return 0
            if (r, c) == (n - 1, n - 1):
                return 1
            k = (r, c, last, run)
            if k not in memo:
                memo[k] = sum(f(r + (m == 0), c + (m == 1), m, run + 1 if m == last else 1)
                              for m in (0, 1) if not (m == last and run == 2))
            return memo[k]
        ans = f(0, 0, -1, 0)
        if ans > 3:
            break
    return (f"On a {n}x{n} grid (rows and columns numbered 1..{n}), move from (1,1) to ({n},{n}) using only Down (row+1) or Right (col+1). "
            f"Blocked cells (row,col): {', '.join(f'({r + 1},{c + 1})' for r, c in sorted(bl))}. "
            f"You may not make three consecutive moves in the same direction. How many valid paths are there?"), ans


def shipments(rng, n):
    """n 行发货流水：后面的更正行覆盖前面的，再按多条规则汇总（长上下文 + 规则冲突，贴近 Odo 的活）。"""
    stat = ["pending", "shipped", "delivered", "cancelled"]
    reg = ["US", "JP", "DE", "BR"]
    rows, cur = [], {}
    ids = [f"S{rng.randint(100, 999)}-{i}" for i in range(n * 2 // 3)]
    for i in range(n):
        new = i < len(ids)
        k = ids[i] if new else rng.choice(ids)
        rec = {"reg": rng.choice(reg), "st": rng.choice(stat), "qty": rng.randint(1, 30), "fee": rng.randint(5, 80)} if new else dict(cur[k])
        if new:
            rows.append((k, f"{k} new region={rec['reg']} status={rec['st']} qty={rec['qty']} fee={rec['fee']}"))
        else:
            fld = rng.choice(["reg", "st", "qty", "fee"])
            rec[fld] = {"reg": rng.choice(reg), "st": rng.choice(stat), "qty": rng.randint(1, 30), "fee": rng.randint(5, 80)}[fld]
            name = {"reg": "region", "st": "status"}.get(fld, fld)
            rows.append((k, f"{k} fix {name}={rec[fld]}"))
        cur[k] = rec
    tot = 0
    for r in cur.values():
        if r["st"] == "cancelled":
            continue
        fee = r["fee"]
        if r["reg"] == "JP" and r["qty"] > 15:
            fee = fee // 2
        elif r["reg"] in ("US", "DE") and r["st"] == "pending":
            fee += r["qty"]
        if r["st"] == "delivered" and r["reg"] != "BR":
            fee -= 3
        tot += fee
    return ("Shipment log, applied top to bottom; a 'fix' line overwrites only that field of the same id:\n"
            + "\n".join(t for _, t in rows)
            + "\n\nAfter all lines are applied: ignore ids whose status is cancelled. For each remaining id, start from fee. "
              "If region is JP and qty > 15, halve the fee rounding down; otherwise, if region is US or DE and status is pending, add qty to the fee. "
              "Then, if status is delivered and region is not BR, subtract 3. What is the total over all remaining ids?"), tot


def big_mul(rng, n):
    """两个 n 位数相乘。"""
    a, b = (rng.randint(10 ** (n - 1), 10 ** n - 1) for _ in range(2))
    return f"Compute {a} * {b}.", a * b


FAMILIES = {"寄存器程序": register_machine, "约束组合": knapsack, "最长公共子序列": lcs,
            "路径计数": grid_paths, "发货流水": shipments, "大数乘法": big_mul}


def make(family, n, rng=None):
    rng = rng or random.Random()
    q, a = FAMILIES[family](rng, n)
    return {"family": family, "n": n, "prompt": q + "\n\n" + ONLY, "expected": a}


def grade(text, expected):
    m = re.findall(r"FINAL\s*[:：]\s*(-?[\d,]+)", text or "", re.I)
    try:
        return bool(m) and int(m[-1].replace(",", "")) == expected
    except ValueError:
        return False
