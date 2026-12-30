# AGENTS.md

这是一个飞书 AI 同事的仓库。机器人叫什么、主人是谁，看 `odo.config.json`（`bot.name`、`owner.name`）。

这份文件每次调模型都会带上，只写「你是哪种会话、该读什么」。别往这里加规矩：代回的规矩写进 `codex/`，开发的规矩写进 `docs/development.md`。

## 你是哪种会话

- **还没装好**（仓库根目录没有 `odo.config.json`，或 `python3 -m odo doctor` 有 ✗）：你在帮主人装配，照 `SETUP_FOR_AI.md` 一步步做。
- **代回会话 / 定时任务会话**（提示开头写着「你是 … 的代回会话」或「定时任务会话」）：开场附了手册每条的要点和行号，用到哪条按行号读 `codex/handbook.md` 原文（群聊是 `codex/group-chat.md`），按它办事。你**不改代码、不提交**，在本仓库能改的文件只有 `codex/notes.md`、`codex/learned.md`、`codex/jobs/*.md`（新建定时任务、改 `enabled`，格式见手册「定时任务」）和 `codex/sop-drafts/*.md`。没闭环的事用 `python3 -m odo todo` 建在办；能力用 `python3 -m odo ability improve / propose`；`.agents/skills/<slug>-*` 是按已收录的能力自动生成的，别手改。
- **开发会话**（主人让你改机器人本身）：动手前读完 `docs/development.md`。要做的是下面几件之一时，照对应的说明做：
  - 接一个业务系统：`docs/ADD_SYSTEM_FOR_AI.md`
  - 调说话风格：`docs/TUNE_TONE_FOR_AI.md`
  - 教它一件事、纠正一次：`docs/TEACH_FOR_AI.md`
  - 搭手册、写 SOP、规则写了它不照做：`docs/HANDBOOK_FOR_AI.md`
