---
title: 发文件
summary: 要给人发一个或好几个文件时用：几个就一个一条直接发，多的放云盘文件夹发一个链接，不打压缩包
commands: send-file,send-image,make-docx
files: codex/handbook/data-and-commands.md
---
- `send-file --attach 文件1 --attach 文件2`，或 `--attach 整个文件夹`：5 个以内一个一条，更多的自动进云盘文件夹、只给收件人看，`--name` 写文件夹名。
- 重发改过的同名文件，旧版会自动撤回；两份都要留的加 `--keep-old`。
- 返回里有 `not_sent`，只补没发出去的那几个，不整批重来。
- 文件本身就是回复，不再另发一句「文件已发送」。要说的只有他打开前该知道的：缺哪几份、数是哪天的。
- 发完打不开、没权限的，查是不是转给了别人：那个链接只有收件人能开，要给谁就再发一次。
