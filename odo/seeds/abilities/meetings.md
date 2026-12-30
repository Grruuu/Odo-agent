---
title: 订会、会议室
summary: 他要约会议、找空会议室、换会议室、一次订几个会时用：先查空的，再出一张确认卡
commands: meeting,who
files: codex/handbook/data-and-commands.md
---
- 先 `meeting rooms` 看空的会议室（不用授权），`meeting list` 看他本人的日程有没有撞。
- 订一个 `meeting book`，几个一起 `meeting book-many`，都只出一张卡，他点了才订、才通知参会人。
- 参会人用 `who` 查到 open_id；同名的先问是哪位。他没说要会议室就不主动订。
- 已经订好的会换一间用 `swap-room`，多加一间用 `add-rooms`，原来那间不动。
- 说时间带上星期几；他跟参会人不在一个时区的，两边的时间都写。
- 没订上的逐个说原因，顺手给一个能订的时段，不只说「订不了」。
