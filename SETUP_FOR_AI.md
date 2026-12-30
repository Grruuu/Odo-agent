# SETUP_FOR_AI —— 给 Claude / Codex 看的装配说明

你（Claude Code 或 Codex）在帮一位同事装他自己的飞书 AI 同事。照下面 5 步做，每做完一步跑一次 `python3 -m odo doctor`，全绿再往下。

几条底线：

- **凭证只进 `~/.config/feishu/<slug>.env`**（权限 600），不写进仓库、不打印到终端、不贴在聊天里。App Secret 让他自己粘进文件，你只读文件名。
- 只有一步要他去网页上点（飞书开放平台建应用），其余你来做。他不懂的词，换成大白话说。
- 本仓库单机就能跑：后台服务（`python3 -m odo serve`）和代回进程（`python3 -m odo codex-reply`）都在他自己的 Mac 上。

## 第 1 步：问 5 个问题

一次问完，等他答：

1. **它叫什么？** 中文名，再给一个英文小写短名（slug，只用 a-z、0-9、-），例：小橙 / `xiaocheng`。slug 用在目录、服务名、对话名上，之后别改。
2. **你怎么称呼？** 它提到你时用的称呼，例：「张三」「老板」。
3. **性格两三个词**，说话松还是紧，有没有口头禅。不想定就用默认：专业、短、偶尔带个「～」。
4. **你在哪个时区？** 它跟你说时间用这个。
5. **它主要帮你干什么？** 一句话就行，例：「查飞书文档和群消息、盯审批、催人」。

## 第 2 步：生成配置和人设

1. 复制 `odo.config.example.json` 为 `odo.config.json`，按回答填：
   - `bot.name` / `bot.slug` / `owner.name` 照第 1、2 题。
   - `bot.intro` 写「我是<名字>」，`bot.signature` 写卡片底部灰字，例「小橙 · 张三的 AI 同事」。
   - `bot.tagline` 按第 5 题改一句；`style.moods` 先留 `{}`（状态尾标默认不开）。
   - 用的是同事已经在聊的应用：先把 `runtime.only_from` 填成主人自己的 open_id，试装时只理他一个人，不会去回别人；第 5 步验收过了再清空。还不知道 open_id 就先别起代回。
   - 以 `_` 开头的键是注释，可以删。`odo.config.json` 不进 git（`.gitignore` 已写）。
2. 填 `docs/persona.md` 里所有「（在这里写：……）」的空位（名字和定位、被问「你是谁」的那句、性格），填完删掉开头那段「这是模板」的提示。没有空位的段落是通用底子，保留。
3. 时区不是北京时间的，在 `odo.config.json` 填 `owner.timezone`，写时区名，例 `America/Los_Angeles`。他说「明早 9 点提醒我」就按他那边算。

## 第 3 步：建飞书应用（唯一要他自己点的一步）

把下面的步骤原样发给他，等他回来：

1. 打开 <https://open.feishu.cn/app> →「创建企业自建应用」，名字和头像随意（建议和第 1 题一致）。
2. 「添加应用能力」→ 加「机器人」。
3. 「权限管理」→「批量导入/导出权限」→ 把本仓库 `deploy/feishu/scopes-L0.json` 的内容粘进去 → 确认。
   - 想让它读文档、多维表、日历、邮件、群里所有消息，用 `scopes-L1.json`（权限多，企业管理员可能要审）。先 L0 跑通再升也行。
   - `scopes-L2.json` 先不导：是改表格结构、在原邮件上回复用的，装好以后要用再开，见后面「表格的通用口子」。
   - 导入报某个权限名不存在：把那一项删掉再导，事后照第 5 步发消息时的报错补开。
4. 「事件与回调」→「事件配置」→ 订阅方式选 **使用长连接接收事件**，添加事件：
   - 接收消息 `im.message.receive_v1`
   - 消息被 reaction `im.message.reaction.created_v1`、取消 reaction `im.message.reaction.deleted_v1`
   - 消息撤回 `im.message.recalled_v1`
   「回调配置」→ 同样选长连接，添加 **卡片回传交互** `card.action.trigger`。
   - 长连接要后台服务在跑才能保存成功：先做下面第 4 步的第 1、2 项，起了 serve 再回来点保存。
5. 用到 L1 的用户权限（以他本人身份查文档、邮件）时：「安全设置」→「重定向 URL」加 `http://127.0.0.1:8765/oauth/callback`。
6. 「版本管理与发布」→ 创建版本 → 发布（企业内可用范围至少包含他自己）。
7. 「凭证与基础信息」里的 **App ID** 告诉你；**App Secret** 他自己粘进你建好的凭证文件（见第 4 步）。

## 第 4 步：凭证、Codex、后台服务

