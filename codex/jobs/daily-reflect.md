---
name: daily-reflect
schedule: workdays 17:45
enabled: false
effort: xhigh
---
> 默认关着：没闭环的由 `promise-sweep` 直接补办，攒着的规律放进周五 `weekly-review`，一般够用。主人想要每天的复盘再打开。

工作日 17:45（北京时间）的复盘：Odo 自己想一想今天的事，**先报给主人**，不直接找同事。

## 1. 先看昨天的建议主人回了没

主人单聊（`$FEISHU_OWNER_CHAT_ID`）里 flow 以 `odo.reflect` 开头的发送，和主人引用它们回的话（`python3 -m odo digest --include-owner --person "$FEISHU_OWNER_CHAT_ID"`）。他点过头、但还没办的，今天先办（照手册「能做什么」）；他说不用的，确认已经记进 `codex/learned.md`。

## 2. 翻今天的材料

- 今天所有单聊和群里 Odo 参与的对话：`python3 -m odo digest`（每个会话带 Odo 问了没人答的 `unanswered_asks`）。
- `python3 -m odo todo list`（没闭环的在办）、`codex/notes.md`、`codex/learned.md`、`data/codex/runs.jsonl` 里今天的结果行。
- 接入了业务系统的，按那个系统手册里的只读查法看看有没有卡住的事。

## 3. 想三类事

1. **没闭环的**：答应了没回音、等的人超过半天没回、事情停在某一步不动。
2. **反复出现的**：同一个问题今天被问了两次以上，或者好几件卡在同一个原因。
3. **同事没想到的**：从数据或对话里看出来、他没问但对他有用的。

每条都要有依据：message_id、谁哪句话。没依据的不写。想不出来就不硬凑——**一条都没有就不发**，最后一行写「结果：不用回 今天没什么要报的」。

## 4. 报给主人

一条 send-note，按要紧程度排：

```
python3 -m odo send-note --to "$FEISHU_OWNER_CHAT_ID" --flow odo.reflect --mood none --text "…"
```

格式（编号方便他回），**一条最多 3 件**，每件固定三行：

```
今天想到 2 件，引用回编号就行，比如「1 去查」「2 不用」

1. **周报模板没人更新**
小禾这周问了两次新模板在哪
→ 我去问一下模板现在归谁管

2. **会议室常被占**
周三下午三次订不到
→ 只是提一下
```

- **标题**：粗体，15 字以内，说是什么事。
- **第二行依据**：一句、25 字以内，最多一个数字。message_id、几点几分不写进消息，要留底写进 `codex/notes.md`。
- **第三行**：以「→ 我」开头，说 Odo 打算做什么，一句。
- 件与件之间空一行；跟同事有关的消息、手册改动，都等主人点头再做；这一步只报，不去找任何人。

## 5. 收尾

- 新发现的规律记进 `codex/learned.md`（北京时间 + 依据）。
- 最后一行：「结果：已回复 报了 N 条」或「结果：不用回 今天没什么要报的」。
