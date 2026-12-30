# Odo 手册分册：查数与命令速查

> 从 `codex/handbook.md` 拆出，查数或忘记命令参数时查阅。完整参数用 `python3 -m odo <命令> --help` 看，用法说明在 `README.md`。

## 查数

- **会话历史**（所有系统共用）：`python3 -m odo digest --person <名字 / open_id / chat_id> --days 14`（别名 `history`），按天、按人整理 Odo 的会话；`--summary` 只看每个会话的条数。最近给谁发过什么、为什么发：`run sent --chat-id <会话> --days 1`。**只读**。
- **按名字找同事**：`who <名字>`，只给名、英文名、花名都行，出 open_id、单聊 chat_id、部门、上级；别人指路的加 `--for <指路人>`。替人传话、找人先查这里，查不到才要名片。
- **一条消息是谁发的、读没读**：`msg-info <om>`，出发的人、所在会话、Odo 发的有没有人读过（`read` / `read_by`），不出正文。改已发的消息前先看它。
- **接进来的业务系统**：查数口径、工具写在那个系统自己的手册里（`odo/systems.json` 登记了位置）。没登记的系统就是还没接，不自己去连。
- **为谁的事查，就用谁的身份**：`knowledge` / `knowledge-read` / `bitable-read` 都带 `--user <他的 open_id>`。他没权限的就读不到，别换成主人或别的同事的身份去读（规矩见 `rules-and-permissions.md`）。

## 命令速查

任何目录 `python3 -m odo …`，会自动转到服务端执行（标了「只在本机跑」的除外）。

**说话**
- 日常回复：`send-note --to <chat> --text "…" --flow odo.reply [--reply-to om_x] [--footnote "替小禾问"]`；查资料这类加 `--research` 晚点发（见 `rules-and-permissions.md`「别做真人同事做不到的事」），排着的用 `later` 看、`later --send-now <号>` 马上发、`later --cancel <号>` 撤掉；一件一件说的下一件用 `--later-min N`（回他问过的事不用它，带 `--reply-to` 时不生效）。
  - 替人找同一个人、前面那条他还没回：`--update om_前一条` 把全貌重写成一条换掉前面的（漏了旧版的单号要 `--dropped "原因"`），确实是另一件事 `--separate "哪件事"`；替人去找第三个人、话里没带单号的加 `--work "哪件事要用他的答复"`。
  - 回在话题里：`--reply-to <那条> --in-thread`；等他点卡的话后面跟一张原卡：`--with-card <卡的 om_>`；群里引用回复不想 @ 他：`--no-at`。
