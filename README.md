# Odo：你自己的飞书 AI 同事

<p align="center"><img src="docs/images/odo.webp" alt="Odo" width="220"></p>

一个跑在你 Mac 上的飞书机器人。同事私聊它、在群里 @ 它，它用 Codex 想、用 `python3 -m odo …` 命令办事：查消息和文档、读写多维表、盯在办、替你找人问事、到点跑定时任务。

跟别的机器人不一样的是它怎么跟人相处：说话像同事，先想再说，知道什么时候只贴个表情、什么时候发卡片、什么时候收进话题、什么时候别打扰。这些规则、代码和考题都在这里。

仓库不带任何业务系统。装好后它叫什么、怎么说话、会什么，都是你的。

## 两种用法

### 复刻一个完整的

前提：macOS、Python 3.9+、Codex（ChatGPT 桌面版自带，或 `npm i -g @openai/codex`）、一个能建企业自建应用的飞书账号。

把仓库拉到本机，在目录里打开 Claude Code 或 Codex，发这句：

> 照 SETUP_FOR_AI.md 帮我装好我自己的飞书 AI 同事。

它会问你 5 个问题，带你在飞书开放平台点一次，其余它来做。

### 只要拟人这一层

已经有自己的 Agent，不用飞书、不用 Codex 也行。把仓库给它，发这句：

> 读 persona/INSTALL_FOR_AI.md，把这套装到你自己身上。

`persona/` 不依赖仓库里的其他东西，可以单独拷走。它只管说话和相处的规则：收密码、自己跟进、少要授权这些还要有代码，照[说明书](docs/FAQ_FOR_AI.md)补。

## 跟人相处的那一层

| 管什么 | 规则 | 代码 |
|---|---|---|
| 语气、软化、不说客服腔 | [codex/tone.md](codex/tone.md) | `odo/style.py`、`odo/semantic.py` |
| 回之前先想：真正要办成什么、会卡在哪 | [codex/handbook.md](codex/handbook.md) | `odo/think.py` |
| 要不要现在回、先回哪件 | [codex/handbook.md](codex/handbook.md) | `odo/triage.py`、`odo/pending.py` |
| 贴表情：哪种情况贴、贴哪个、换着贴 | [codex/wording.md](codex/wording.md) | `odo/emojipick.py`、`odo/reactions.py`、`odo/emotion.py` |
| 用文字、卡片还是选择按钮，长了怎么折叠 | [codex/handbook.md](codex/handbook.md) | `odo/send.py`、`odo/choices.py`、`odo/taskcard.py` |
| 多张卡收进一个话题 | [codex/handbook.md](codex/handbook.md) | `odo/cardthread.py` |
| 一件事只留一条消息，发错了怎么改 | [codex/handbook.md](codex/handbook.md) | `odo/onemessage.py`、`odo/msginfo.py` |
| 群里什么时候接话、什么时候不出声 | [codex/group-chat.md](codex/group-chat.md) | `odo/grouppending.py`、`odo/silentgroup.py` |
| 怎么称呼人、怎么 @ 人 | [codex/wording.md](codex/wording.md) | `odo/callname.py`、`odo/atnames.py` |
| 对方请假、下班、在忙 | [codex/handbook.md](codex/handbook.md) | `odo/leave.py`、`odo/workhours.py`、`odo/frontdesk.py` |
| 急件、催人、替人问话先经本人同意 | [codex/handbook.md](codex/handbook.md) | `odo/rush.py`、`odo/consent.py` |
| 他说得短它也说得短，先说是哪件事 | [codex/tone.md](codex/tone.md) | `odo/shortreply.py` |
| 改完规则有没有变差 | [codex/evals/tone.json](codex/evals/tone.json) | `odo/tonecheck.py` |

## 干活的那一层

| 管什么 | 规则 | 代码 |
|---|---|---|
| 手册怎么写、规则怎么被它读到、SOP 怎么入库 | [docs/HANDBOOK_FOR_AI.md](docs/HANDBOOK_FOR_AI.md) | `odo/rulecard.py`、`odo/abilities.py` |
| 系统说办不了，怎么接着把事办成 | [codex/handbook/when-tools-fail.md](codex/handbook/when-tools-fail.md) | |
| 自带的 23 张能力卡：在办、找人问事、找资料、改表、订会、发信…… | [odo/seeds/abilities/](odo/seeds/abilities/) | `odo/abilities.py` |
| 改飞书表格：改格子、标红、下拉、复制整张表、搭多维表格和仪表盘 | [codex/handbook/feishu-tables.md](codex/handbook/feishu-tables.md) | `odo/sheetupdate.py`、`odo/sheetcopy.py`、`odo/basebuild.py` |
| 上面没有的表格操作，用同事本人的身份办，改和删先确认 | [codex/handbook/feishu-tables.md](codex/handbook/feishu-tables.md) | `odo/larkrun.py` |
| 三份编好的 SOP：办一件事、几个人各办一段、到点自己跑 | [codex/sop-drafts/examples/](codex/sop-drafts/examples/) | |

