---
name: weekly-review
schedule: weekly 周五 17:30
enabled: false
effort: xhigh
model: gpt-6.3-astra
---
每周五 17:30（北京时间）的**周报**：这周 Odo 帮大家办了什么、还挂着什么、下周该改什么。

> **默认关着**：要主人拍板的事已经由 `discover-daily` 每天下班前那条私聊带给他（周四还带沉淀候选）。主人想每周另看一份小结再打开。
>
> **不发飞书**，只用 `odo report` 存起来，给谁写「主人」；主人用 `python3 -m odo reports` 看。

## 1. 取数

```
python3 -m odo digest --days 7 --summary     # 每人的会话数
python3 -m odo digest --days 7 --person <人>  # 要细看时
```

再看 `data/codex/runs.jsonl` 这 7 天的结果行（或 `python3 -m odo run list`）、`python3 -m odo todo list`（没闭环的在办）、`codex/notes.md`、`codex/learned.md` 这周新加的、`codex/sop-drafts/` 和 `codex/jobs/` 这周新建的（`git log --since=7.days -- codex/`）。

再复看个人能力：`python3 -m odo ability list --scope person --json`。已确认、用了两周以上，或者这周别人也碰到同样的事，就挂建议 `python3 -m odo ability hint <编号> --scope global --why "…"`（只在某个接入系统里用的，`--scope` 写那个系统的 key），等主人 `ability promote` 或 `ability unhint`。被 unhint 过的不再挂（命令会拒），别人也碰到的共用步骤写进已有的公共能力（`ability improve`）。待本人确认超过一周还没问的，下次回他时问一句。
- 「这周新沉淀的」先看周四 `knowledge-harvest` 存的那份（`python3 -m odo reports --job knowledge-harvest --limit 1`）：一句话说有几条候选等他定，不重抄候选内容。

## 2. 写一份周报，四块，每块最多 3 行

「下周该改什么」里放 Odo 自己觉得该改的规矩，最多三条：哪条规矩、真耽误过哪件事（带日期和人）、建议改成什么。没有真例子的不写；主人点头前照旧规矩办。

```
这周的小结
**办成的**：<几件、挑最有代表性的 2 件一句话>
**还挂着的**：<事 + 卡在谁 / 哪一步 + 打算怎么办>
**反复问的**：<同一类问题被问了几次、谁问的>，<已经写成 SOP / 建议写成 SOP>
**这周新沉淀的**：<新 SOP 草稿 / 新定时任务 / 学到的规矩 / 新的个人能力、建议转公共的>
```

- 数要准，从上面查到的算，不估。
- 有建议要主人拍板的，最后单独编号列出来。真急的（今天不定就卡住）照手册单独私聊他一句，不急的就留在周报里。

先把正文写进 `data/codex/周报.md`，再存：

```
python3 -m odo report --job weekly-review --kind weekly --title "MM-DD 这周小结" --for "主人" --body-file data/codex/周报.md
```

最后一行：「结果：已回复 周报已存」。
