# ADD_SYSTEM_FOR_AI —— 接一个业务系统

给帮主人干活的 Claude / Codex 看。目标：同事在飞书里问机器人这个系统的事，它会查（必要时会办），说的是本人有权限看的数。

## 先问清楚

1. 系统叫什么、一句话是干什么的。
2. 怎么调：有 HTTP 接口（文档在哪）、有现成 MCP、还是只有网页？
3. **按谁的身份查**：每个同事用自己的账号（推荐），还是一个公共只读账号？
4. 同事最常问的三件事，各举一句原话。
5. 有没有写操作（建单、改状态、删除）。有的话，哪几个要本人每次确认。

## 放哪

| 东西 | 放哪 |
|---|---|
| 调用代码（登录、令牌、接口封装） | **系统自己的仓库**或一个单独的网关服务，不放进本仓库。本仓库只调它 |
| 凭证（账号、密钥、令牌） | 环境变量或那个网关里。不进任何仓库、日志、对话；不在聊天里要密码：要同事本人填的，用 `python3 -m odo secret-card --to <open_id> --key account --name "<系统名>"` 发密码卡，加密存进保险箱，代码里 `json.loads(vault.get("account:<系统名>"))` 取，得到 `account`、`password`。能当场试登录的，照 `odo/secretcard.py` 里的说明登记一种自己的，存之前先核对 |
| 给机器人的手册（怎么查、口径、坑） | 系统仓库里，例 `<系统仓库>/odo/handbook.md` |
| 登记 | 本仓库 `odo/systems.json` |

## 步骤

1. **做成命令**：机器人只会用 `python3 -m odo …` 命令和已接的 MCP。二选一：
   - 已有 MCP：在 `~/.codex/config.toml` 配好，代回的 Codex 自动带上（不想带的写进 `odo.config.json` 的 `runtime.disable_mcp`）。
   - 没有：在 `odo/` 加一个薄客户端模块 + 子命令（照 `docs/development.md`「加一条命令」），只做「带上本人身份 → 调系统 / 网关 → 打印 JSON」。按人查的加 `--user <open_id>`。查完是「这位没开这项」「没查到」这类正常答复的，退出码给 0，同时调 `runs.not_applicable("原因")` 留一笔。
2. **定档**：在 `odo/policy.py` 登记——只读的 `read`，改系统的 `business`。按本人身份查的只读命令放进 `PERSON_SCOPED`，替谁办只能用谁的身份。
3. **写手册**：在系统仓库写 `odo/handbook.md`：这个系统是什么、每类问题用哪条命令、字段口径、常见报错怎么跟人说。每条规矩最前面一句加粗写要点（`docs/development.md`「写手册」）。写操作写明：先说清要改什么，等本人确认再办，办完读回核对。
4. **登记**：`odo/systems.json` 加一项：

   ```json
   {
     "expense": {
       "label": "报销系统",
       "desc": "报销单、借款、付款进度",
       "repo": "~/Projects/expense",
       "handbook": "odo/handbook.md",
       "flow": "expense",
       "groups": [],
       "watch_cmd": "python3 -m odo expense-status --ticket {ticket}"
     }
   }
   ```

   `watch_cmd`（可选）：在办盯单子用，只读、打印 `{"tasks": [...]}`，格式见 `odo/syswatch.py` 开头。归这个系统的群写进 `groups`，群里听什么在 `odo/groups.json`。要让系统自己的工具接管某类在办（盯到变化先由工具判断要不要叫 Codex），在这一项里加 `tools` 登记，见 `docs/development.md`「流水线管的在办」。
5. **记能力**：`python3 -m odo ability add …`，写清它现在会查什么，同事问「你会什么」时才说得出。
6. **验收**：
   - `python3 -m unittest discover -s tests` 全过（新命令要有单测，网络调用 mock 掉）。
   - `python3 -m odo doctor` 里 `odo/systems.json` 显示登记了这个系统。
   - 重启代回：`python3 -m odo codex-reply --restart`。
   - 让主人私聊机器人问第 4 题的三句话，看它是否读了手册、用对命令、数对得上。