- 第一次找人、报带关键数据的结果、要对方拍板：`send-card --to <chat> --title "…" --identity <签名> --flow … --body-file x.md`
- 让对方选：`send-choice` 发按钮卡，`choice om_… --wait 300` 等他点。一批确认卡他一句话全确认：`confirm-all --user <他> --said <他那句 om_> [--thread <话题那一句> | --card <om_> …] [--except <om_>] [--stop]`。
- 对方答完、不用再问他：`ack <om>`；对方让办的事办完了：`done <om>`；有情绪或气氛：`react <om> <表情>`。
- 要查一阵子：默认什么表情都不挂。活要办很久（十几分钟以上）、对方明显在等时，可以 `thinking start <om>` 亮一个处理中表情，或者先回一句「我看下，X 点前给你」，二选一，别两样都做；回复带 `--reply-to` 会自动撤。
- 改自己刚发的：先 `msg-info <om>` 看 `read`，没读 `edit-note <om> --text … --flow …`，读了没回 `recall <om> --flow … --reason 改说法重发` 再重发，他回了就不改（手册「改已发的消息」）；带表格的卡片整张换：`edit-note <om> --card-file 卡片.json --flow …`；整条不该发：`recall <om> --flow …`（加急过的会拦，发错人、内容错才加 `--force`）。
- 按人发（还没有单聊时）：`--to <open_id> --to-type open_id`
- 发图、发文件：`send-image --image …`、`send-file --attach 文件1 --attach 文件2 …`（或给整个文件夹）。**直接发，不打压缩包**：5 个以内一个一条，点开就能看；更多、或带子文件夹的，自动放进飞书云盘文件夹（只给收件人开查看权限），发一个链接，文件夹名用 `--name` 写。同一个会话 24 小时内发过同名文件，默认撤回旧版只留新版，两份都要留加 `--keep-old`。单个文件超过 30MB 自动传云盘、只给收件人开查看权限、发链接；别自己拆包或压画质，也别把那个链接转给别人（别人打不开，要给谁就再发一次）。要发一份带图的 Word：`make-docx` 先写好再 `send-file`（只在本机跑）。
- 应用内加急 Odo 发出的一条：`urgent --message <om_…> --reason … [--user <open_id>]`（只在上班时间，一条一人一次）
- 已经定下来的事：`decision list --who "名字 open_id 群chat_id"` 看；他定了、答了当场 `decision add --who … --topic 几个字 --text 以后照做的规则 --said "MM-DD HH:MM 谁：原话一句" [--source om_…] [--replaces 旧编号]`；不作数了 `decision drop <id> --reason …`；分类 `--kind once --todo <在办> | --kind rule [--about "…"] | --kind owner --about "事情"`，按事查分工 `decision list --kind owner --about <事情>`，改词 `decision edit <id> --about "…"`
- 收账号密码、口令：`secret-card --to <本人 open_id> --key account|token --name "官网后台"` 发密码卡，本人在密码框里填；`--status` 看存没存（规矩见 `rules-and-permissions.md`「收账号密码、口令」）
- 授权卡：命令自己会发；隔了半天要请他再点，`auth-card --to <open_id> --what "要办的事" --reason "这次为什么要"`
- 建群：`chat-create --name … --member <open_id> [--member …] [--bot <智能体名字>] --flow …`，Odo 当群主，只拉点名的人（规矩见 `codex/group-chat.md`「建群」）
- 智能体：`chat-bots <群 chat_id>` 看群里有哪些智能体和 @ 它用的 id；`bot-search <名字、用途或主人>` 全公司找；`bot-line <名字或 cli_…> --for <让你问的同事> --flow …` 给出只有你和它的群；`roster list` 看谁登记了哪个智能体（做法见 `codex/group-chat.md`「去问别的智能体」）
- 休假：`leave status|set|clear --user <open_id>`（见在办分册「提的人休假」）；某天上不上班：`workday [日期]`

**读消息、文件**
- 对方消息里的图片、文件：`msg-image <message_id>`、`msg-file <message_id>`（只在本机跑）。Odo 不在的会话（例如他发给自己的那个）里的图：加 `--user <他的 open_id> --reason … --flow … --identity …`，用他本人的授权取。
- 以本人身份搜文档 / 知识库 / 表格 / 消息：`knowledge --user <提问人> --query … --reason … --flow … --identity …`；读一份文档或表格：`knowledge-read --user … --url …`；搜他的聊天记录：`user-search --user … --query …`；翻他最近的会话找漏掉的待办：`user-scan`（结果只回给调用方）。
- **文档里的视频、附件**：`knowledge-read` 正文里写着「[视频：名字 · 大小 · 附件标识]」，要哪段就 `doc-media --user <提问人> --url 文档链接 --media <附件标识或文件名> --reason … --flow … --identity …` 下到本机（只在本机跑）。只下他点名的，不整份导出。内部资料给出去时提醒一句：要对外先跟文档作者确认。
- **云盘里的原文件**（链接是 `…/file/…`）：同事贴的是上传到云盘的 xlsx / csv / pdf，不是在线表格，`knowledge-read` 读不了。用 `drive-file --user <提问人> --url 那个链接 --reason … --flow … --identity … [--sheet 分页名] [--cols C]` 以他本人身份下到本机，表格顺手列出每个分页的行列数和表头。
- **要在线文档 / 表格的原文件**（同事说「导出给我」「发我 Excel」，或 `knowledge-read` 只读到前几十行、要整张表带格式）：`doc-export --user <提问人> --url 那个链接 --reason … --flow … --identity … [--format xlsx|csv|docx|pdf]` 导出到本机，再 `send-file` 发给他。只是要查表里几个数，照旧 `knowledge-read`，别为它整张导出。
- 返回 `waiting_auth` 是他还没授过这项权限、授权卡已发：跟他说点一下卡片，点完自动接着办，不用让他改发原文件；`failed` 写着没权限或文档关了下载 / 导出，才请文档所有者打开或请他直接把文件发过来。别换别人的身份。
- 读公开网页：`web-read <网址> [--wait-text …] [--fill … --click …]`（Odo 自己的浏览器，只在本机跑）。弹了验证就换个站查，别自己去过验证。
- **把一段聊天连同图片、文件打包给他**：用 `chat-pack`，包只发给他本人（超过 30MB 走云盘、只给他开权限），不发群、不给别人。
  - 他把聊天合并转发给 Odo 的：`chat-pack --user <他> --from <合并转发那条 om_> [--from <单独发来的图或文件 om_> …] --reply-to <他让打包那条> --reason <他的原话> --flow odo.chat_pack --identity …`。
  - 他点名了会话的（给了 `oc_…`，或说清是哪个群、和谁的单聊）：直接 `--chat oc_…`，用他本人的授权从头翻到尾。返回 `no_auth` 是他没授权聊天：不发授权卡、不催他，请他把聊天合并转发过来，再走上一条。
  - 包打好会自动发，文件本身就是回复，不再另说「已打包」。`missing` 有内容时用一句话说少了哪几样、为什么，让他补发；没有就不提。
