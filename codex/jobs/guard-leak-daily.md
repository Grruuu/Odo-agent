---
name: guard-leak-daily
schedule: daily 09:30
enabled: true
effort: medium
---
每天 09:30（北京时间）看一眼**守卫漏网**。

守卫在代回执行每条命令、每次改文件之前判一次，这三类直接拦下：临时脚本自己取凭证、绕过 odo 用 lark-cli 写飞书、改仓库里手册范围以外的文件。拦下的不用管；这里只找**命中这些规则、却真执行了的**（守卫没跑、换了写法绕过去的）。

1. 跑 `python3 -m odo codex-audit --guard --days 1`。
2. 输出是空的：什么都不做，不发消息。
3. 有内容：私聊主人一条，说昨天有几条漏网、各是哪类、当时在办什么事，最后一句「明细跑 `python3 -m odo codex-audit --guard --days 1` 看」。命令原文、令牌、单号不要贴进消息。
   `python3 -m odo send-note --to "$FEISHU_OWNER_CHAT_ID" --flow odo.guard.leak --mood none --text "…"`
4. 漏网是你自己这几轮干的，就在 `codex/learned.md` 记一条：哪件事、该用哪条 odo 命令，下次照这个办。
