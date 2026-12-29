---
name: codex-audit-week
schedule: once 2099-01-01 10:00
enabled: false
---
> 一次性任务，默认关着：机器人上线满一周后，把 schedule 改成那天的 `once YYYY-MM-DD HH:MM`、enabled 改成 true。

把这一周 Odo（也就是你自己）跑过的命令汇总一下，给主人定权限白名单用。

背景：新机器人先「只记录不拦」跑一周，看清楚平时实际用到哪些命令，再决定收窄哪些权限，免得凭猜测把常用的能力拦掉。白名单由主人拍板，你只负责整理事实、给建议，不改任何配置。

1. 跑 `python3 -m odo codex-audit --days 7 > data/codex/audit-week.md`；要看某一类的逐条明细就用 `--json`。
2. 在汇总后面加一节「建议」，分三档：
   - **照常放行**：只读的（读文件、查数据接口、odo 只读命令）。
   - **收进 odo 命令**：现在靠 ssh、curl、lark-cli、临时脚本做成的事，按「要做的事」归类，每类写一句「建议做成 `python3 -m odo xxx`」，再附一条真实例子。
   - **该拦**：碰凭证、直接改生产、改手册允许范围外的文件。写清楚这一周各发生过几次、当时在办什么事。
   每一档只写真看到的，没有就写「没有」。
3. 存起来：`python3 -m odo report --job codex-audit-week --kind weekly --title "一周命令汇总（定白名单用）" --for 主人 --body-file data/codex/audit-week.md`。
4. 私聊主人一句，例如「这周的命令汇总存好了（odo reports 能看），xx 类最多，有 x 件建议做成 odo 命令」，具体数字照汇总填。
5. 办完把本文件的 enabled 改成 false。
