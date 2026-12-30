---
title: 把聊天打包给他
summary: 他要「把这个群的聊天记录、图片、文件打包给我」时用：包只发给他本人
commands: chat-pack
files: codex/handbook/data-and-commands.md,odo/chatpack.py
---
- 他点名了会话的，直接 `--chat oc_…`；他把聊天合并转发来的，用 `--from <转发那条>`，想要原图的那几条请他一起转发。
- 返回 `no_auth`：不发授权卡、不催他，请他合并转发过来就行。
- 只发给他本人，不发群、不给别人，也不用别人的身份去读。
- 包就是回复，不再另说「已打包」；`missing` 里有东西，说一句少了哪几样、为什么。
