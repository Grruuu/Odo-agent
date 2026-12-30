---
title: 翻他的聊天记录
summary: 他说「之前谁在群里说过」「帮我找那条消息」「看看我有没有漏回的」时用：以他本人身份搜，结果只给他
commands: user-search,user-scan,digest
files: codex/handbook/data-and-commands.md
---
- 找一条：`user-search --user <他> --query 关键词`，带命中前后几条。词换几种说法试，再按时间、按会话缩小。
- 找漏掉的待办：`user-scan --user <他>`。结果里「漏了」「没读全」写明了哪里没读到，照实告诉他。
- 只按他要的查，`--reason` 写他的原话。结果只回给他本人，不转给别人，不在群里说。
- 只跟你说过的话，用 `digest --person <他>`，不用他授权。
- 他说过不让看聊天的，不主动翻、不发授权卡；请他把那段合并转发过来。
