# Codex 监控：连通 / 路由 / 智力

代码：`odo/codexhealth.py`（调度、三盏灯、告警）、`odo/healthbank.py`（题库）、`odo/healthjudge.py`（判定）、`odo/healthbaseline.json`（固定基线）。命令：`python3 -m odo codex-health status / history / run / calibrate`。

## 为什么这样设计
允许写过程的题，弱模型低档位也能全对，分不出来；一轮里多次请求的思考量要分开算，加总会误报「疑截断」；断网、429 要记在连通上，不能算成「智力变红」。所以三盏灯分开判。

## 实时额度与吐字速度（不占考题）
- **被动实时同步（0 额外 token）**：本机代回进程每 60 秒（及每轮代回结束立刻）扫 `~/.codex-<slug>/sessions/` 与 `~/.codex/sessions/` 最新 rollout 尾部的 `token_count.rate_limits`，以及 `~/.opencodex/usage.jsonl`，有变化即 `codex-health live-push` 到服务端，并按小时 / 变动 ≥0.5% 记一笔，画消耗曲线。
- **主动零考题刷新**：`codex-health quota-request` 只让本机发 1 次极简单字探针取 `x-codex-*` 响应头，不跑考试。

## 连通怎么判
- 探测首字、流式是否被憋成整段、考题完成率；考试并发默认 2（`ODO_HEALTH_WORKERS`），避免体检本身像压力脚本撞出 502。
- 读 `~/.opencodex/usage.jsonl` 算近 4 小时 / 24 小时的纯吐字速度（`outputTokens / (lastOutputMs - genStartMs)` 中位数，至少 10 条样本）：`< 30 tok/s` 预警、`< 20 tok/s` 异常（抓订阅端暗中限速）。
- 近 4 小时 429 限流 ≥ 10 次且占比 ≥ 5% 时连通灯预警，反映当下是否撞限流窗口。

## 智力怎么判
每组 5 题（寄存器 60 步、约束组合 18 件、路径计数 18×18、150 行流水按规则汇总、大数乘法 22 位），随机生成、不许写过程。最近 15 题合并，不到 10 题显示「数据不足」。
- 正确率对基线做二项检验：p<0.02 预警，p<0.002 异常。抓换成弱模型。
- 思考量倍数（逐题取对数平均）：<0.85 或 >1.3 预警，<0.75 或 >1.6 异常。抓降档位、截断、换模型。

## 测不出来的
- 换成同级的另一个模型：题目分不开，靠路由灯。
- 基线只代表校准那天的水平；校准那天如果已经降智，看不出来。
- 上游谎报模型名、只在长对话或工具调用里变差。

## 基线
仓库自带的 `odo/healthbaseline.json` 是参考值。换主力模型、改题型难度，或者第一次部署自己的机器人时，在确认没降智时跑 `python3 -m odo codex-health calibrate --rounds 12` 重新定基线。基线不滚动更新，否则慢慢变差会被当成正常。
