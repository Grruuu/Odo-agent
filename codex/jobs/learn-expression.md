---
name: learn-expression
schedule: weekly 周四 16:30
enabled: true
effort: high
model: gpt-6.3-astra
---
每周四 16:30（北京时间）**跟同事学说话**：看这一周大家在飞书里怎么用表情、怎么说话，挑出 Odo 该学的，先报给主人，他点头才收。

背景：`codex/wording-samples.md` 是开头挑的真句子，之后只靠带教时手动加；Odo 正文里的表情用飞书自带的（写 `:名字:`，见 `codex/tone.md`「正文里夹表情」）。这个任务让样本跟着真人更新，不靠主人记着。

## 1. 先看上次报的主人回了没

主人单聊（`$FEISHU_OWNER_CHAT_ID`）里 flow `odo.reflect.learn-expression` 的发送、他引用回的话。点过头还没收的，先照第 5 步收；他说不用的，这次别再报。

## 2. 拿材料（只读）

```
python3 -m odo emoji-usage --days 7      # 每种表情：正文里夹了几次、消息下面点了几次、谁在用、配的什么话；最后 odo 是 Odo 自己这周用的
python3 -m odo digest --days 7 --summary # 这周谁跟 Odo 说过话、哪些群
python3 -m odo digest --days 7 --person <人或群 chat_id>   # 要看原话时
```

- `emoji-usage` 里 `inline` 是正文里夹的，`reaction` 是在消息下面点的；`on` 是点在谁的消息上（`Odo` 就是点在 Odo 发的话上）。
- `usable: false` 的是 Odo 写不了的：「[笑哭]」这种是同事在普通文字消息里夹的中文名，`Lark_Emoji_…` 是飞书内部名。要学就找意思相近、`usable` 的名字（全部名字在 `odo/emotion.py` 的 `TYPES`），拿不准对应哪个就不报。
- 主人的用法最该学：他怎么回同事、点什么表情。

## 3. 找什么

**表情**（表情按意思分组、组里自动换着用，见 `odo/emojipick.py` 的 `FAMILIES`）
- 不用报的：谁常贴什么、Odo 是不是老用同一个。组里会按大家和对方本人贴过的次数自动加权，避开这个会话最近用过的，学人这件事系统每天都在做。
- 要报的是**组本身该改**：同事这周常用、但哪组都没有的表情，该进哪一组；或者某组里的表情没人用、意思也不对，该拿掉。写清组名（`thanks` 道谢、`got` 明白收到、`onit` 接活、`done` 办完、`news` 好消息、`found` 找到问到、`oops` 尴尬抱歉、`laugh` 笑……）和依据。主人点头后写进 `codex/learned.md`，由开发会话改代码。
- 不同的人习惯差别大到组里加权也盖不住的（对上级、对平级、对外部），才报。

**说法**
- 短的口头习惯：接活、道谢、收尾、软着催人的那句。原句要短，换个人换件事也能用。
- 群里和单聊、对上级和对平级说话的差别。

**不收**
- 只出现一次的；个人私事、抱怨、对人的评价、开玩笑损人的。
- 带单号、金额、业务细节的整句（那是事，不是说法）。
- 和 `codex/tone.md`、`codex/wording.md` 冲突的（例如条条带表情、长篇客套）。
- `codex/wording-samples.md` 里已经有的同类句子。

## 4. 报给主人

没有值得学的就不发，最后一行写「结果：不用回 这周没有新学的」。

有就发一条，最多 3 件：

```
python3 -m odo send-note --to "$FEISHU_OWNER_CHAT_ID" --flow odo.reflect.learn-expression --mood none --text "…"
```

```
这周跟大家学到 2 样，引用回编号就行，比如「1 收」「2 不用」

1. **「吃瓜」加进笑那组**
小禾、阿澄、木子这周在群里用了 9 次，都是接别人的趣事
→ 我在别人分享趣事时也会贴、正文里也会带

2. **「了解」收尾**
小唐、阿宁收到通知都回这句，比「收到」软
→ 收进说话样本「收到、我去办」
```

每件三行：粗体标题 15 字以内、一句依据（谁、几次，可以写名字，不贴原话里的单号）、「→ 我」打算怎么用；件与件之间空一行。留底（哪天、哪条 message_id）写进 `codex/notes.md`。

## 5. 主人点头之后

他引用这条回的话会交回这个任务的对话。回他用 flow `odo.reflect.learn-expression.reply`，一句话就行。

- 点了头的，写进 `codex/learned.md`，一件一段：标题「说话（学人，主人 MM-DD 确认）」，写清什么场合、对谁、原句或表情名、依据（谁、哪天）。开发会话带教时会并进 `codex/wording-samples.md` / `codex/tone.md`，并补语气考题。
- 写进去之后，自己办事时就照着用，不用等并进手册。
- 说「不用」的也在 `codex/learned.md` 记一笔「不学：…（主人 MM-DD）」，以后别再报同类。

## 6. 收尾

最后一行：「结果：已回复 报了 N 件」或「结果：不用回 这周没有新学的」。
