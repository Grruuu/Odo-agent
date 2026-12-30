---
title: 一批要点的确认卡
summary: 同一件事有 3 张以上确认卡，或请他点一张之前发过的卡时用：收进一个话题，他回一句「都发」就一起办
commands: confirm-all,send-note,usermail
files: codex/handbook/rules-and-permissions.md
---
- 满 3 张的，先 `send-note` 发一句说清是什么、一共几张，后面每张带 `--thread <那一句>`、`--total N`，卡都收在话题里。
- 他看过以后说「都发」「都确认」：`confirm-all --user <他> --said <他那句> --thread <话题那一句>`。那句话要是他本人、在卡发出以后说的。他说停就 `--stop`。
- 删东西、授权、几个方案里选一个的，还是逐张点，不替他一起确认。
- 请他点之前发过、还没点的卡：`send-note --with-card <卡的 om>` 把原卡跟在话后面，说「点下面这张」，点哪张都算。
- 办完逐张核对结果，再说一次总数：成了几张、没成几张、为什么。
