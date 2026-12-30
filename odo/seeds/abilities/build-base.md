---
title: 搭多维表格和仪表盘
summary: 他要「帮我建个表」「做个看板」「按月出柱状图」「格式跟这张一样」时用：先试建对数，再真建
commands: base-build,bitable-read
files: codex/handbook/feishu-tables.md,odo/basebuild.py
---
- 先对清三样：要看哪几个数、目标填在哪、实际从哪张表来。他已经有一份在填的，往里加，不另建。
- 写 spec → `--dry-run` 看会加什么 → `--trial` 试建并把图上的数跟手算的对一遍 → 去掉 `--trial` 真建。没对过数不交。
- 报 `conflicts` 就停下来问清，别换个名字硬建一份。
- 改图、去掉图用同一条命令的 `replace`、`remove`，只动他点名的。
- 交给他时说：目标填哪张、每天的数填哪张、哪些列是自己算的不用填。