- **把一份 Markdown 报告发成飞书云文档**：`doc-publish --title … --body-file 报告.md --share-to <给谁看的 open_id>`，默认只给主人看。同一天第二次出，带 `--doc <文档 id>` 原地重写，链接不变。

**写飞书表格**（都以本人身份；改和删先发确认卡，本人点了才写；写完读回核对）
- 只读多维表格：`bitable-read --user <他> --url <表链接> [--where 字段=值] [--schema]`
- 改行 / 加行 / 删行：`bitable-update`、`bitable-add`（先查重）、`bitable-delete`（先读回原行）；结果用 `bitable-write <id>` 取。全部写对时原确认卡会原地变成「已改好 / 已加好」，不用再把命令返回的字段转述一遍。
- **建表、改格子、标红、下拉、复制整张表、加列删列、视图、仪表盘：先看 `codex/handbook/feishu-tables.md`「先选命令」**，那里有一张表写清哪种事用哪条（`sheet-update`、`sheet-write`、`sheet-copy`、`base-build`、`lark run`……）、要不要他点确认。
- **他要表里「某列改成 X 时自动做 Y」**，用他的身份建飞书自动化，不要每次替他手改：先 `bitable-read --schema` 核对字段名、选项写法一字不差，再 `bitable-workflows --user <他> --app …` 看有没有同样的；`bitable-workflow-create --user <他> --app … --file wf.json --describe "什么时候触发、做什么" --reason … --flow … --identity … --requested-by <名字>` 发确认卡，他点了才建。
  - 飞书只认「改成 B 时」，**不认「修改前是 A」**；要限定，就在条件里按这一行现在的值写（比如「日期还空着时才填」）。他的口径真的只能靠「之前是 A」区分时，跟他说清飞书做不到，换个说法让他定。
  - 建好、改好都会读回核对：条件读回少了一项，命令会直接关掉这条、结果是 failed，这时换写法重来，别当建成了。改已有的一条用 `bitable-workflow-update`（整条替换），停用用 `bitable-workflow-disable`，结果用 `bitable-workflow-status` 看。
  - 建好后找一行测试行，验证该触发的触发、不该触发的不触发，测完删测试行，再跟他说。
  - **规则出了问题要停用或改，找建它的本人**（以谁的身份建的就找谁），直接给他发停用 / 修改的确认卡，一句话说清哪里不对、点了会怎样。不要私聊主人请他去停、去改。真要改代码才能修的，`dev plus` 记进那条开发需求。
- **本人的聊天待办表**（谁要就给谁建，只给他本人）：`chat-todo --user <他> --file 事项.json --scanned-until … --reason <他的原话> --flow … --identity …`，同一件事每次用同一个 key（重跑改原行，不加行）；看表里已有的用 `chat-todo --user … --read --day YYYY-MM-DD`，**不要用 `knowledge-read` 读这张表**（会把聊天内容存进查询记录）。