## 装好以后，想让它多会点东西

在这个目录里打开 Claude Code 或 Codex，把对应的那段话发给它：

**接一个业务系统**

> 照 docs/ADD_SYSTEM_FOR_AI.md，把 <系统名> 接进来。它的接口文档在 <链接或路径>，我想让同事能问它 <举两个例子>。

**调说话风格**

> 照 docs/TUNE_TONE_FOR_AI.md 调一下它的说话风格。我觉得它 <太啰嗦 / 太硬 / 太客气……>，比如这条回复：<贴一条>。

**教它一件事、纠正一次**

> 照 docs/TEACH_FOR_AI.md 教它：以后 <遇到什么情况> 要 <怎么做>，不要 <怎么做>。

**搭你们自己的手册、写一份 SOP**

> 照 docs/HANDBOOK_FOR_AI.md，把 <哪件事> 写成一份 SOP。我们现在是这么办的：<讲一遍，或贴文档链接>。缺的你问我，写完先给我看。

**更新到最新**

> 照 SETUP_FOR_AI.md「更新到最新」，把这个目录更新一下，先告诉我这次变了什么。

只装了拟人那一层的，把这句发给你的 Agent：

> 去 https://github.com/Grruuu/Odo-agent 拿最新的，照 persona/INSTALL_FOR_AI.md「更新到最新」给你自己更新，先告诉我这次变了什么。

**体检**

> 跑一下 python3 -m odo doctor，有没过的帮我修好。

**有个地方不对，或者想知道 Odo 是怎么做到的**

> 翻一下 docs/FAQ_FOR_AI.md，我这里的情况是：<看到了什么>。

## 目录

| 路径 | 是什么 |
|---|---|
| `odo.config.json` | 机器人的名字、主人称呼、签名（从 `odo.config.example.json` 复制，不进 git） |
| `docs/persona.md` | 人设：它是谁、什么性格 |
| `codex/` | 它回人时读的手册、说话方式、样本、定时任务（`codex/jobs/`）、SOP 草稿和范例（`codex/sop-drafts/`）、考题（`codex/evals/`） |
| `agents/` | 每类会话（私聊、群聊、在办、定时……）的开场白和能用的命令档位 |
| `odo/` | 代码：飞书收发、代回进程、命令行 |
| `odo/systems.json`、`odo/groups.json` | 接了哪些业务系统、群里听什么（默认都空） |
| `persona/` | 拟人这一层的独立版：规则、检查工具、考题 |
| `deploy/feishu/` | 飞书权限导入 JSON（L0 起步、L1 全功能、L2 改表格结构和回邮件，可选） |
| `docs/FAQ_FOR_AI.md` | 说明书：按现象找解法，给 AI 翻 |
| `docs/HANDBOOK_FOR_AI.md` | 手册和 SOP 怎么写、规则怎么被它读到 |
| `docs/decisions.template.md` | 要你拍板的事怎么记（空模板） |
| `docs/development.md` | 改代码前读 |

## 常用命令

```bash
python3 -m odo doctor                 # 体检
python3 -m odo send-note --to <chat_id> --text "…" --flow <项目.用途>
python3 -m odo todo list              # 在办
python3 -m odo run list               # 最近的代回记录
python3 -m odo tone-check             # 跑说话考题
python3 -m odo --help                 # 全部命令
```

凭证在 `~/.config/feishu/<slug>.env`，不进仓库。

## 没包含什么

- 任何业务系统的 SOP、接口、账号，谁管什么的名单。手册里跨公司通用的做事方式都在，自己公司的要照 `docs/HANDBOOK_FOR_AI.md` 写。
- 看聊天记录、在办、能力的网页平台。这些现在用命令看（`python3 -m odo todo / ability / run / digest`）。
- 真实聊天。例句、考题、测试、SOP 范例里的人名、单号、数字都是编的。

## 参考

`persona/skill/odo-persona/voice.md` 第 5 节和 `persona/tools/tone_lint.py` 的一部分规则，取自下面两个 MIT 许可的项目里适合聊天的部分：

- [Humanizer-zh](https://github.com/op7418/Humanizer-zh)
- [说人话 shuorenhua](https://github.com/MrGeDiao/shuorenhua)

## 许可

[MIT](LICENSE)
