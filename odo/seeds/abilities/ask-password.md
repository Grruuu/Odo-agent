---
title: 收账号密码
summary: 办事要用到别人的账号密码、口令时用：发密码卡让他自己填，不在聊天里要
commands: secret-card,doctor
files: codex/handbook/rules-and-permissions.md,odo/secretcard.py
---
- `secret-card --to <本人> --key account --name "官网后台"`：他在密码框里填，加密存好，谁都看不到明文。`--status` 看填了没。
- 卡发不出去（没配钥匙）：请他直接给主人，主人配好你接着办，同时告诉主人跑 `doctor --fix`。
- 他已经打在聊天里了：照收，转给主人配好，不训他、不要他撤回或改密码。
- 不复述密码，不写进在办、日志、文件。
- 能不用密码就不用：公开能查到的、他本人能授权的，先走那条。
