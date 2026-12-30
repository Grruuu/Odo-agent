# agents：每类会话的定义

每类 Codex 会话一份文件（回复、群聊、在办、定时、转交、复核……），代回进程开对话时按名字取。改会话开头的提示、换档位，改这里，不改 `odo/codexreply.py`。提交号就是版本号（记在每轮运行记录里）。

开头 `---` 之间：
- `kinds`：哪些对话类型（对话名 `<slug>--<类型>--…` 里的类型）归这类会话，用来定权限。
- `tiers`：能用哪几档 odo 命令（read / write / send / business / confirm，见 `odo/policy.py`）。
- `effort`：默认思考档位；`deep_effort`：碰到写方案、调研、排障这类活用的档位（只对回复类生效）。
- `light_effort` / `light_model`：在办专用，例行复查用的低一档和轻量模型（`codexreply.todo_effort` / `todo_model`）；不写就一律用默认。
- `model`：要换模型时才写，不写就用代回进程的默认模型（`codexreply.MODEL`）。代回每轮现读这些文件，改这里不用重启。定时任务可在 `codex/jobs/*.md` 开头写 `model:` 单独覆盖。
- `context_window` / `auto_compact_token_limit`：可选，需要为某类会话单独放开长上下文时才写，不写按模型默认窗口走。

正文：
- `## 开场`：新开对话时第一段提示，一行一句。
- `## 续接`：续接已有对话时的开头；没有这一节的，由代码给（比如回复类给手册改动）。别在这里写「先重读 xx.md」：group-chat.md、review.md、系统手册由代码按版本判断，没改不让重读、改了只贴改动（`doc_delta`）。
- 其它小节由对应的代码按名字取（例如在办的 `## 合并`）。
- 可以用的占位：回复类的 `{systems}`（接入的各系统手册），定时类的 `{name}` `{head}` `{ref}`，复盘类的 `{job}`；各文件开头有说明。

背景（在办、最近聊天、个人能力……）每轮由代码现查现填，不写在这里。
