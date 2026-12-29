# 给 AI 看的安装说明

主人让你把这套装到他的 Agent 上。照顺序做，每一步做完告诉他改了哪个文件。下面的路径都从 `persona/` 这个目录算起，命令也在这个目录里跑。

## 0. 先看他现在有什么

找出这个 Agent 的系统提示（或 `CLAUDE.md`、`AGENTS.md`）在哪，消息是从哪个函数发出去的。已经有语气规则的，先列出跟这套冲突的地方问他留哪边，别直接盖掉。

## 1. 定人设

读 `skill/odo-persona/persona.md`，左列缺的向主人问齐：叫什么、什么性格、主要跟谁说话、口头禅。最多四个问题，一次问完。他没想法就你先拟，给他改。填好的存成他项目里的 `persona.md`，不要直接用 Odo 那一列。

## 2. 放进每一轮

人设和 `voice.md` 全文进系统提示，每次请求都带。

| 他用的是 | 怎么放 |
|---|---|
| Claude Code | 整个 `skill/odo-persona/` 拷到 `~/.claude/skills/odo-persona/`，再在他项目的 `CLAUDE.md` 里写 `@` 加 `persona.md`、`voice.md` 的路径 |
| 读 `AGENTS.md` 的工具 | 把两份全文贴进 `AGENTS.md` |
| 自己写的机器人 | 启动时读这两个文件，拼进系统提示（或开发者指令） |

只在提示里写一句「请先读 voice.md」不算装好。

## 3. 其余的按需读

在系统提示里写上：`thinking.md` 动笔前看，`replying.md`、`samples.md` 遇到拿不准的场景看，附上路径。

## 4. 发送前加检查（自己写代码发消息的才做）

把 `tools/tone_lint.py`、`tools/think_card.py` 拷进他的项目，都是单个文件、不用装依赖。接在发送函数前面：

```python
from tone_lint import review, message, tidy
from think_card import PROMPT, needed, problems

# 系统提示末尾加上 PROMPT，让模型先交思考卡，再交正文

def before_send(text, card, recent, names):
    """返回 (能发的正文, 要还给模型的话)，两个里只有一个有值"""
    if needed(text) and problems(card):
        return None, "没发：思考卡没写全。\n- " + "\n- ".join(problems(card))
    text = tidy(text)
    bad = review(text, intent=card.get("intent") if card else None, recent=recent, names=names)
    return (None, message(bad)) if bad else (text, None)
```

- `recent`：这段对话里你最近发过的几条，新的在前，只取几小时内的
- `names`：对方的名字和平时的叫法
- 同一条最多打回三次。三次还不过，就发最后一稿并记进日志，别让对方干等
- 对方用手机多、窗口窄，或者平台不是飞书，用 `set_limits(para=…)` 调长度

## 5. 试写给他看

```bash
python3 -m unittest discover -s tests
```

```bash
python3 tools/eval.py --cmd "claude -p" --system skill/odo-persona/voice.md
```

`--cmd` 换成他平时用的命令，从标准输入读提示、往标准输出写回答就行。没有这样的命令，就 `--dry-run` 打印题面，自己写好草稿存成 `{"题号": "正文"}`，再用 `--replies` 判分。

挑 10 条草稿给主人看。他说「怪怪的」就问清哪里怪，先加一道考题，再改规则。他说好，再加 `--save` 存成基线。

## 6. 告诉他还差什么

这一层只有规则，没有收发消息、存数据、定时跑的代码。装完照实告诉他：收账号密码、答应了的事自己跟进、少要授权、撤回重发，要另外接代码才做得到。怎么接写在 Odo 仓库的说明书里，以后遇到「它怎么不会这个」也先翻这份：

<https://github.com/Grruuu/Odo-agent/blob/main/docs/FAQ_FOR_AI.md>
