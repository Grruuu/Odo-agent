---
title: 从聊天里整理待办表
summary: 他要「把群里派给我的事整理成表」「每天帮我记待办」时用：建一张只有他看得到的待办表，重跑不重复
commands: chat-todo,user-scan
files: codex/handbook/data-and-commands.md
---
- 先 `user-scan` 读他要的那几个会话，挑出真派给他的事：谁派的、要什么、什么时候要、原消息在哪。只是讨论、已经办完的不算。
- `chat-todo --user <他> --file 事项.json`：同一件事每次用同一个 key，重跑改原来那行，不加新行。
- 他自己改过的状态、备注不覆盖。
- 看表里已有的用 `chat-todo --read`，别用 `knowledge-read` 读这张表：会把他的聊天内容存进查询记录。
