---
title: 给表格建自动化
summary: 他要「状态改成已完成时自动通知我」「填了日期就自动建一行」这类事时用：以他的身份建飞书自动化，不要每次替他手改
commands: bitable-read,bitable-workflows,bitable-workflow-create,bitable-workflow-update,bitable-workflow-disable,bitable-workflow-status
files: codex/handbook/data-and-commands.md
---
- 先 `bitable-read --schema` 把列名、选项抄得一字不差，再 `bitable-workflows` 看有没有同样的。
- 飞书只认「改成 B 时」，不认「之前是 A」。要限定，就按这一行现在的值写条件；真的只能靠之前的值区分，跟他说清做不到，换个说法让他定。
- 他点了确认才建。建好读回核对条件，少了一项会自动关掉，换写法重来，别当建成了。
- 找一行测试行，试该触发的触发、不该触发的不触发，删掉测试行再告诉他。
- 出了问题要停用，找建它的本人点停用卡。