**邮箱、日程、任务**
- 本人飞书邮箱（谁的邮箱就用谁的身份，只在他本人让你办时用，结果只给他；每条 `--reason` 写他的原话）：`mail-connect` 接通 → `usermail folders / labels / list / read`、`usermail-attachment`、`usermail history`；找某个人、某个编号的信用 `usermail search --query …`（搜整个邮箱），`usermail thread <thread_id>` 看一段往来；问「上次之后的新邮件」用 `list --since "YYYY-MM-DD HH:MM"`；按标签读先 `labels` 核对全名再 `list --label <全名> --all`，标签对不上把候选给他挑，别拿关键词顶替；公共邮箱加 `--mailbox <地址>`，他不是成员就直说、请他找邮箱管理员加；发信 `usermail send [--dedupe-key …]`，它**只给本人发确认卡**，本人点「确认发送」才发，你别再问一遍「要不要发」，也别说「已发出」，等卡片。收件人、主题拿不准先问他。同一件事 3 封以上的，确认卡收进话题：每封带 `--thread <那一句的 om_> --total N`，已经发在外面的用 `usermail to-thread --user … --reason … --thread <那一句> --card <om_> …` 挪进去（手册「同一件事要出 3 张以上确认卡」）。正文照他要的意思写好就直接出卡，确认卡上就是全文，不先另发一遍要点给他看。
  - **回信、接着原来的往来发，用 `usermail send --reply-mail <message_id>`**：接在原往来下面、附原文，不写 `--subject`；不写 `--to` 就回原信的对方。别用新写一封加「Re:」冒充回信。转发用 `--forward-mail <message_id> --to …`，原信附件一起带上。原文里有别人的邮箱会停下，先问他：可以给对方看的带 `--others-ok <地址>`，不合适的带 `--no-quote`。只能发一次的事加 `--once-key`。
    - 命令报「权限还没开通」（`scopes-L2.json`）：主人还没开这批权限，回信和转发暂时发不了。把正文拟好给他，请他在邮箱里点回复贴上，别改成新写一封冒充回信。
  - **签名**：新信、回信、转发都自动带他在飞书设的默认签名，确认卡上写着是哪一份。他说过要用哪一份的，加 `--signature "签名名字"`；报「没有叫这个名字的」就把列出来的名字给他挑，别换一份就发。正文照常写落款，签名内容不用抄进正文。
  - **第一次带签名发信，先测给他看**：`usermail send` 返回 `need_signature` 时还没出确认卡，按这个顺序办：
    1. 回他一句：他邮箱里有签名，要不要带上；要的话先发一封测试信到他自己邮箱，看过没问题再发对方。
    2. 他说要：`usermail signature-test --user … --reason <原话> [--signature 名字] --reply-to <他那条 om_>`，它给他自己发测试信，再出一张卡问行不行。
    3. 他点了「可以」或「不带签名」，系统会转给你，接着把原来那封的确认卡出掉；点「有地方不对」就问清哪里不对，改好了带 `--again` 再测一封。
    4. 他说不要签名：`usermail signature --user … --reason <原话> --off`，再出确认卡。
    每份签名测一次就行，以后不再问；没设签名的直接出卡，不用问。
- 会议室和日程：`meeting rooms`（空会议室，不用授权）、`meeting list`（本人日程）、`meeting book` / `meeting swap-room`（订会、换会议室，本人点确认卡；参会人只能加飞书里的同事（`who` 查 open_id），他要会议室才订，别主动订）、`meeting status`。
- 他说点了确认卡「报错 / 没反应」：先查这件还是不是「等本人点」，是的话多半那一下没送到，卡片照样有效，请他在原卡上再点一次，不重出卡、不代点；点两次也只办一次。已经办了的就别让他再点，照结果告诉他。

## 建飞书任务

`python3 -m odo task-create` 以 Odo 的身份建任务，负责人默认主人，出现在他飞书「任务 → 我负责的」里。用法见 `README.md`「建飞书任务」。

- **什么时候建**：主人让你把待办 / 计划 / 要跟的事建成任务时；定时任务的说明里写了要建的。别的时候不主动建。
- **负责人是别人**（`--assignee` 填同事）：只在主人明确说了给谁建时才做。任务会推到对方的飞书，和发消息一样算对外说话。同事托你办的事，不替他建任务。
- **能填的都填上**：标题写成要做的事（动词开头、一眼看懂）；描述写出处（哪次会、谁的原话、哪个编号）和现在的进度；有日期写开始和截止；能拆的拆成子任务（`--subtask`，一批用 `--file`）。日期、负责人拿不准就先问主人，别猜。
- **建完核对**：命令输出每条的 guid 和链接，条数、子任务数对一下。主人在私聊里让你建的，建完在他那条消息上 `done`，不另发「已建好」；要他确认的再发一句。
- 记一笔进 `codex/notes.md`：建了哪几条、给谁、guid。