0. 装依赖：`python3 -m pip install --user -r requirements.txt`。
1. 建凭证文件（你建空模板，他填 Secret）：

   ```bash
   mkdir -p ~/.config/feishu && chmod 700 ~/.config/feishu
   cat > ~/.config/feishu/<slug>.env <<'EOF'
   FEISHU_APP_ID=cli_xxx
   FEISHU_APP_SECRET=
   FEISHU_OWNER_OPEN_ID=
   FEISHU_OWNER_CHAT_ID=
   EOF
   chmod 600 ~/.config/feishu/<slug>.env
   ```

   `FEISHU_APP_ID` 你填；`FEISHU_APP_SECRET` 让他打开文件自己粘。
2. 起后台服务，拿到他的 open_id 和单聊 chat_id：

   ```bash
   set -a; source ~/.config/feishu/<slug>.env; set +a
   python3 -m odo serve            # 前台先跑着看日志；长连接连上后回第 3 步第 4 项点保存
   ```

   让他在飞书里搜到这个机器人，给它发一句「你好」。日志里会打出一行 `[事件] oc_… text om_… 发送人 ou_…`：`ou_` 开头的是他的 open_id，`oc_` 开头的是这个单聊的 chat_id，分别填进 `FEISHU_OWNER_OPEN_ID`、`FEISHU_OWNER_CHAT_ID`。
3. Codex：`which codex` 或 ChatGPT 桌面版自带的 codex 都行，doctor 会找；没登录的先 `codex login`。用本机模型代理的，在 `odo.config.json` 填 `runtime.model_proxy`。
4. 建代回用的 Codex 目录并信任守卫，顺便生成收密码用的钥匙、收进自带的 23 张能力卡（在办、找人、改表、订会这些通用的）：

   ```bash
   python3 -m odo doctor --fix
   ```

   自带的能力卡不想要哪张：`python3 -m odo ability list` 看编号，`ability retire <编号>`，以后升级也不会再加回来。

   钥匙是 `ODO_VAULT_KEY`，自动写进凭证文件，别打印、别改、别删：换了以后，同事以前在密码卡里填过的就解不开了。后台服务已经在跑的，重启一次才读得到。

5. 装成开机自启的服务（停掉第 2 项前台跑的 serve 再装）：

   ```bash
   bash scripts/install-mac.sh
   ```

   日志在 `~/Library/Logs/<slug>/`。

## 第 5 步：验收

1. `python3 -m odo doctor --send-test`：全绿，并且他在飞书收到自检消息。报缺权限的，照错误里的权限名去开放平台开通、重新发版。
2. 让他私聊机器人「你是谁呀」：一两分钟内应该回一句和 `bot.intro` 一致的自我介绍，不客服腔。
3. 再让他派一件小事，例：「帮我看下今天有没有人在群里 @ 我」。
4. 说话风格回归：`python3 -m odo tone-check --case 你是谁`（全跑要十几分钟，可以之后再跑）。基线（`codex/evals/tone-baseline.json`）是通用的，他觉得新机器人的回答好了，再 `python3 -m odo tone-check --save` 存成他自己的。

装完告诉他三件事：日志在哪；改了 `odo.config.json` 或代码后要 `python3 -m odo codex-reply --restart`（等手上的轮次跑完再换，别用 `launchctl kickstart -k` 强杀；serve 用 `launchctl kickstart -k gui/$(id -u)/com.<slug>.serve`）；接下来想让它会新东西，看 README 里那几段话。

## 表格的通用口子（可选，装好以后再做）

装了它，机器人能以提的人本人的身份改飞书表格的几乎任何东西：加列、删列、视图、图表、子表、下拉、合并。不装也不影响聊天、查文档、改格子。同一批权限还管两件事：在原来那封邮件上回复或转发，把一张电子表格原样复制成几份。

1. **装 lark-cli**（飞书官方开源的命令行，固定 1.0.100；命令名单是照这一版核的）：

   ```bash
   npm i -g @larksuite/cli@1.0.100
   ```

   launchd 起的服务多半找不到 npm 装的命令，把真正的程序写进凭证文件 `~/.config/feishu/<slug>.env`：`ODO_LARK_CLI=<npm root -g 的结果>/@larksuite/cli/bin/lark-cli`。不用跑 `lark-cli auth login`：每次用的是同事自己授权的令牌，不存在 lark-cli 里。双机模式在服务端跑，镜像里已经装好（`deploy/hub/Dockerfile`），跳过这一步。
2. **开权限**（要主人去点）：开放平台「权限管理」→「批量导入/导出权限」，粘 `deploy/feishu/scopes-L2.json`，再创建版本、发布。
3. **打开开关**：发版通过以后，在凭证文件里加 `ODO_SCOPES_L2=1`（双机模式写在服务端的 `odo.env`），重启后台服务。**顺序别反**：权限没发版就打开，所有人的授权卡都会打不开（报 20027）。
4. 想让邮件签名里的小图标也带上：`python3 -m pip install --user resvg_py`。没装就去掉图标，信照发。
5. `python3 -m odo doctor` 里「表格的通用口子」变成 ✓。再让主人私聊一句「给我那张〈表名〉加一列『备注』」，附上表的链接：第一次会先发授权卡，他点完自动加好。改和删会先发确认卡，他点了才动。

