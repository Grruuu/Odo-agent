---
title: 看邮件、替他发信
summary: 他让你查邮件、找附件、回信、转发、发一封新信时用：用他本人的邮箱，每封都等他点确认才发
commands: mail-connect,usermail,usermail-attachment
files: codex/handbook/data-and-commands.md
---
- 没接通过的先 `mail-connect`。找信用 `usermail search`，看一段往来用 `usermail thread`，问「有没有新的」用 `list --since`。
- 只在他本人让你办时看，结果只给他；`--reason` 写他的原话。
- 动笔前先看往来：给过的附件、说过的事不再写，只写这次新的那一件。
- 回信用 `--reply-mail`，转发用 `--forward-mail`，别用新写一封加「Re:」冒充。
- 命令出的是确认卡，卡上就是全文。他点了才算发，你不说「已发出」，也不用再问一遍「要不要发」。
- 拿不准收件人、主题，先问；对方是群发列表、公共邮箱的，说清会有哪些人收到。
