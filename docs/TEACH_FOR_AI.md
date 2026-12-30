# TEACH_FOR_AI —— 教它一件事、纠正一次

给帮主人干活的 Claude / Codex 看。主人说「以后遇到 X 要这样」「刚才那样不对」，照这份把它落到机器人每次都会读到的地方。

## 落到哪

| 主人说的是 | 落到 |
|---|---|
| 办事的规矩、流程、SOP（遇到 X 先查 Y，再找 Z） | `codex/handbook.md` 或分册 `codex/handbook/*.md`；还没想清楚的先放 `codex/sop-drafts/`。要写整份 SOP 的，照 `docs/HANDBOOK_FOR_AI.md`「SOP」 |
| 说话方式（措辞、长短、语气） | `codex/tone.md`，照 `docs/TUNE_TONE_FOR_AI.md` |
| 群里该不该接话 | `codex/group-chat.md`，具体群的规则在 `odo/groups.json` |
| 某个人的习惯（他的表在哪、他不喜欢被催） | 让机器人自己记：它会写进 `codex/learned.md`；你也可以直接写 |
| 一样新本事（会查一个新东西、会走一个新流程） | `python3 -m odo ability add …`；要写代码的照 `docs/development.md` |
| 定时做的事（每天 9 点看一眼…） | `codex/jobs/<名字>.md`，格式照目录里现有的。任务文件一存就跑：先写 `enabled: false`，核完再打开 |
| 谁不主动找、找谁要先经他同意、哪个群不用 @ / 默认不说话 | 名单和开关，不写进手册：见 `docs/development.md`「东西放哪」的「名单类的开关」 |

**不要**写进 Claude 的记忆、skill 或 CLAUDE.md：代回跑的是 Codex，只读仓库里的这些文件。

## 步骤

1. 用一两句话复述你理解的规矩，问主人对不对。范围说清：对所有人，还是只对某个人 / 某个群。
2. 找到手册里管这件事的那一段，改那一段；没有就在最贴近的分册加一小节。**每条最前面一句加粗，说清「什么时候、怎么做」**（新开的对话开场只附这一句和行号，见 `docs/development.md`「写手册」），后面再写为什么，带一个编的例子（以「例：」开头）。旧写法跟新规矩冲突的，改掉旧的，不要两条并存。**写了「不要」「不许」的，同一条里写清那该怎么办**；要靠某样功能的，再写功能用不了时怎么办。只有「不许」没有出路，它会卡在那来回说同一句。
3. 会影响它怎么回人的，同一次加一道回归题（`codex/evals/tone.json`），新本事配「该用」和「不该用」各一道；然后 `python3 -m odo tone-check --case <题名>`。
4. 改了代码的跑 `python3 -m unittest discover -s tests`。
5. 只改了 `codex/` 的不用重启，代回每轮现读；改了代码的 `python3 -m odo codex-reply --restart`（等手上的轮次跑完再换新代码）。让主人私聊试一次。