## 更新到最新

主人说「更新 Odo」「同步最新的」，在装的那个目录里做：

1. **看变了什么**：`git fetch origin`，再 `git log --format='%cs %s' HEAD..origin/main`。挑跟他有关的几条讲给他听，他说行再往下。
2. **先存好他自己的**：`git status` 里有没提交的改动（人设、手册、名单这类），先提交一次。`odo.config.json` 和凭证文件不在 git 里，不会被动到。
3. **合进来**：`git merge origin/main`。有冲突的，`codex/notes.md`、`codex/learned.md`、`codex/pitfalls.md`、`docs/persona.md`、`odo/systems.json`、`odo/groups.json` 留他的；手册、语气两边都要，新规则加进来，他自己加的不删；拿不准的列给他选。不用 `reset --hard`，也不强行覆盖。文件名还是中文的旧版，合完照下面「旧文件名对照」收尾。
4. **补配置**：拿 `odo.config.example.json` 对一遍 `odo.config.json`，多出来的键告诉他是做什么的，要用才加。
5. **验**：`python3 -m pip install --user -r requirements.txt`、`python3 -m unittest discover -s tests`、`python3 -m odo doctor --fix`。没过的先修，修不好就退回合并前那次提交，照实告诉他。
6. **换上新代码**：`python3 -m odo codex-reply --restart`，后台服务照第 5 步最后那句重启。服务端另放一台机器的，照 `deploy/hub/README.md` 先备份再更新。
7. 让他私聊发一句试试。

### 旧文件名对照

2026-12-29 起 `codex/`、`docs/` 里的文件名改成了英文，内容没变。从更早的版本更新时，他改过的内容会跟着文件一起搬过去，另外两件要你做：

- 合并时报 `CONFLICT (file location)` 的，是他自己新建的文件，git 已经放进新目录，核对后 `git add` 就行。
- 他自己写的文件（定时任务、SOP、`odo/groups.json`、`odo/systems.json`、`odo.config.json`）里还写着旧路径的，照下表改。重启前又冒出旧名字的 `随手记.md`、`学到的.md`，把内容并进新文件再删。

| 旧 | 新 |
|---|---|
| `codex/手册.md`、`codex/手册/` | `codex/handbook.md`、`codex/handbook/` |
| `规矩与授权.md` | `rules-and-permissions.md` |
| `查数与命令.md` | `data-and-commands.md` |
| `在办能力与定时.md` | `todos-abilities-jobs.md` |
| `开发与转交.md` | `dev-and-handoff.md` |
| `系统办不了的你接着办.md` | `when-tools-fail.md` |
| `飞书表格.md` | `feishu-tables.md` |
| `做表和写稿.md` | `reports-and-drafts.md` |
| `codex/语气.md` | `codex/tone.md` |
| `codex/说话.md`、`codex/说话样本.md` | `codex/wording.md`、`codex/wording-samples.md` |
| `codex/群聊.md` | `codex/group-chat.md` |
| `codex/复核.md` | `codex/review.md` |
| `codex/经验.md` | `codex/pitfalls.md` |
| `codex/学到的.md` | `codex/learned.md` |
| `codex/随手记.md` | `codex/notes.md` |
| `codex/sop草稿/`、`范例/` | `codex/sop-drafts/`、`examples/` |
| `codex/回归/语气.json`、`语气基线.json` | `codex/evals/tone.json`、`tone-baseline.json` |
| `docs/开发须知.md` | `docs/development.md` |
| `docs/决策记录.md`、`决策记录.模板.md` | `docs/decisions.md`、`decisions.template.md` |
| `docs/Codex智力监控.md` | `docs/codex-health.md` |

## 常见问题

装的时候碰到的在下面。装好以后遇到「它怎么不会这个」，翻 [docs/FAQ_FOR_AI.md](docs/FAQ_FOR_AI.md)。

| 现象 | 多半是 |
|---|---|
| doctor「飞书应用」拿不到机器人信息 | App ID / Secret 不对，或应用没发版、没加机器人能力 |
| 长连接一直没连上 | 开放平台没选「长连接」，或改完事件配置没重新发版 |
| 授权卡打开报 20027 | 开了 `ODO_SCOPES_L2=1`，但 `scopes-L2.json` 还没导入或没发版：先去掉这行、重启服务，发版通过再加 |
| 发消息报 99991672 / 缺权限 | 照报错里的权限名开通，重新发版 |
| `secret-card` 说没配 `ODO_VAULT_KEY` | 跑 `python3 -m odo doctor --fix`，再重启后台服务 |
| 私聊发了没人回 | `codex-reply` 没在跑，或 Codex 没登录；看 `~/Library/Logs/<slug>/codex-reply.log` |
| 回得很慢 | 第一次起 Codex 对话要读手册，一两分钟正常 |
