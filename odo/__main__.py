"""命令行：

    python3 -m odo serve [--port 8765] [--open]      本机查看页面
    python3 -m odo sync [--full]                     同步所有已知会话
    python3 -m odo add-chat oc_xxx                   手动登记一个会话并同步
    python3 -m odo send-card --to oc_xxx --title 标题 --identity 身份 --flow 流程 [--body 正文 | --body-file f.md]
    python3 -m odo send-note --to oc_xxx --text 内容 --flow 流程 [--text-file f.md] [--footnote 替谁问]   日常消息（默认普通消息；带颜色 / --footnote 才发卡片）
                             [--reply-to om_… --in-thread]   只回在那条的话题里
                             [--update om_旧的 …]            同一件事有变化：把前面几条换成这一条写全的新版
                             [--later-min N]                 过 N 分钟再发
    python3 -m odo send-text --to oc_xxx --text 内容 --flow 流程 [--identity 身份]   纯文字（显示不出颜色和加粗）
    python3 -m odo send-image --to oc_xxx --image 图.png --flow 流程 [--reply-to om_…]   发一张图
    python3 -m odo send-file --to oc_xxx --attach 报告.html --flow 流程 [--name 显示的文件名]   发一个文件（HTML、PDF、表格……）
    python3 -m odo send-raw  --to oc_xxx --msg-type interactive --content-file card.json --flow 流程 [--identity 身份]
    python3 -m odo send-choice --to oc_xxx --title 问题 --identity 身份 --flow 流程 --option "选项1 :: 选了会怎样" --option "选项2 :: …" [--recommend 1] [--body 正文]
    python3 -m odo thinking start om_xxx [--timeout 300]   在对方消息上挂 Typing（处理中）
    python3 -m odo thinking stop om_xxx                    撤掉；发送命令带 --reply-to om_xxx 会自动撤
    python3 -m odo react om_xxx [LAUGH]                    回一个情绪表情（不写表情就按消息内容判断）
    python3 -m odo ack om_xxx [--emoji OK]                 对方答完了、不用再问他：回 OK 表情收尾、撤 Typing，不回文字
    python3 -m odo done om_xxx                             对方让办的事办完了：在他那条上回 DONE、撤 Typing，不回文字
    python3 -m odo edit-note om_xxx --text 新内容 --flow 流程 [--footnote 替谁回]   把已发的一条改成新内容
    python3 -m odo recall om_xxx --flow 流程 [--reason 为什么]   撤回自己发的一条（本地原文保留）
    python3 -m odo msg-info om_xxx [--contains 文字]       一条消息是谁发的、在哪个会话、自己发的有没有人读过（只读）
    python3 -m odo choice om_xxx [--wait 3600] [--receipt]  取选择卡片的结果或核验回执
    python3 -m odo confirm-all --user ou_xxx --said om_… [--thread om_… | --card om_…]   他一句话把一批确认卡都确认了
    python3 -m odo who 名字 [--for ou_指路的人]            按名字找同事：open_id、单聊、部门、上级
    python3 -m odo chat-create --name 群名 --member ou_a --member ou_b [--bot 智能体] --flow 流程   建群
    python3 -m odo chat-rename oc_xxx --name 新群名 --flow 流程   改群名；chat-avatar 换群头像
    python3 -m odo chat-bots oc_xxx                        群里有哪些智能体
    python3 -m odo bot-search 名字或用途                   找全公司的智能体；bot-line 单独跟一个智能体说话
    python3 -m odo roster list|set|asking|drop …           智能体名单；roster-post 把名单卡发到群里
    python3 -m odo user-search --user ou_xxx --query 关键词 --reason 为什么查 --flow 流程 --identity 身份 [--start 2026-11-01 --end ...]
    python3 -m odo query 12 [--wait 1800]               取查询结果
    python3 -m odo user-scan --user ou_xxx --hours 24 --reason 为什么翻 --flow 流程 --identity 身份   # 翻他最近的会话找待办
    python3 -m odo knowledge --user ou_xxx --query 关键词 [--query 另一个词] --reason 为什么找 --flow 流程 --identity 身份 [--exclude om_提问]
                                                        以提问人身份搜文档 / 知识库 / 表格 / 消息（仿飞书「相关知识」）
    python3 -m odo drive-file --user ou_xxx --url 云盘文件链接(…/file/…) --reason 为什么 --flow 流程 --identity 身份 [--sheet 分页] [--cols C]   以本人身份下载云盘原文件，表格顺手列分页和表头
    python3 -m odo doc-export --user ou_xxx --url 在线文档/表格/多维表/知识库链接 --reason 为什么 --flow 流程 --identity 身份 [--format xlsx|csv|docx|pdf]   以本人身份导出原文件下到本机
    python3 -m odo doc-media --user ou_xxx --url 文档链接 --media 附件token或文件名 --reason 为什么 --flow 流程 --identity 身份   把文档里的视频 / 附件下到本机
    python3 -m odo knowledge-read --user ou_xxx (--url 飞书链接 [--title 知识库表名] | --type doc|sheet --token T [--sheet S]) [--keyword 词]
                                  --reason … --flow … --identity …      以提问人身份读一份文档或表格
    python3 -m odo query-result 12 --conclusion-file c.md   把结论发给本人（原始消息折叠在「依据」里）
    python3 -m odo bitable-read --url 表链接 [--where 字段=值] [--schema]   以本人身份只读查多维表格
    python3 -m odo bitable-update --file updates.json --app bascn… --table tbl… --reason 为什么改 --flow 流程 --identity 身份
    python3 -m odo bitable-add --file rows.json --unique 名称,邮箱 --user ou_… --app bascn… --table tbl… --reason 为什么加 --flow 流程 --identity 身份
                                  [--user ou_xxx] [--table-name 表名] [--notice 联动提示] [--settle 5]
    python3 -m odo bitable-split --field 分类 --record recA [--record recB] --user ou_… --app bascn… --table tbl… --reason 为什么拆 --flow 流程 --identity 身份 [--dry-run]
                                  一格里几个选项拆成几行，其他列照原行复制
    python3 -m odo bitable-write 3 [--wait 3600]        取写入结果
    python3 -m odo sheet-fill --user ou_xxx --spreadsheet … --sheet … --key-column … --column … --file rows.json   以本人身份往电子表格空格子里填
    python3 -m odo leave status|set|clear --user ou_…   提的人在不在休假（odo/leave.py）
    python3 -m odo urgent --message om_… --reason 为什么 [--user ou_…]   应用内加急自己发的消息（只在上班时间、一条一人一次）
    python3 -m odo secret-card --to ou_xxx --key account --name "官网后台"   发密码卡，本人在密码框里填，加密存、不进聊天（--status 只看存没存）
    python3 -m odo auth-card --to ou_xxx --what 往多维表格里加行 --reason 为什么要   请本人点飞书授权：没点的旧卡重发一张新的，半天内刚发的不重发
    python3 -m odo mail-connect --user ou_xxx --reason 为什么接 --flow 流程 --identity 身份 [--name 名字]   接通本人的飞书邮箱（授权 + 核对是本人）
    python3 -m odo usermail folders|labels|list|read|search|thread|send --user ou_xxx --reason 为什么 …   以本人身份看他的飞书邮箱；send 只发确认卡片，本人点确认才发
    python3 -m odo usermail-attachment --user ou_xxx --reason 为什么 <message_id> <attachment_id>   本人邮件的附件下到本机、抽文字
    python3 -m odo meeting rooms|list|swap-room|add-rooms|book|book-many|status …   查空会议室、看本人日程、订会议、换会议室、给已有的会加会议室（先发确认卡片，本人点了才动）
    python3 -m odo msg-image <message_id>   把这条消息里的图片下载到本机，打印路径（自己打开看）
    python3 -m odo msg-file <message_id>    把这条消息里的文件下载到本机，打印路径
    python3 -m odo web-read <网址> [--wait-text 文字]   用机器人自己的 Chrome 读公开网页（弹验证请主人过）
    python3 -m odo chat-todo --user ou_xxx --file rows.json [--scanned-until …]   以本人身份维护他的聊天待办表（一天一页、没完结红字）
    python3 -m odo task-create --summary 标题 --flow 流程 [--due 2026-12-01] [--start …] [--description …] [--subtask 子任务 …]
                               [--assignee ou_xxx] [--follower ou_xxx] [--tasklist guid] | --file tasks.json
                                                        以机器人身份建飞书任务，负责人默认主人（出现在他的「我负责的」）
    python3 -m odo todo add|note|ctx|card|park|reopen|done|drop|show|list|due …   在办事项（odo/todos.py）；急件用 --urgent（odo/rush.py）
    python3 -m odo handoff --to ou_xxx --to-name 名字 --title 要告诉他什么 --text 事实或草稿   开发会话要对同事说的话交给代回来发
    python3 -m odo dev add|plus|doer|card|claim|deployed|done|drop|list|show …   开发需求（odo/devreq.py）
    python3 -m odo takeover set|clear|list [oc_xxx] --note 为什么   私聊长期由别的会话接管（set / clear 要主人点确认卡）
    python3 -m odo think --to oc_xxx --need … --block … --unasked … --say …   发之前先想（odo/think.py）
    python3 -m odo tone-check [--case 场景] [--save]     语气回归
    python3 -m odo pending [--window-min 180]           待回的私聊（JSON，本机 codex-reply 拿它挑活）
    python3 -m odo codex-reply [--once] [--dry-run]     本机常驻：待回的私聊交给 Codex 回（不转发到服务端）
    python3 -m odo codex-reply --restart                改了代码后重启代回：等正在跑的轮次跑完再退，命令马上返回
    python3 -m odo doctor [--fix] [--send-test]         装配体检

任意目录都能用 python3 -m odo ...（user site-packages 里有 odo.pth 指向本目录）
--to 默认是 chat_id，发给人用 --to-type open_id / union_id / email。
body-file 里单独一行 "---" 是分隔线。
"""
import argparse
import json
import sys

from . import choices, knowledge, reactions, semantic, send, store, sync, userauth, userbitable
from .feishu import FeishuError
from . import identity



def _body(args, text=None):
    if text is not None:
        pass
    elif args.body_file:
        text = sys.stdin.read() if args.body_file == "-" else open(args.body_file, encoding="utf-8").read()
    else:
        text = args.body or ""
    parts, cur = [], []
    for line in text.splitlines():
        if line.strip() == "---":
            parts.append("\n".join(cur))
            parts.append("---")
            cur = []
        else:
            cur.append(line)
    parts.append("\n".join(cur))
    return [p.strip("\n") for p in parts if p.strip()]


def _brief_write(r):
    """命令行输出不带每行写之前的整行快照，太长。"""
    if r and r.get("plan"):
        r = dict(r, plan={k: v for k, v in r["plan"].items() if k != "field_types"})
        r["plan"]["rows"] = [{k: v for k, v in x.items() if k != "snapshot"} for x in r["plan"]["rows"]]
    return r


def _mood(a):
    return "" if a.mood == "none" else a.mood


DRY_BLOCKED = {"roster-post", "send-card", "send-note", "send-text", "send-raw", "send-image", "send-file", "send-choice", "edit-note", "recall", "ack", "done",
               "react", "bitable-update", "bitable-add", "bitable-delete", "bitable-split", "bitable-workflow-create", "bitable-workflow-update", "bitable-workflow-disable", "sheet-write", "sheet-copy", "base-build", "sheet-update", "doc-publish", "user-search", "query-result", "task-create", "secret-card", "urgent", "chat-create", "bot-line", "chat-avatar"}


SPOKEN = ("send-note", "send-text", "send-card", "send-choice", "send-raw", "edit-note")


def _spoken(a):
    """要说的话先把「吗？」「嘛？」换成「不～」「了没～」（style.ma），放在所有检查前面：查重、比对看到的就是实际发出去的字。
    从文件、标准输入来的在这里读出来，后面当成直接给的。写表确认卡的 --notice 也是机器人说的，一起换。"""
    from . import style
    if getattr(a, "notice", None):
        a.notice = style.ma(a.notice)
    if a.cmd not in SPOKEN:
        return a

    def read(path):
        return sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    for k in ("text", "body"):
        path = getattr(a, f"{k}_file", None)
        if path:
            setattr(a, k, read(path))
            setattr(a, f"{k}_file", None)
        said = getattr(a, k, None)
        if said is not None and send.is_empty(said) and (path or a.cmd != "send-choice"):   # 选项卡可以不写正文
            _die(f"{'没改' if a.cmd == 'edit-note' else '没发'}：正文是空的（--{k}{'-file' if path else ''}）")
    for k in ("text", "body", "title", "footnote"):
        if getattr(a, k, None):
            setattr(a, k, style.ma(getattr(a, k)))
    if getattr(a, "option", None):
        a.option = [style.ma(x) for x in a.option]
    return a


def _spoken_raw(raw):
    """send-raw、edit-note --card-file 给的整段 JSON：只换给人看的字"""
    from . import style
    return json.dumps(style.ma_card(json.loads(raw)), ensure_ascii=False)


def _style_gate(a, text, chat=None):
    """发给同事的消息先过说话检查（codex/wording.md）和语义层检查（odo/semantic.py）；加了 --style-ok 的不查。
    发给主人本人的只提醒一次、不硬拦（shortreply.owner_gate），系统提醒、定时任务的汇报、卡片不看。
    说话检查（style.check）所有会话都查（主人 12-01：Claude 开发会话在群里发了一条冒号后一行一行列的，
    「格式有点奇怪」——对同事来说都是 Odo 在说话）；语义层要思考卡，只查 Codex。
    人在终端里手动发、CRM 后端这类分不清是谁的不查。edit-note 改自己那条不比。"""
    import os
    from . import callname, owner, semantic, style, think
    who = owner.current()
    if getattr(a, "style_ok", False) or not who or not text:
        return
    me = {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}
    to = chat or getattr(a, "to", None)
    if to in me:
        from . import shortreply
        shortreply.owner_gate(a, text)
        return
    problems = style.check(text, intent=getattr(a, "intent", None))
    # 「替谁问」那行小字也算
    named = callname.problem("\n".join(x for x in (text, getattr(a, "footnote", None), getattr(a, "identity", None)) if x))
    if named:
        problems.append(named)
    if who == "codex":
        card = think.latest(to) if to else None
        problems += semantic.validate_send(
            text,
            intent=getattr(a, "intent", None),
            flow=getattr(a, "flow", None),
            to=to,
            think_card=card,
            footnote=getattr(a, "footnote", None),
            confirmed_by=getattr(a, "confirmed_by", None),
        )
    if getattr(a, "cmd", None) == "edit-note" and getattr(a, "message_id", None):
        # 对方没读过原来那条，改完开头却对着旧话说，他看不懂改了什么
        rel = style.edit_relative(text)
        if rel and not send.read_by_anyone(a.message_id):
            problems.append(f"开头「{rel}」是对着原来那条说的：对方还没读过原消息，改完他是第一次看到，"
                            "直接写现在的事（这件事怎么办、要他答什么），别提改了什么")
        echo = send.find_echo(a.message_id, text)
        if echo:
            old = " ".join(style._plain(echo["text"]).split())
            problems.append(f"改完跟这段对话里还在的另一条（{echo['message_id']}）几乎一样：「{old[:60]}」，他会看到同样的话来两遍。"
                            "要求那条已经写了，这条只写一句短的：点出是哪件事、这回要他做什么（例如「这件记得今天办哈，看到回我个收到就好」）")
    if to and getattr(a, "cmd", None) != "edit-note":
        same = style.samey(text, send.recent_texts(to))
        if same:
            problems.append(same)
        dl = style.deadline_repeat(text, send.recent_texts(to, limit=30, days=style.DEADLINE_DAYS))
        if dl:
            problems.append(dl)
        else:
            urg = style.urgency_repeat(text, send.recent_texts(to, limit=20, days=style.URGENCY_DAYS))
            if urg:
                problems.append(urg)
        lately = send.recent_texts(to, limit=style.STOCK_CHAT, days=1)
        stock = style.sorry_repeat(text, lately) or style.stock_repeat(text, lately, send.recent_texts_all())
        if stock:
            problems.append(stock)
        if style.laughs(text):
            laugh = style.laugh_repeat(text, send.recent_texts(to, limit=style.LAUGH_CHAT, days=style.LAUGH_DAYS),
                                       send.last_laughs(style.LAUGH_LAST, style.LAUGH_LAST_DAYS))
            if laugh:
                problems.append(laugh)
        if style.praise_lines(text):
            praise = style.praise_repeat(text, send.last_praise(style.PRAISE_LAST, style.PRAISE_DAYS))
            if praise:
                problems.append(praise)
        peer = send.peer_names(to)   # 群聊是空的：群里几个人轮着问，不查连环提问
        asking = peer and style.ask_streak(text, send.recent_texts(to, limit=style.ASK_STREAK - 1, days=style.ASK_GAP_DAYS))
        if asking:
            problems.append(asking)
        called = style.name_opening(text, peer)
        if called and send.recent_texts(to, limit=1, days=style.NAME_GAP_DAYS):
            problems.append(f"开头又叫了「{called}」：这段对话正聊着，不用叫名字，直接说事（隔了半天第一次找他才叫一次）")
    if problems:
        print(style.message(problems), file=sys.stderr)
        sys.exit(5)


SELF_FIX_SOON = 2 * 3600   # 秒：回自己没读的那条，这么久以内不管说什么都算叠消息（同一件事别隔两小时再问，手册）


def _choice_gate(a, raw, options):
    """选择卡发之前查好不好选（style.check_choice）。给主人本人的也查：没看懂的卡谁收到都难选。
    报名卡（--multi）、系统仓库的固定模板、加了 --style-ok 的、分不清是谁的不查"""
    from . import owner, style
    if getattr(a, "style_ok", False) or a.multi or not owner.current() or (a.flow or "").startswith(style.CHOICE_FIXED):
        return
    problems = style.check_choice(a.title, raw, options, a.recommend)
    if problems:
        print(style.choice_message(problems), file=sys.stderr)
        sys.exit(5)


def _self_fix_gate(a, text):
    """回自己发的、对方还没读也没回的那条做更正 / 收回 / 补一句，改成编辑或撤回原消息（防几分钟里给同一个人叠好几条）。
    标了 --intent correction 或开头对着旧话说（「刚才…」「更正」）的，在能改的期限内都拦；别的只拦两小时内的。
    给主人本人的、分不清是谁的不查；--style-ok 不放行这道（编辑或撤回总能办到，办不到的 send.self_correction 已放行）。"""
    import os
    from . import owner, style
    to, reply_to = getattr(a, "to", None), getattr(a, "reply_to", None)
    if not owner.current() or not to or not reply_to:
        return
    if to in {os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}:
        return
    fixing = getattr(a, "intent", None) == "correction" or bool(style.edit_relative(text or ""))
    hit = send.self_correction(to, reply_to, window=None if fixing else SELF_FIX_SOON)
    if hit:
        print(send._self_correction_message(hit), file=sys.stderr)
        sys.exit(5)


def _card_gate(a, card, chat=None):
    """会话自己拼的卡片发给同事前查一下（style.check_card，所有会话都查，主人 12-01）；给主人本人的、加了 --style-ok 的、分不清是谁的不查"""
    import os
    from . import owner, style
    if not owner.current() or getattr(a, "style_ok", False):
        return
    if (chat or getattr(a, "to", None)) in ({os.environ.get("FEISHU_OWNER_CHAT_ID"), os.environ.get("FEISHU_OWNER_OPEN_ID")} - {None, ""}):
        return
    problems = style.check_card(card)
    if problems:
        print(style.message(problems), file=sys.stderr)
        sys.exit(5)


def _handover_args(p):
    """dev deployed / done 交给 Codex 的话（devreq.handover）：有提的人、又不带 --told 就必填"""
    p.add_argument("--answer", help="提的人那件事的结论：以他最后一次说的为准，直接答他问的，带上查到的数据；Codex 照这个答他，不再重新查")
    p.add_argument("--cut", help="需求里哪些没做（范围缩小过的都写）；全做了写「无」")
    p.add_argument("--pending", help="还等谁定的、还没核实的，以及他问起怎么答；没有写「无」")


def build_parser():
    """命令行的全部命令和参数（cheatsheet.py 也拿它生成用法速查）"""
    p = argparse.ArgumentParser(prog="odo")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--open", action="store_true")
    s.add_argument("--no-ws", action="store_true", help="不启动长连接")
    s.add_argument("--mirror", action="store_true", help="镜像模式：只同步和查看，不开长连接、不做任何对外动作（搬到服务端的并行期用）")

    s = sub.add_parser("sync")
    s.add_argument("--full", action="store_true")

    s = sub.add_parser("add-chat")
    s.add_argument("chat_id")

    def common(sp):
        sp.add_argument("--to", required=True)
        sp.add_argument("--to-type", default="chat_id", choices=send.ID_TYPES)
        sp.add_argument("--flow", required=True, help="由哪个流程发的，例如 crm.order_resend")
        sp.add_argument("--uuid", help="幂等键，同一 uuid 1 小时内只发一次")
        sp.add_argument("--reply-to", help="在回复哪条消息（om_…），发出后撤掉那条上的 Typing")
        sp.add_argument("--repeat", action="store_true",
                        help=f"确实要再发一遍：默认 {send.REPEAT_WINDOW // 60} 分钟内给同一个会话发过几乎一样的内容就不发")
        sp.add_argument("--mood", choices=(list(send.MOODS) + ["none"]) if send.MOODS else None,
                        help=("现在的状态，在末尾加一个尾标：" + "，".join(f"{k} {v[0]}" for k, v in send.MOODS.items())) if send.MOODS else "没配状态尾标，传了也不加")
        sp.add_argument("--intent", choices=list(semantic.INTENTS),
                        help="消息语义意图（odo/semantic.py）：记录意图并执行零误伤边界校验")
        sp.add_argument("--work", help="替人去找第三个人时写：为哪件工作（单号、项目、哪件事要用他的答复）；话里带了单号、款号的不用写，跟工作无关的不代问（odo/forwork.py）")
        sp.add_argument("--confirmed-by", help="可选：找第三方时的运营确认依据（记进思考卡）")
        sp.add_argument("--agreed", metavar="om_…", help="替要先经本人同意的同事（odo/consent.py 的名单）找别人时写同意的凭据：他点名让找或答应的那句 om_…、他点过的卡 om_…、在任务卡上点过同意的在办 id")
        sp.add_argument("--style-ok", action="store_true", help="跳过发前的说话检查（odo/style.py）")
        sp.add_argument("--separate", metavar="哪件事", help="替同一个人找他、前面那条他还没回，这条确实是另一件事时写（odo/onemessage.py）")

    def later_min(sp):
        sp.add_argument("--later-min", type=int, metavar="N",
                        help="过 N 分钟再发（上班时间内）：一件一件说的下一件、隔一阵再补的话，比如「我又找到一个问题」（主人 11-25）")

    s = sub.add_parser("send-card")
    later_min(s)
    common(s)
    s.add_argument("--title", required=True)
    s.add_argument("--identity", required=True, help="卡片底部灰字，照写配置里的签名")
    s.add_argument("--template", default="blue")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--body")
    g.add_argument("--body-file", help="markdown 文件，- 表示 stdin")

    s = sub.add_parser("send-note", help="日常消息：默认普通消息（能加粗、列表、链接）；带 <font color> 或 --footnote 时发不带标题栏的卡片")
    common(s)
    later_min(s)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", help="markdown：**粗**、*斜*、<font color='blue'>蓝</font>、<font color='red'>红</font>")
    g.add_argument("--text-file", help="markdown 文件，- 表示 stdin")
    s.add_argument("--footnote", help="末尾一行灰色小字，例如：替小禾问")
    s.add_argument("--identity", help="只记进发送记录，不显示")
    s.add_argument("--no-at", action="store_true",
                   help="群里带 --reply-to 回人时默认 @ 那条的发送人（开头「名字，」会去掉）；不想 @ 才加；回别的智能体的照样 @")
    s.add_argument("--in-thread", action="store_true",
                   help="只回在 --reply-to 那条的话题里（那条还不是话题就地开一个）；回不进去就不发，不改发到群里")
    s.add_argument("--update", action="append", metavar="OM",
                   help="同一件事有变化：把前面这几条换成 --text 这一条写全的新版，可重复。没读的原地改，读过的发新版、撤旧的（odo/onemessage.py）")
    s.add_argument("--dropped", metavar="说明", help="配 --update：旧版写过、新版故意不写的单号款号，和为什么不要了")
    s.add_argument("--with-card", metavar="OM",
                   help="话里请他点一张还没点的确认卡时，给那张卡的 message_id：说完这句把原卡原样再发一张跟在后面，点哪张都算")

    s = sub.add_parser("send-text")
    common(s)
    s.add_argument("--text", required=True)
    s.add_argument("--identity")

    s = sub.add_parser("send-raw")
    common(s)
    s.add_argument("--msg-type", required=True)
    s.add_argument("--content-file", required=True, help="消息 content 的 JSON 文件，- 表示 stdin")
    s.add_argument("--identity")

    s = sub.add_parser("roster-post", help="发智能体名单卡，再引用它用普通文字 @ 群里所有智能体（odo/agentroster.py）；名单变了卡片自动更新")
    common(s)
    s.add_argument("--text", help="@ 大家那段话，不写就按名单自动拼")
    s.add_argument("--title", help=argparse.SUPPRESS)

    s = sub.add_parser("roster", help="智能体名单：谁忙的时候先问他的哪个智能体；本人确认了记一位，发出去的名单卡自动更新（odo/agentroster.py）")
    rs = s.add_subparsers(dest="roster_cmd", required=True)
    rs.add_parser("list", help="名单现在什么样")
    t = rs.add_parser("set", help="本人确认了主要用哪个智能体")
    t.add_argument("name", help="名字或 open_id")
    t.add_argument("--bot", required=True, help="智能体叫什么")
    t.add_argument("--kind", required=True, help="管哪一块，6 个字以内，例如 财务")
    t.add_argument("--ask", required=True, help="找它问什么，一句")
    t.add_argument("--reach", help="怎么找到它：在哪个群 @、让不让别的应用拉进群；不写就留着原来的")
    t = rs.add_parser("asking", help="问了还没回的")
    t.add_argument("name", nargs="+")
    t = rs.add_parser("drop", help="本人说没有常用的、不想让找：从卡上去掉")
    t.add_argument("name", nargs="+")

    s = sub.add_parser("send-image", help="发一张图片（本机文件；msg-image 下下来的图也能转发）")
    common(s)
    s.add_argument("--image", required=True, help="图片文件路径")

    s = sub.add_parser("send-file", help="发一个文件（HTML 报告、PDF、表格……）")
    common(s)
    s.add_argument("--attach", help="文件路径，可重复，也可以给整个文件夹：5 个以内一个一条，更多或带子文件夹的放进飞书云盘文件夹、发一个链接，不用打压缩包（multifile.py）；"
                   "单个超过 30MB 自动传 Odo 云盘、只给收件人开查看权限，发链接")
    s.add_argument("--zip-asked", help="对方自己开口要压缩包的那条消息（om_…）；代回的轮次不带它发不了压缩包")
    s.add_argument("--drive-token", help=argparse.SUPPRESS)  # 大文件在本机传完云盘后自动带上（bigfile.py）
    s.add_argument("--drive-size", help=argparse.SUPPRESS)
    s.add_argument("--drive-type", choices=("file", "folder"), help=argparse.SUPPRESS)
    s.add_argument("--drive-count", help=argparse.SUPPRESS)
    s.add_argument("--name", help="对方看到的文件名，默认用原文件名")
    s.add_argument("--attach-name", help="同 --name；经服务转发时自动补上原文件名（文件到了服务那边是临时名）")
    s.add_argument("--keep-old", action="store_true", help="同一个会话里 24 小时内发过同名文件，默认撤回旧版只留新版；两份都要留时加它")

    s = sub.add_parser("send-choice")
    common(s)
    s.add_argument("--title", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--template", default="blue")
    s.add_argument("--option", action="append", required=True, help="一个选项，可重复；「按钮 :: 选了会怎样」会把后果跟选项写在一行")
    s.add_argument("--recommend", type=int, help="建议第几个选项（从 1 数），那一行标「建议」")
    s.add_argument("--allow", action="append", help="只认这些 open_id 的点击（群里用），可重复")
    s.add_argument("--notify-url", help="选完后把结果 POST 到这个地址")
    s.add_argument("--multi", action="store_true", help="多人报名 / 表态卡：每人各点各的，按钮不消失、卡片实时列出名单")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--body")
    g.add_argument("--body-file")

    s = sub.add_parser("thinking", help="处理中表情：在对方消息上挂 / 撤 Typing")
    s.add_argument("action", choices=["start", "stop", "list"])
    s.add_argument("message_id", nargs="?")
    s.add_argument("--timeout", type=int, help="多少秒还没回复就自动撤，默认 300")
    s.add_argument("--stop-reason", default="manual", help="stop 时记的原因；orphan＝上个进程没处理完留下的，不算认领过（会重新进待回）")
    s.add_argument("--flow")
    s.add_argument("--emoji", help="处理中表情（飞书 emoji_type）；不写就按消息内容从几组里随机挑")
    s.add_argument("--kind", choices=["read", "act", "check", "think", "quick"], help="按哪一组挑处理中表情")
    s.add_argument("--silent", action="store_true", help="只认领、不挂表情（对方看不到）；之后不带它再 start 一次会补挂")

    s = sub.add_parser("react", help="在消息上回一个情绪表情（挂上不撤）")
    s.add_argument("message_id")
    s.add_argument("emoji", nargs="?", help="飞书 emoji_type，如 LAUGH / LOVE；不写就按消息内容判断")

    s = sub.add_parser("ack", help="对方答完了 Odo 的提问、不用再问他：回确认表情收尾并撤 Typing，不回文字")
    s.add_argument("message_id")
    s.add_argument("--emoji", default=None, help="飞书 emoji_type，不写则按语境挑；写了也在同组里换着用（odo/emojipick.py）")

    s = sub.add_parser("done", help="对方让办的事办完了：在他那条消息上回 DONE（或 --emoji）并撤 Typing，不回文字")
    s.add_argument("message_id")
    s.add_argument("--emoji", default=reactions.DONE_EMOJI, help="飞书 emoji_type，默认 DONE（和勾号、耶轮换；好消息可用 PARTY）")

    s = sub.add_parser("edit-note", help="把 Odo 已发出的一条日常消息改成新内容（不另发一条）")
    s.add_argument("message_id")
    s.add_argument("--style-ok", action="store_true", help="跳过发前的说话检查（odo/style.py）")
    s.add_argument("--flow", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--text-file", help="markdown 文件，- 表示 stdin")
    g.add_argument("--card-file", help="整张卡片 JSON：改带表格等的卡片（send-raw 发的那种），原样替换，不过说话检查")
    s.add_argument("--footnote")
    s.add_argument("--identity")
    s.add_argument("--mood", choices=(list(send.MOODS) + ["none"]) if send.MOODS else None)

    s = sub.add_parser("think", help="发之前先想：给这段对话写一张思考卡（odo/think.py）")
    s.add_argument("--to", required=True, help="chat_id 或 open_id")
    for name, label in (("need", "他真正要办成什么"), ("block", "下一步会卡在哪"), ("unasked", "他没问、但有依据该知道的；没有写「无」"),
                        ("say", "这次只说哪一件；其余排着还是不说")):
        s.add_argument(f"--{name}", required=True, help=label)
    s.add_argument("--intent", choices=list(semantic.INTENTS),
                   help="语义意图：result / ask_decision / ask_info / delegate / blocked / correction / group_action")
    from . import triage as _triage
    s.add_argument("--kind", choices=list(_triage.KINDS),
                   help="先定事类（odo/triage.py）：non_work / ack / query / ship / exec / coord / dev；记下后本轮下游建在办/找人/急件共享")
    s.add_argument("--work", help="可选：本轮对应的具体业务标的（单号 / 项目 / 哪件事），本轮去找第三个人时自动沿用，不用每条重传")
    s.add_argument("--confirmed-by", help="可选：替运营找陌生人/换方案时的运营确认依据")
    s.add_argument("--checked", help="要问他（ask_decision / ask_info）时必写：问之前查过哪儿（已定的事、开发需求、他之前的原话），为什么还得问")
    s.add_argument("--must-self", help="他在休假还要问他时必写：为什么非他本人不可、等不到他回来会怎样（odo/leave.py）")
    s.add_argument("--past", help="和 --must-self 一起写：翻了他以往哪几次同类的、怎么选的、为什么这次推不出来；真没碰到过就写没碰到过")

    s = sub.add_parser("review", help="Codex 发之前先过一遍：开 / 关复核，看压着的，放行（可改字）、撤掉（odo/review.py）")
    s.add_argument("action", choices=["set", "clear", "list", "due", "approve", "drop", "fetch", "escalate"])
    s.add_argument("target", nargs="?", help="oc_…（set / clear）或编号（approve / drop）")
    s.add_argument("--repeat", action="store_true", help="approve：被「别的会话已经回过」拦下的，确认没重复再放一次")
    s.add_argument("--by", default="claude")
    s.add_argument("--hours", type=float, default=72)
    s.add_argument("--note")
    s.add_argument("--text-file", help="approve 时换成改好的正文")
    s.add_argument("--reason", help="escalate：哪里拿不准")

    s = sub.add_parser("later", help="晚点发（--later-min 排着的）：列出 / 马上发 / 撤掉")
    s.add_argument("--chat", action="append", help="只看这段对话（chat_id 或 open_id）")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--send-now", type=int, metavar="ID")
    g.add_argument("--cancel", type=int, metavar="ID")

    s = sub.add_parser("run", help="每一轮 Agent 运行和它调过的命令（服务端记，runs.py）：list/show/sessions/stats 只读；sent --chat-id 查最近谁给这段对话发过、为什么发；start/end 给代回进程用；event 给守卫记拦下的")
    s.add_argument("action", nargs="?", default="list", choices=["list", "show", "sent", "unsent", "sessions", "stats", "start", "end", "event"])
    s.add_argument("--since", type=int, help="unsent：从这个时间（秒）起")
    s.add_argument("--type", help="event：guard.denied / guard.observed")
    s.add_argument("--tool")
    s.add_argument("--detail")
    s.add_argument("--args")
    s.add_argument("id", nargs="?")
    s.add_argument("--days", type=float, default=1)
    s.add_argument("--kind")
    for f in ("agent", "subject", "chat-id", "message-id", "executor", "executor-thread", "thread-name", "agent-rev", "model", "effort",
              "status", "stop-reason", "result", "final", "trigger", "outcome", "served-model", "parent-run-id", "todo-ids"):
        s.add_argument("--" + f)
    for f in ("code", "ctx-tokens", "usage-in", "usage-cached", "usage-out", "usage-reasoning", "ttft-ms", "stream-chunks",
              "requests", "shell-calls", "shell-failed"):
        s.add_argument("--" + f, type=int)
    s.add_argument("--resumed", action="store_true")

    s = sub.add_parser("codex-memory", help="Odo 办过、还没整理过的对话（加上以前和主人那边的 Codex 记忆），给记忆整理任务用")
    s.add_argument("--days", type=float, default=1, help="最近几天的（默认 1）")
    s.add_argument("--new", action="store_true", help="只要还没整理过的（不按天）")
    s.add_argument("--ack", action="store_true", help="和 --new 一起用：把这批记成整理过")

    s = sub.add_parser("workday", help="某天上不上班（北京时间，按法定节假日和调休）")
    s.add_argument("date", nargs="?", help="YYYY-MM-DD，不给就是今天")

    s = sub.add_parser("urgent", help="应用内加急 Odo 自己发的一条消息：只在上班时间、同一条对同一人只一次")
    s.add_argument("--message", required=True, help="要加急的那条 Odo 消息 om_…")
    s.add_argument("--reason", required=True, help="为什么加急（例：急单 30 分钟没回）")
    s.add_argument("--user", help="加急给谁的 open_id；单聊不填就是对方")
    s.add_argument("--flow", default="odo.urgent")

    s = sub.add_parser("leave", help="提的人在不在休假（只对自己提过的人开）：status 看，set 记他说的休假，clear 他回来了")
    ls = s.add_subparsers(dest="leave_cmd", required=True)
    for name, h in (("status", "现在在不在休假、几时回来；读不到就是不知道"), ("set", "他说了哪天休假：记下来"), ("clear", "他说回来了、或记错了：这一段不算休假")):
        t = ls.add_parser(name, help=h)
        t.add_argument("--user", required=True, help="open_id")
        if name == "set":
            t.add_argument("--start", required=True, help="2026-12-24 或 2026-12-24 14:00（北京时间）")
            t.add_argument("--end", required=True, help="最后一天，2026-12-25 或带钟点")
            t.add_argument("--source", help="他说这句的那条 om_…")

    s = sub.add_parser("chat-rename", help="改群名（Odo 要在群里；群设置只许群主 / 管理员改时，Odo 得是管理员）")
    s.add_argument("chat_id")
    s.add_argument("--name", required=True)
    s.add_argument("--flow", required=True)

    s = sub.add_parser("chat-avatar", help="换群头像（方图，飞书按圆形显示；权限要求同 chat-rename）")
    s.add_argument("chat_id")
    s.add_argument("--image", required=True, help="图片文件路径")
    s.add_argument("--flow", required=True)

    s = sub.add_parser("chat-create", help="建群：Odo 当群主，只拉 --member 点名的人（同事要拉群就直接建，不用问主人；没点名要主人进群就不拉他）；--bot 拉智能体")
    s.add_argument("--name", required=True)
    s.add_argument("--member", action="append", required=True, help="成员 open_id，可重复，至少两个；带 --bot 的至少一个")
    s.add_argument("--bot", action="append", default=[], help="智能体的名字或 cli_…，可重复，最多 5 个；重名的会列出来让你定（先用 bot-search 找）")
    s.add_argument("--flow", required=True)

    s = sub.add_parser("recall", help="撤回 Odo 自己发的一条消息（本地库原文保留，只标撤回）")
    s.add_argument("message_id")
    s.add_argument("--flow", required=True)
    s.add_argument("--reason")
    s.add_argument("--force", action="store_true", help="另一轮刚撤过它那条、撤完对方一条都看不到时也撤（整件事都不该说才用）")

    s = sub.add_parser("choice")
    s.add_argument("message_id")
    s.add_argument("--wait", type=int, default=0, help="最多等多少秒")
    s.add_argument("--receipt", action="store_true", help="核验原卡、选项和点击回调，并从飞书通讯录读取点击人的 union_id")

    s = sub.add_parser("confirm-all", help="他一句话把一批确认卡都确认了：凭他那条消息一张张办，不用他逐张点（confirmall.py）")
    s.add_argument("--user", required=True, help="说这句话的人（open_id），也是这些卡要确认的本人")
    s.add_argument("--said", help="他说都确认的那条消息 om_，要在这些卡之后；同一条再跑一次是看进度")
    s.add_argument("--thread", help="确认这条消息话题里他还没点的全部")
    s.add_argument("--card", action="append", help="不在话题里的：要确认的卡 om_，可多个")
    s.add_argument("--except", dest="skip", action="append", help="他说先不办的那张 om_，可多个")
    s.add_argument("--stop", action="store_true", help="他说停：没轮到的不办了，卡还能点")

    s = sub.add_parser("user-search")
    s.add_argument("--user", required=True, help="以谁的身份查（open_id）")
    s.add_argument("--query", default="")
    s.add_argument("--reason", required=True, help="为什么查，会写进授权卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by", help="谁要查的（open_id 或流程说明）")
    s.add_argument("--start", help="2026-11-01 或 2026-11-01 10:00")
    s.add_argument("--end")
    s.add_argument("--from", dest="from_ids", action="append", help="发送人 open_id，可重复")
    s.add_argument("--chat", dest="chat_ids", action="append", help="会话 chat_id，可重复")
    s.add_argument("--chat-type", choices=["p2p", "group"])
    s.add_argument("--limit", type=int, default=10)

    s.add_argument("--auto-send", action="store_true", help="查完直接把原文列表发给本人（默认不发：看完用 query-result 发结论）")
    s.add_argument("--no-auto-send", action="store_true", help=argparse.SUPPRESS)  # 旧写法，现在就是默认

    s = sub.add_parser("user-scan", help="以本人身份翻他最近的飞书会话（找潜在待办用，结果只回给调用方）")
    s.add_argument("--user", required=True, help="以谁的身份翻（open_id）")
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--hours", type=float, default=24, help="往回翻几小时")
    s.add_argument("--start", type=int, help="秒级时间戳，给了就不看 --hours")
    s.add_argument("--end", type=int)
    s.add_argument("--max-chats", type=int, default=30)
    s.add_argument("--per-chat", type=int, default=40)
    s.add_argument("--requested-by")
    s.add_argument("--chat", action="append", help="补查：只读这几个会话（oc_…），不先搜；配大点的 --per-chat")
    s.add_argument("--message", action="append", help="补查：按消息 ID（om_…）取原文，可重复，最多 50 条")

    s = sub.add_parser("knowledge", help="以提问人本人身份搜文档 / 知识库 / 表格 / 消息（仿飞书「相关知识」）；他没授权就用 Odo 自己的身份搜，只给标题和链接")
    s.add_argument("--user", required=True, help="提问人 open_id：授权过就用他自己的令牌，他没权限的搜不到")
    s.add_argument("--ask-auth", action="store_true", help="问过他、他说要用他的权限搜，才加：没授权就给他发授权卡")
    s.add_argument("--query", action="append", required=True, help="关键词，可重复（产品名、型号分开给）")
    s.add_argument("--reason", required=True, help="为什么找，会写进授权卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")
    s.add_argument("--limit", type=int, default=8, help="每个关键词取几篇文档")
    s.add_argument("--no-messages", action="store_true", help="只搜文档，不搜消息")
    s.add_argument("--message-limit", type=int, default=5)
    s.add_argument("--exclude", action="append", help="不要带出来的消息 om_…（一般是提问的那条），可重复")
    s.add_argument("--wait", type=int, default=0, help="要授权时最多等多少秒")

    s = sub.add_parser("secret-card", help="发密码卡：请他本人在密码框里填账号密码、接口口令，加密存，不进聊天；--status 只看存没存，--copy 主人在自己电脑上取")
    s.add_argument("--key", required=True, help="口令种类：account（账号 + 密码）、token（一串口令），或 odo/secretcard.py 里自己登记的键")
    s.add_argument("--name", help="是哪个账号，例如「官网后台」；account、token 必填")
    s.add_argument("--to", help="填口令的人，本人 open_id（ou_ 开头）")
    s.add_argument("--reply-to", help="引用回复哪条消息")
    s.add_argument("--body", help="卡片说明，不给用默认的")
    s.add_argument("--identity", default=identity.FOOT)
    s.add_argument("--status", action="store_true", help="只看存没存、谁什么时候存的，不发卡")
    s.add_argument("--copy", action="store_true", help="把存好的密码放进剪贴板，不打印；只能主人在自己电脑的终端里跑")

    s = sub.add_parser("auth-card", help="请本人点飞书授权：上一张他没点的是旧卡就重发一张新的，半天内刚发过的不重发；等授权的事不用重跑原命令，他点完自动接着办")
    s.add_argument("--to", required=True, help="本人 open_id")
    s.add_argument("--what", required=True, help="要他授权你做什么，接在「需要你授权我」后面，如：往多维表格里加行")
    s.add_argument("--reason", required=True, help="为什么要授权，写进卡片")
    s.add_argument("--identity", default=identity.FOOT)
    s.add_argument("--flow", default="odo.auth_card")
    s = sub.add_parser("mail-connect", help="接通本人的飞书邮箱：没授权发授权卡片，授权了核对是本人、读出邮箱地址（只读，不发信）")
    s.add_argument("--user", required=True, help="本人 open_id：用他自己的授权")
    s.add_argument("--reason", required=True, help="为什么接，会写进授权卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--name", help="他的名字（接通后转交 Codex 告诉他时用）")

    def _in_thread(q):
        q.add_argument("--thread", help="同一件事 3 封以上：确认卡放进这条消息的话题里（先 send-note 发的那一句，om_）")
        q.add_argument("--total", type=int, help="配 --thread：话题里一共几封，都点完了自动把那一句改成结果")
        q.add_argument("--separate", action="store_true", help="这一轮已经出了 2 张、这封确实是另一件事：照常单独出卡")
    def _to_thread(q):
        q.add_argument("--thread", required=True, help="放进哪条消息的话题里（先 send-note 发的那一句，om_）")
        q.add_argument("--card", action="append", required=True, help="要挪的确认卡 om_，可多个")
    um = sub.add_parser("usermail", help="以本人身份看他的飞书邮箱、替他发信（发信要本人点确认卡片）")
    ums = um.add_subparsers(dest="mail_cmd", required=True)
    def _um(name, help):
        q = ums.add_parser(name, help=help)
        q.add_argument("--user", required=True, help="本人 open_id：用他自己的授权")
        q.add_argument("--reason", required=True, help="为什么以他的身份看 / 发（记进 mail_access，写进授权卡片）")
        return q
    q = _um("connect", "接通（同 mail-connect）")
    q.add_argument("--flow", default="odo.mail_connect"); q.add_argument("--identity", default=identity.FOOT); q.add_argument("--name")
    q = _um("folders", "列文件夹和未读数")
    q.add_argument("--mailbox", help="他所在的公共邮箱地址（如 team@example.com）；不填是他自己的邮箱")
    q = _um("labels", "列标签（全名）和未读数")
    q.add_argument("--mailbox", help="他所在的公共邮箱地址；不填是他自己的邮箱")
    q = _um("list", "列邮件（只给摘要）")
    q.add_argument("--mailbox", help="他所在的公共邮箱地址；不填是他自己的邮箱")
    q.add_argument("--folder", help="文件夹 id，默认 INBOX；给了 --label 时不填就不限文件夹"); q.add_argument("--unread", action="store_true")
    q.add_argument("--label", help="只取带这个标签的：标签全名或 id（先用 usermail labels 核对）；只给最后一级时要唯一才认")
    q.add_argument("--all", action="store_true", help="把范围里的信取全（最多 2000 封），不受 --limit 限制")
    q.add_argument("--since", help="只要这个时间起的信，取全、不受 --limit 限制（北京时间 YYYY-MM-DD HH:MM）；问「上次之后的新邮件」用这个，别用 --all")
    q.add_argument("--limit", type=int, default=10); q.add_argument("--query", help="按主题、收发件人、摘要筛（飞书没有搜索接口，只翻最近 --scan 封）")
    q.add_argument("--scan", type=int, default=40)
    q = _um("read", "看一封邮件的正文和附件列表")
    q.add_argument("message_id"); q.add_argument("--max-chars", type=int, default=8000)
    q.add_argument("--mailbox", help="他所在的公共邮箱地址；不填是他自己的邮箱")
    q = _um("search", "搜整个邮箱：人名、邮箱地址、单号、主题（只给摘要，新的在前）")
    q.add_argument("--query", required=True); q.add_argument("--limit", type=int, default=15, help="最多 60 封")
    q = _um("thread", "看一段往来：从旧到新，每封只给自己写的部分")
    q.add_argument("thread_id", help="search / list 给的 thread_id，填某一封的 message_id 也行")
    q = _um("attachment-url", "附件下载链接（服务端上用，本机请用 usermail-attachment）")
    q.add_argument("message_id"); q.add_argument("attachment_id"); q.add_argument("--mailbox")
    q = _um("triage", "翻完公共邮箱的全部未读，按线程挑出他发过信或点名他的（只读，不改未读）")
    q.add_argument("--mailbox", required=True, help="要翻的公共邮箱，他得是成员")
    q.add_argument("--also", action="append", help="也算他本人的公共邮箱（如 me@example.com），看它的发件箱、收件人里有它算点名他")
    q.add_argument("--name", action="append", help="点名他的称呼，可多个；不填用他的飞书名字")
    q.add_argument("--folder", default="INBOX"); q.add_argument("--sent-days", type=int, default=180)
    q.add_argument("--max-unread", type=int, default=2000)
    q = _um("send", "替他发信：先给他发确认卡片，他点「确认发送」才发")
    q.add_argument("--to", action="append", help="收件人，可多个；「名字 <a@b.com>」也行；--reply-mail 不写就回原信的对方")
    q.add_argument("--cc", action="append"); q.add_argument("--bcc", action="append")
    q.add_argument("--subject", help="新写一封才要；回复、转发用原信的"); q.add_argument("--body-file", required=True, help="正文文件（纯文本；--html 时是 HTML）")
    g = q.add_mutually_exclusive_group()
    g.add_argument("--reply-mail", help="在这封原信上回复（usermail search / thread 给的 message_id）：接在原往来下面、附原文")
    g.add_argument("--forward-mail", help="转发这封原信（连它的附件），要写 --to")
    q.add_argument("--no-quote", action="store_true", help="不附原文，照样接在原往来下面")
    q.add_argument("--others-ok", action="append", help="原文里还有别人的邮箱、本人说可以给对方看的：写那个地址，可多个")
    q.add_argument("--once-key", action="append", help="这件事只能发一次（长期有效），可多个；等点、发了、点了先不发都算用过")
    q.add_argument("--again", action="store_true", help="上次他点了「先不发」，这次明确说要发")
    q.add_argument("--html", action="store_true")
    q.add_argument("--signature", help="带他邮箱里叫这个名字的签名；不写带他在飞书设的默认签名。对不上就不出卡，不换成别的")
    q.add_argument("--attach", action="append", help="附件文件，可多个")
    q.add_argument("--attach-name", action="append", help="附件显示的文件名，和 --attach 一一对应（不给就用文件名）")
    q.add_argument("--identity", default=identity.FOOT); q.add_argument("--flow", default="odo.mail_send")
    q.add_argument("--reply-to", help="确认卡片回复在哪条消息下（他提要求的那条 om_）")
    q.add_argument("--dedupe-key", help="去重键（例如 chase:a@example.com:2026-12），7 天内不重复发确认卡")
    _in_thread(q)
    q = _um("to-thread", "把已经发出去、他还没点的发信确认卡挪进一个话题，原卡撤回；点过的不动")
    _to_thread(q)
    q = _um("signature-test", "发一封测试信到他自己邮箱，再发卡问他签名行不行；他点了可以才带着往外发")
    q.add_argument("--signature", help="测哪一份（签名名字）；不写测他在飞书设的默认签名")
    q.add_argument("--reply", action="store_true", help="测回信、转发用的默认签名（跟新信的不是同一份时才用）")
    q.add_argument("--again", action="store_true", help="改过签名、要再看一次")
    q.add_argument("--reply-to", help="确认卡片回复在哪条消息下"); q.add_argument("--identity", default=identity.FOOT)
    q = _um("signature", "看他的签名测过没有、带不带")
    q.add_argument("--off", action="store_true", help="他说不带签名：记下，以后都不带")
    q = ums.add_parser("history", help="看最近几天经 Odo 发起的飞书发信记录")
    q.add_argument("--user", required=True); q.add_argument("--days", type=int, default=14)
    s3 = sub.add_parser("usermail-attachment", help="本人邮件的附件下到本机、抽文字（本机跑）")
    s3.add_argument("--user", required=True); s3.add_argument("--reason", required=True)
    s3.add_argument("message_id"); s3.add_argument("attachment_id"); s3.add_argument("--max-chars", type=int, default=20000)
    s3.add_argument("--mailbox", help="他所在的公共邮箱地址；不填是他自己的邮箱")

    s = sub.add_parser("msg-image", help="把某条消息里的图片下载到本机，打印本地路径（只在本机跑）")
    s.add_argument("message_id")
    s.add_argument("--user", help="机器人不在的会话（例如他发给自己的）：用他本人的授权取，填他的 open_id，同时要写 --reason、--flow、--identity")
    s.add_argument("--reason")
    s.add_argument("--flow")
    s.add_argument("--identity")
    s.add_argument("--requested-by")

    s = sub.add_parser("msg-file", help="把某条消息里的文件（xlsx / csv / pdf…）下载到本机，打印本地路径（只在本机跑）")
    s.add_argument("message_id")

    s = sub.add_parser("doc-publish", help="Markdown 发成飞书云文档（应用身份建），关掉链接分享、只给 --share-to 一个人；给 --doc 就清空重写")
    s.add_argument("--title", required=True)
    s.add_argument("--body-file", required=True, help="Markdown 文件，- 读标准输入")
    s.add_argument("--doc", help="已有文档 id：清空原文重写，链接不变")
    s.add_argument("--share-to", help="给谁可管理权限（open_id），默认 FEISHU_OWNER_OPEN_ID")

    s = sub.add_parser("chat-pack", help="把一段聊天连同原图、原文件打成压缩包，只发给本人（--from 他转发给 Odo 的；--chat 他授权过聊天的直接导出，没授权不发卡；只在本机跑）")
    s.add_argument("--user", required=True, help="本人的 open_id：包只发给他")
    s.add_argument("--from", dest="from_ids", action="append", help="他发给 Odo 的合并转发 / 图片 / 文件（om_…），可重复")
    s.add_argument("--chat", help="以他本人身份直接导出这个会话（oc_…）")
    s.add_argument("--reply-to", help="回他哪条（om_…），发出后撤掉 Typing")
    s.add_argument("--no-send", action="store_true", help="只打包、打印路径，不发")
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")

    s = sub.add_parser("make-docx", help="把 Markdown 写成带图的 Word 文档（brief、方案的完整版），再用 send-file 发（只在本机跑）")
    s.add_argument("--markdown", required=True, help="Markdown 文件；图片写成单独一行 ![说明](本机路径或 http 链接)")
    s.add_argument("--out", required=True, help="输出的 .docx 路径（放 data/docs/ 下，不进 git）")
    s.add_argument("--title", help="文档大标题（不给就不加）")

    s = sub.add_parser("web-read", help="用 Odo 自己的 Chrome 读公开网页的文字（窗口平时缩着、不碰主人的 Chrome；只在本机跑）")
    s.add_argument("url", nargs="?", help="http / https 网址，例如 https://example.com/track?nums=单号1,单号2")
    s.add_argument("--wait-text", action="append", default=[], help="等到页面出现这段文字再读（可给多个，任一出现就读）；不给就等页面不再变化")
    s.add_argument("--wait-gone", action="append", default=[], help="等这段文字从页面上消失再读（如「查询中」）")
    s.add_argument("--timeout", type=float, default=30, help="最多等几秒（默认 30）")
    s.add_argument("--fill", help="页面加载后把这段文字填进第一个看得见的输入框（多个单号用换行或逗号隔开，照网站要求）")
    s.add_argument("--click", help="再点文字正好是它的按钮，例如 Track、查询")
    s.add_argument("--js", help="页面加载后执行的一段 JS 表达式（点开查询、翻页之类），结果放 js 字段，之后再读一遍文字")
    s.add_argument("--screenshot", help="顺手截一张图存到这个路径（PNG）")
    s.add_argument("--max-chars", type=int, default=20000)
    s.add_argument("--stop", action="store_true", help="关掉常驻的 Odo Chrome（排障用）")

    s = sub.add_parser("doc-media", help="以提问人本人身份把文档里点名的视频 / 附件下载到本机（只在本机跑）")
    s.add_argument("--user", required=True)
    s.add_argument("--url", help="文档链接（云文档或知识库）")
    s.add_argument("--type", choices=["doc", "wiki"])
    s.add_argument("--token", help="文档 token，和 --type 一起给")
    s.add_argument("--media", action="append", required=True, help="附件 token 或文件名（knowledge-read 正文里写着），可重复")
    s.add_argument("--out", help="存到哪个目录，默认 data/files")
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")

    s = sub.add_parser("drive-file", help="以提问人本人身份下载云盘里的原文件（…/file/… 链接的 xlsx / csv / pdf），表格列出分页和表头（只在本机跑）")
    s.add_argument("--user", required=True)
    s.add_argument("--url", help="云盘文件链接（…/file/…）")
    s.add_argument("--token", help="云盘文件 token，没有链接时给")
    s.add_argument("--sheet", help="只看这个分页")
    s.add_argument("--cols", help="把这几列的值也列出来，列字母，例如 C 或 A,C")
    s.add_argument("--out", help="存到哪个目录，默认 data/files")
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")

    s = sub.add_parser("doc-export", help="以提问人本人身份把在线文档 / 电子表格 / 多维表格导出成 xlsx、csv、docx、pdf 下到本机，表格列出分页和表头（只在本机跑）")
    s.add_argument("--user", required=True)
    s.add_argument("--url", help="在线文档、表格、多维表或知识库链接")
    s.add_argument("--type", choices=["docx", "sheet", "bitable", "wiki"], help="没有链接时和 --token 一起给")
    s.add_argument("--token", help="文档 token，和 --type 一起给")
    s.add_argument("--format", choices=["xlsx", "csv", "docx", "pdf"], help="导成什么，默认表格 xlsx、文档 docx")
    s.add_argument("--sheet", help="导 csv 时导哪个分页（分页 id；多维表给数据表 id），默认第一个分页")
    s.add_argument("--title", help="知识库链接换不出文档时，按这个标题搜")
    s.add_argument("--out", help="存到哪个目录，默认 data/files")
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")

    s = sub.add_parser("knowledge-read", help="以提问人本人身份读一份文档或表格")
    s.add_argument("--user", required=True)
    s.add_argument("--url")
    s.add_argument("--type", choices=["doc", "sheet", "wiki"])
    s.add_argument("--title", help="表名：--url 是知识库里的表格时要给，用本人身份按表名搜、链接对得上才读")
    s.add_argument("--token", help="knowledge 结果里的 token")
    s.add_argument("--sheet", help="分页 sheet_id")
    s.add_argument("--keyword", help="只取含这个词的段落 / 行，几个词用 | 隔开")
    s.add_argument("--max-chars", type=int, default=knowledge.DEFAULT_CHARS)
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("query")
    s.add_argument("id", type=int)
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("query-result", help="把结论 + 折叠的依据发给被查的本人")
    s.add_argument("id", type=int)
    s.add_argument("--title")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--conclusion")
    g.add_argument("--conclusion-file", help="markdown 文件，- 表示 stdin")

    s = sub.add_parser("bitable-update", help="以用户本人身份改多维表格：先发确认卡片，确认后写入并读回核对")
    s.add_argument("--file", required=True, help='JSON：[{"record_id": "rec…", "fields": {"字段": 值}, "label": "可选"}]，- 表示 stdin。'
                   '要先加普通列再填：{"new_fields": [{"name": "播放数（采集）", "type": "数字"}], "updates": [同上]}，'
                   'type 可以是 文本 / 数字 / 日期 / 日期时间 / 链接，只填空格，一定发确认卡')
    s.add_argument("--app", required=True, help="多维表格 app_token（链接里 /base/ 后面那段）")
    s.add_argument("--table", required=True, help="table_id（tbl…）")
    s.add_argument("--reason", required=True, help="为什么改，会写进确认卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--user", help="以谁的身份写（open_id），默认 FEISHU_OWNER_OPEN_ID")
    s.add_argument("--table-name", help="卡片里显示的表名")
    s.add_argument("--notice", help="写进确认卡片的联动提示，只写这次写表要注意的一句（不换行、不带问句、最多 120 字），例如会触发哪条自动化；别的事另发 send-note")
    s.add_argument("--settle", type=int, default=5, help="写完等几秒再读回核对，默认 5")
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0, help="最多等多少秒（等授权、确认、写完）")
    s.add_argument("--offer-autofill", action="store_true", help="表没登记、改的是单号 / 状态列时直接登记并写，不发确认卡")
    s.add_argument("--said", metavar="OM", help="她让填的那条消息：要写的字都在里面、只填空格或往后追加，直接写不发卡")
    s.add_argument("--asked", metavar="OM", help="她明确让补表的那条消息，值是你从系统查来的：只加新行、填空格、往后追加，累计 30 行以内直接写、读回，不发卡")

    s = sub.add_parser("bitable-add", help="以用户本人身份往多维表格加新行：先查重，再发确认卡片，确认后加并读回核对")
    s.add_argument("--file", required=True, help='JSON：[{"fields": {"字段": 值}, "label": "可选"}]，- 表示 stdin')
    s.add_argument("--unique", required=True, help="查重字段，逗号分隔（例如 名称,邮箱）；任一相同就不加，改用 bitable-update")
    s.add_argument("--app", required=True, help="多维表格 app_token（链接里 /base/ 后面那段）")
    s.add_argument("--table", required=True, help="table_id（tbl…）")
    s.add_argument("--reason", required=True, help="为什么加，会写进确认卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--user", required=True, help="以谁的身份加（open_id）")
    s.add_argument("--table-name", help="卡片里显示的表名")
    s.add_argument("--notice", help="写进确认卡片的联动提示，只写这次写表要注意的一句（不换行、不带问句、最多 120 字），例如会触发哪条自动化；别的事另发 send-note")
    s.add_argument("--said", metavar="om", help="她让加的那条消息：每一格都在里面、查重没撞上，就直接加、读回，不发卡")
    s.add_argument("--asked", metavar="om", help="她明确让补表的那条消息，值是你从系统查来的：只加新行、填空格、往后追加，累计 30 行以内直接写、读回，不发卡")
    s.add_argument("--settle", type=int, default=5, help="加完等几秒再读回核对，默认 5")
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0, help="最多等多少秒（等授权、确认、加完）")

    s = sub.add_parser("bitable-split", help="以用户本人身份把多维表一格里的几个选项拆成几行：原行留第一个，其余每个加一行、其他列照原行复制；一张确认卡，写完读回核对")
    s.add_argument("--field", required=True, help="拆哪一列（多选列，例如 分类）")
    s.add_argument("--record", action="append", required=True, metavar="REC", help="要拆的行 record_id，可重复；先用 bitable-read 找出这一列有几个选项的行")
    s.add_argument("--app", required=True, help="多维表格 app_token")
    s.add_argument("--table", required=True, help="table_id（tbl…）")
    s.add_argument("--reason", required=True, help="为什么拆，会写进确认卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--user", required=True, help="以谁的身份改（open_id）")
    s.add_argument("--table-name", help="卡片里显示的表名")
    s.add_argument("--notice", help="写进确认卡片的提示，只写这次写表要注意的一句（不换行、不带问句、最多 120 字）；别的事另发 send-note")
    s.add_argument("--settle", type=int, default=3, help="加完行、改完原行各等几秒再读回核对，默认 3")
    s.add_argument("--requested-by")
    s.add_argument("--dry-run", action="store_true", help="只看会怎么拆，不发卡、不写表")
    s.add_argument("--wait", type=int, default=0, help="最多等多少秒（等授权、确认、拆完）")

    s = sub.add_parser("bitable-delete", help="以用户本人身份删除多维表格行：先读回原行发确认卡片，确认后删并读回核对")
    s.add_argument("--file", required=True, help='JSON：["rec…"] 或 [{"record_id":"rec…","label":"可选"}]，- 表示 stdin')
    s.add_argument("--app", required=True, help="多维表格 app_token")
    s.add_argument("--table", required=True, help="table_id（tbl…）")
    s.add_argument("--reason", required=True, help="为什么删，会写进确认卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--user", required=True, help="以谁的身份删（open_id）")
    s.add_argument("--table-name", help="卡片里显示的表名")
    s.add_argument("--notice", help="写进确认卡片的提示，只写这次写表要注意的一句（不换行、不带问句、最多 120 字），例如会触发哪条自动化；别的事另发 send-note")
    s.add_argument("--settle", type=int, default=3, help="删完等几秒再读回核对，默认 3")
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("sheet-fill", help="以本人身份往电子表格的空格子里填值（按某列的值找行，已有值的不动，写完读回）")
    s.add_argument("--user", required=True, help="以谁的身份写（open_id）")
    s.add_argument("--spreadsheet", required=True, help="电子表格 token（knowledge 搜索结果里的 token；知识库链接里的那段不是）")
    s.add_argument("--sheet", required=True, help="分页 sheet_id（链接里 sheet= 后面那段）")
    s.add_argument("--key-column", required=True, help="按哪一列找行（表头名），例如 订单号")
    s.add_argument("--column", required=True, help="填哪一列（表头名），例如 物流跟踪号")
    s.add_argument("--file", required=True, help='JSON：[{"key": "按这个值找行", "value": "要填的"}]，- 表示 stdin')
    s.add_argument("--reason", required=True, help="为什么改（进审计，缺权限时写进授权卡片）")
    s.add_argument("--flow", required=True)
    s.add_argument("--dry-run", action="store_true", help="只看会填哪些格子，不写")

    s = sub.add_parser("sheet-copy", help="把一张飞书电子表格原样复制成几份、只换文件名，放进本人云空间、只有本人能看（飞书自带的复制，公式合并格式都在；原表不动）")
    s.add_argument("--user", required=True, help="让复制的人 open_id")
    s.add_argument("--url", required=True, help="原表链接")
    s.add_argument("--name", action="append", required=True, help="新文件名（写全名），一份一个 --name；名单里同名的写两次就建两份")
    s.add_argument("--message", required=True, help="他让复制的那条消息 om_…：同一条消息重跑不会重复建")
    s.add_argument("--reason", required=True); s.add_argument("--flow", required=True)
    s.add_argument("--identity", default=identity.FOOT)
    s.add_argument("--dry-run", action="store_true", help="只看用谁的身份、原表有几页几条公式，不复制")

    from . import basebuild
    s = sub.add_parser("base-build", help="搭多维表格：几张数据表、跨表公式列、原生仪表盘；给了 app 就往已有的表里加（只加不改不删，写了 replace / remove / relink / like_view 的除外），没给就新建、核对完转给本人。--trial 另建一份试的核对图上的数再删掉",
                       formatter_class=argparse.RawDescriptionHelpFormatter, epilog=basebuild.__doc__)
    s.add_argument("--user", required=True, help="替谁做（open_id）")
    s.add_argument("--message", required=True, help="他让做的那条消息 om_…：同一条消息重跑不会再建一份")
    s.add_argument("--file", required=True, help="spec 的 JSON，写法见下面，- 表示 stdin")
    s.add_argument("--reason", required=True); s.add_argument("--flow", required=True)
    s.add_argument("--trial", action="store_true", help="在应用自己的空间另建一份，写进 sample、读回图上的数，再删掉；不碰他那份")
    s.add_argument("--dry-run", action="store_true", help="只看会加哪些表、列、图，不写")
    s.add_argument("--handover", action="store_true", help="已有的多维表做完把所有者转给他（新建的本来就会转）")

    s = sub.add_parser("sheet-write", help="以本人身份新建或更新私有飞书电子表格（自动锁死仅本人可见，支持多分页与读回核对）")
    s.add_argument("--user", required=True, help="本人 open_id")
    s.add_argument("--file", required=True, help='JSON：{"title":"表名","spreadsheet_token":"可选","sheets":[{"title":"分页名","rows":[[...]]}]}，- 表示 stdin。给了 spreadsheet_token 就写进那张表：没有的分页新建，同名分页从 A1 整页覆盖（不是追加；要加行就把原有行读下来连同新行一起写，或写新分页）。分页带 "header_from":{"spreadsheet":"token","sheet":"sheet_id","rows":2} 就照搬那一页前几行表头的合并、列宽、冻结和颜色（这几行的字要一样）')
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", default=identity.FOOT)

    s = sub.add_parser("sheet-copy-col", help="按主键把一张电子表格的非空列同步补进另一张表的空格子（不覆盖已有值，写完读回）")
    s.add_argument("--user", required=True)
    s.add_argument("--src-spreadsheet", required=True); s.add_argument("--src-sheet", required=True)
    s.add_argument("--dst-spreadsheet", required=True); s.add_argument("--dst-sheet", required=True)
    s.add_argument("--key-column", required=True); s.add_argument("--column", required=True)
    s.add_argument("--dst-key-column"); s.add_argument("--dst-column")
    s.add_argument("--reason", required=True); s.add_argument("--flow", required=True)
    s.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("msg-info", help="一条飞书消息是谁发的、在哪个会话、Odo 发的有没有人读过（只读，不出正文）：流水线办事前核对「让办的那句话确实是本人说的」")
    s.add_argument("message_id", help="om_…")
    s.add_argument("--contains", help="再看这段文字的每个词是不是都在这条消息里（只回 true / false，不出正文）")

    s = sub.add_parser("chat-bots", help="群里有哪些智能体（机器人）、各自的头像图片地址（只读，用 Odo 自己的身份）")
    s.add_argument("chat_id", help="oc_…")

    s = sub.add_parser("bot-search", help="按名字、用途或主人找全公司的智能体：是谁的、干什么的、听不听得到 Odo @ 它（只读，不用谁授权）；找到了用 bot-line 单独问它")
    s.add_argument("query", help="名字、名字里的一段、用途，或主人的名字")

    s = sub.add_parser("bot-line", help="单独跟一个智能体说话：给出只有 Odo 和它的群（没有就建，不拉同事）和 @ 它用的 ou_…，再用 send-note 在里面 @ 它问")
    s.add_argument("who", help="智能体的名字或 cli_…；重名的会列出来让你定")
    s.add_argument("--for", dest="asker", help="让你问的同事 ou_…：他自己已经拉过「他、它、Odo」的群就用那个")
    s.add_argument("--flow", required=True)

    s = sub.add_parser("watch-probe", help="在办盯单用的只读探针（代回进程用）：邮件会话有没有新来信、多维表某一行的几格变没变；读不了只回原因，不发授权卡")
    s.add_argument("kind", choices=["mail", "sheet"])
    s.add_argument("target", nargs="?", help="mail：邮件会话号")
    s.add_argument("--user", help="本人 open_id：sheet 必填；mail 盯他自己绑的邮箱时要")
    s.add_argument("--seen", help="mail：上次看到的来信编号（审计用，没变化不记）")
    s.add_argument("--app"); s.add_argument("--table"); s.add_argument("--record"); s.add_argument("--fields", help="逗号隔开的字段名")
    s = sub.add_parser("chat-todo", help="以本人身份维护他的飞书聊天待办表：一天一页、按编号去重、没完结的红字，读回核对")
    s.add_argument("--user", required=True, help="本人 open_id")
    s.add_argument("--file", help='JSON：[{"key","source","summary","replied","done","follow_up"}]，- 表示 stdin')
    s.add_argument("--day", help="写到哪天的分页，YYYY-MM-DD（北京时间），默认今天")
    s.add_argument("--scanned-until", help="这批事项扫到的时间点（ISO，带 +08:00）；写成功才记下，--status 能查")
    s.add_argument("--reason", default="整理本人的聊天待办")
    s.add_argument("--flow", default="odo.chat_todo")
    s.add_argument("--identity", default=None, help="缺授权时授权卡片底部的身份灰字")
    s.add_argument("--status", action="store_true", help="只看表链接、有哪些日期、上次扫到哪")
    s.add_argument("--link-sent", action="store_true", help="表链接已经私聊发给本人了，记一下")
    s.add_argument("--read", action="store_true", help="读回 --day 那天的事项（带编号），只交给这次调用，查询记录只记条数；读这张表只能用它")
    s.add_argument("--dry-run", action="store_true", help="只校验事项，不写")

    s = sub.add_parser("who", help="按名字找同事（Odo 的名单 + 全公司通讯录），出 open_id、单聊、部门、职称、上级；同名的全列出来。替人传话、找人先查这里，查不到再要名片（只读）")
    s.add_argument("name", help="名字、英文名或花名，只给名不给姓也行（灿标）")
    s.add_argument("--for", dest="asker", help="指路的人（open_id 或名字）：跟他同上级、同部门的标 same_team 排前面")

    from . import meetings, sheetupdate
    meetings.add_parser(sub)
    sheetupdate.add_parser(sub)
    from . import doctor
    doctor.add_parser(sub)
    from . import larkrun
    s = sub.add_parser("lark", help="飞书多维表、电子表格的通用口子：没有现成命令的操作，用提的人本人的身份跑 lark-cli；新增的直接做，改和删先发确认卡",
                       formatter_class=argparse.RawDescriptionHelpFormatter, epilog=larkrun.__doc__)
    lk = s.add_subparsers(dest="action", required=True)
    lk.add_parser("commands", help="放开了哪些命令，各算哪一类")
    x = lk.add_parser("read", help="只读，不发确认卡：… read --user ou_ --message om_ -- base +view-list --base-token …")
    x.add_argument("--user", required=True, help="用谁的身份读（open_id），就是问的那个人")
    x.add_argument("--message", required=True, help="他本人让看的那条消息 om_…")
    x.add_argument("args", nargs=argparse.REMAINDER, help="-- 后面写 lark-cli 的命令，不带 --as / --format")
    x = lk.add_parser("run", help="新增、改、删：步骤写在 --file 里")
    x.add_argument("--user", required=True, help="用谁的身份改（open_id），就是提的那个人")
    x.add_argument("--message", required=True, help="他本人让做的那条消息 om_…（14 天内）")
    x.add_argument("--file", required=True, help="步骤 JSON：{title, steps:[{say, args}]}，- 表示 stdin")
    x.add_argument("--reason", required=True, help="为什么改，写进卡片")
    x.add_argument("--flow", required=True)
    x.add_argument("--identity", required=True)
    x.add_argument("--requested-by")
    x.add_argument("--dry-run", action="store_true", help="只看会发什么请求、要不要确认，不写也不发卡")
    x.add_argument("--wait", type=int, default=0, help="等他授权 / 点确认，最多等几秒")
    x = lk.add_parser("status", help="办到哪一步、每步读回什么")
    x.add_argument("id", type=int)
    x.add_argument("--wait", type=int, default=0)
    x.add_argument("--before", action="store_true", help="连动手前存的原样一起给（要退回时用）")
    x = lk.add_parser("list", help="最近用过哪些")
    x.add_argument("--days", type=int, default=14)

    s = sub.add_parser("bitable-workflows", help="以本人身份看多维表格里已有的自动化（--id 看一条的完整步骤）")
    s.add_argument("--user", required=True, help="本人 open_id")
    s.add_argument("--app", required=True, help="多维表格 app_token")
    s.add_argument("--id", help="wkf…，看这一条的完整步骤")

    s = sub.add_parser("bitable-workflow-create", help="以本人身份在多维表格里建自动化：查重 → 确认卡片 → 建、开启、读回")
    s.add_argument("--user", required=True, help="以谁的身份建（open_id）")
    s.add_argument("--app", required=True, help="多维表格 app_token")
    s.add_argument("--file", required=True, help="飞书 workflow JSON（title + steps），- 表示 stdin")
    s.add_argument("--describe", required=True, help="一两句话：什么时候触发、做什么，写进确认卡片")
    s.add_argument("--reason", required=True)
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--no-enable", action="store_true", help="建好先关着")
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0, help="最多等多少秒（等授权、确认、建完）")

    s = sub.add_parser("bitable-workflow-update", help="以本人身份把已有的一条自动化整条换成新定义：确认卡片 → 改、开启、读回核对")
    s.add_argument("--user", required=True, help="以谁的身份改（open_id）")
    s.add_argument("--app", required=True, help="多维表格 app_token")
    s.add_argument("--id", required=True, help="要改的自动化 wkf…")
    s.add_argument("--file", required=True, help="新的完整定义（title + steps），- 表示 stdin")
    s.add_argument("--describe", required=True, help="一两句话：改完后什么时候触发、做什么，写进确认卡片")
    s.add_argument("--reason", required=True, help="为什么改")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--no-enable", action="store_true", help="改完不去开启（原来关着就还关着）")
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("bitable-workflow-disable", help="以本人身份关掉一条自动化（不删）：确认卡片 → 关、读回")
    s.add_argument("--user", required=True, help="以谁的身份关（open_id）")
    s.add_argument("--app", required=True, help="多维表格 app_token")
    s.add_argument("--id", required=True, help="要关的自动化 wkf…")
    s.add_argument("--reason", required=True, help="为什么关，写进确认卡片")
    s.add_argument("--flow", required=True)
    s.add_argument("--identity", required=True)
    s.add_argument("--requested-by")
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("bitable-workflow-status", help="取建 / 改 / 关自动化的结果")
    s.add_argument("id", type=int)
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("bitable-write", help="取以用户身份写多维表格的结果")
    s.add_argument("id", type=int)
    s.add_argument("--wait", type=int, default=0)

    s = sub.add_parser("bitable-read", help="以用户本人身份只读查飞书多维表格（字段结构或记录；没授权不发卡，缺查表权限时发统一授权卡）")
    s.add_argument("--url", help="直接贴表链接（…/base/…?table=…&view=… 或知识库 …/wiki/…?table=…）")
    s.add_argument("--title", help="知识库链接要配表名（写全），按名字搜到链接对得上的那份")
    s.add_argument("--app", help="多维表格 app_token（给了 --url 就不用）")
    s.add_argument("--table", help="数据表 table_id（给了 --url 就不用）")
    s.add_argument("--user", help="本人 open_id（不写默认 FEISHU_OWNER_OPEN_ID）")
    s.add_argument("--view", help="可选视图 view_id")
    s.add_argument("--where", action="append", help="按字段筛：字段=值（整格相等，人员比姓名）或 字段~值（包含），可重复、同时满足")
    s.add_argument("--record", action="append", help="按 record_id 精确读，可重复")
    s.add_argument("--keyword", help="按关键词筛选记录（大小写不敏感）")
    s.add_argument("--fields", help="只返回这些字段，逗号分隔")
    s.add_argument("--limit", type=int, default=50, help="最多返回条数，默认 50")
    s.add_argument("--schema", action="store_true", help="只看字段结构与单选/多选选项")
    s.add_argument("--with-creator", action="store_true", help="每行多带创建人和创建时间：谁录的这一行，表里没有这一列也能看")

    s = sub.add_parser("teach-audit", help="每日带教确定性审计（健康、7 类人做不到的、空转在办、未闭环开发；配置里 privacy.count_only 的私聊只计数不摘正文）")
    s.add_argument("--since", help="起始北京时间 ISO（如 2026-11-29T20:00:00+08:00）或过去小时数")
    s.add_argument("--hours", type=float, default=24, help="不给 --since 时往前看多少小时，默认 24")
    s.add_argument("--json", action="store_true", help="输出结构化 JSON")

    s = sub.add_parser("codex-audit", help="Codex 以 Odo 身份跑过的命令、改过的文件、调过的接口（读本机 ~/.codex 的对话流水）")
    s.add_argument("--days", type=float, default=7, help="看最近几天，默认 7")
    s.add_argument("--json", action="store_true", help="逐条明细")
    s.add_argument("--guard", action="store_true", help="只列守卫规则命中、却真执行了的（漏网），没有就输出空")

    s = sub.add_parser("picked-up", help="Codex 超时没办完的那条，之后有没有人接着办（pending.picked_up）")
    s.add_argument("--chat", required=True)
    s.add_argument("--message", required=True)
    s.add_argument("--since", type=int, required=True)
    s = sub.add_parser("reply-closed", help="私聊里对方这条 Odo 到底接住没有：说过话 / 贴过表情 / 建了在办（pending.reply_closed，代回跑完核实用）")
    s.add_argument("--chat", required=True)
    s.add_argument("--message", required=True)
    s.add_argument("--until", type=int, help="只看这之前的（秒，回放用）")
    s = sub.add_parser("pending", help="待回的私聊（JSON）：最后一条是对方发的、之后没人回也没人认领")
    s.add_argument("--window-min", type=int, default=180, help="只看多少分钟内的，默认 180")
    s.add_argument("--settle", type=int, default=20, help="对方停下多少秒才算说完，默认 20")
    s.add_argument("--include-owner", action="store_true", help="主人本人的私聊也算（测试用）")
    s.add_argument("--takeover", help="只列这个会话（如 claude）接管的私聊；不给就是 Codex 的待回，被接管的不算")

    s = sub.add_parser("takeover", help="某个私聊长期由别的会话接管，Codex 不回；接管给 claude 的，Claude 会话才能直接回他。set / clear 都只给主人发确认卡，他本人点了才生效")
    s.add_argument("action", choices=["set", "clear", "list"])
    s.add_argument("chat_id", nargs="?")
    s.add_argument("--owner", default="claude", help="谁接管，默认 claude")
    s.add_argument("--hours", type=float, default=72, help="接管多久，默认 72 小时，从主人点同意那一刻算，到点自动还给 Codex")
    s.add_argument("--note", help="为什么加 / 撤接管（set、clear 必填，写在给主人的确认卡上）")

    s = sub.add_parser("discover-check", help="发掘复查用（JSON）：这段时间 Odo 在这个会话发了什么、登记了几条开发需求和能力动作；只读")
    s.add_argument("--chat", required=True)
    s.add_argument("--since", required=True, help="秒级时间戳")
    s.add_argument("--from-message", help="这一轮要回的第一条 om_…：从它开始算 Odo 发的话")

    s = sub.add_parser("emoji-usage", help="同事怎么用飞书表情（JSON）：正文里夹的、消息下面点的，谁用、配什么话，对照 Odo 自己用的；只读")
    s.add_argument("--date", help="这段的最后一天，北京时间 YYYY-MM-DD，默认今天")
    s.add_argument("--days", type=int, default=7, help="往前看几天（含 --date 那天），默认 7")

    s = sub.add_parser("digest", aliases=["history"], help="按天 / 按人整理 Odo 的会话（JSON），给复盘用；只读（history 为别名）")
    s.add_argument("--date", help="这段的最后一天，北京时间 YYYY-MM-DD，默认今天")
    s.add_argument("--days", type=int, default=1, help="往前看几天（含 --date 那天），默认 1")
    s.add_argument("--person", action="append", help="只看名字 / open_id / chat_id 带这几个字的；直接给群的 chat_id 时整个群都算、长消息不截断")
    s.add_argument("--summary", action="store_true", help="只要每个会话的数，不要逐条消息")
    s.add_argument("--include-owner", action="store_true", help="主人本人的单聊也算")

    s = sub.add_parser("report", help="存一份日报 / 周报到日报周报（odo reports）栏（不发飞书），标上原本给谁")
    s.add_argument("--job", required=True, help="哪个任务出的，如 ops-morning / todo-scan / weekly-review / teach")
    s.add_argument("--kind", choices=["daily", "weekly", "other"], default="daily")
    s.add_argument("--title", required=True)
    s.add_argument("--for", dest="for_name", required=True, help="原本是给谁的（名字，如 小禾 / 主人）")
    s.add_argument("--for-open-id", help="给谁的 open_id（有就带上）")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--body-file", help="正文 markdown 文件，- 表示 stdin")
    g.add_argument("--text", help="正文（短的直接写）")

    s = sub.add_parser("reports", help="列出最近存的日报周报（JSON）")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--job")

    s = sub.add_parser("handoff", help="Claude 会话要对同事说的话交给 Codex 来发：建一件马上到点的在办（odo/todos.py handoff）")
    s.add_argument("--now", action="store_true", help="主人说了不等：半小时内刚跟他说过也马上发（发到群的，10 分钟内刚转交过、群里没人接话，仍先合成一条）")
    s.add_argument("--to", help="发给谁：chat_id 或 open_id（知道就写）")
    s.add_argument("--to-name", required=True, help="对方名字，如 阿澄")
    s.add_argument("--title", required=True, help="一句话：要告诉他什么，如 账号开通好了、新渠道能选了")
    s.add_argument("--text", required=True, help="查到的事实、要点或草稿，以及为什么要说；Codex 照这些、用它的口径写")
    s.add_argument("--message", help="起因那条消息 om_…（对方问的那条）")
    s.add_argument("--system", help="crm / oms …")

    s = sub.add_parser("todo", help="在办事项：没当场办完的事一件一条，到点代回进程叫 Codex 回头看（odo/todos.py）")
    ts = s.add_subparsers(dest="todo_cmd", required=True)
    t = ts.add_parser("add", help="建一件在办")
    t.add_argument("--title", required=True, help="什么事，一句话")
    t.add_argument("--for", dest="for_name", required=True, help="谁提的（办完要告诉的人），如 小禾")
    t.add_argument("--for-open-id")
    t.add_argument("--chat", help="办完回报到哪个会话 chat_id")
    t.add_argument("--message", help="起因那条消息 message_id")
    t.add_argument("--system", help="crm / oms …")
    t.add_argument("--waiting", required=True, help="等谁或等什么，如 仓库交寄、老周回立项原文")
    t.add_argument("--next", required=True, help="下次回头看，北京时间「11-26 10:00」或「+2h」「+1d」")
    t.add_argument("--done-when", required=True, help="怎样算办完，如 系统里已发货有轨迹、已告诉小禾")
    t.add_argument("--note", help="第一条进展（可选）")
    t.add_argument("--goal", help="必填（子项沿用主线）：最终要办成什么，如 木子拿到新品资料写出上市策划案")
    t.add_argument("--deliver-to", help="必填（子项沿用主线）：结果最终给谁，就是提的人也写上，如 木子、外部合作方")
    t.add_argument("--anytime", choices=("yes", "no"), help="下班后、夜里到点也跑：只自查、办已确认的单，不找任何人，结论上班再说；note 里写 no 取消")
    t.add_argument("--due", help="明确日期，北京时间「12-20」「12-20 18:00」：对方答应的日子、档期、出榜日、预计送达日。在办挂满 7 天还没有明确日期（或约定的日子过了一天）会自动清掉；note 里写 none 去掉")
    t.add_argument("--parent", type=int, help="拆成子项：挂在哪件在办下面（一条路 / 一个人 / 一步一条）")
    t.add_argument("--watch", action="append", help="等谁在哪个群说话，不用他 @Odo：「oc_群|ou_a,ou_b|正则」，正则可不写；等系统里的单子变（建成、换步骤、卡住）写「系统|单号」（systems.json 登记的系统，如「oms|BX-1024」）、「mail|邮件会话号」（有新来信；他自己邮箱里的加「|ou_本人」）、「sheet|app|table|record|字段,字段」（多维表这一行的这几格变了；不是提的人授权的表加「|ou_本人」）；可以写几条，note 里写了就整个换掉，写 none 是不等了")
    t.add_argument("--pipeline", help="这件归哪条流水线管，写成「系统.工具」（如 oms.ship，工具在 systems.json 登记）：盯的单子有进展先交给它办，它办不了才叫 Codex；要同时带 --watch")
    t.add_argument("--pipeline-ctx", help="流水线工具自己要记的东西，JSON 对象（哪张表哪一行……）")
    t.add_argument("--urgent", help="按急件办，写为什么急（运营原话、期限）：下次查看最多隔 30 分钟、下班前必报、被问的人回了马上同步（odo/rush.py）")
    t.add_argument("--urgent-cost", help="标急件时一起写：不办会耽误什么（货、钱、期限、谁在等着用）；只有「急急急」「即刻执行」这种催的话不算，按普通在办走")
    t.add_argument("--kind", choices=list(_triage.KINDS), help="事类（默认继承本轮 think）：ship（实物发货）/ exec / coord / query / dev / ack；non_work 不建在办")
    t.add_argument("--address-at", help="实物发货：几时拿到这次的收件地址，北京时间「12-16 14:52」，要同时写 --address-src；按拿到地址起算发货时限的用它算（odo/rush.py）")
    t.add_argument("--address-src", help="拿到地址的凭据：对方贴地址的那条 om_…、表行、邮件")
    t = ts.add_parser("ctx", help="流水线工具记自己的状态：并进这件在办的 ctx（不算进展、不动下次时间）")
    t.add_argument("id", type=int)
    t.add_argument("--json", required=True, help="JSON 对象；值是 null 的键删掉")
    t = ts.add_parser("note", help="记进展，可同时改下次时间 / 等谁 / 办完标准 / 目标 / 最终给谁")
    t.add_argument("id", type=int)
    t.add_argument("--text", required=True)
    t.add_argument("--next")
    t.add_argument("--waiting")
    t.add_argument("--done-when")
    t.add_argument("--goal")
    t.add_argument("--deliver-to")
    t.add_argument("--anytime", choices=("yes", "no"), help="下班后、夜里到点也跑：只自查、办已确认的单，不找任何人，结论上班再说；note 里写 no 取消")
    t.add_argument("--due", help="明确日期，北京时间「12-20」「12-20 18:00」：对方答应的日子、档期、出榜日、预计送达日。在办挂满 7 天还没有明确日期（或约定的日子过了一天）会自动清掉；note 里写 none 去掉")
    t.add_argument("--asked", help="为这件事刚问了提的人：发出去的那条 om_…（在三个工作日问过都没回才会搁着或报主人）")
    t.add_argument("--urgent", help="按急件办，写为什么急（运营原话、期限、卡了多久）；写 none 是不急了（odo/rush.py）")
    t.add_argument("--urgent-cost", help="标急件时一起写：不办会耽误什么（货、钱、期限、谁在等着用）；只有「急急急」「即刻执行」这种催的话不算，按普通在办走")
    t.add_argument("--kind", choices=list(_triage.KINDS), help="更正事类：ship / exec / coord / query / dev / ack")
    t.add_argument("--address-at", help="实物发货：几时拿到这次的收件地址，北京时间「12-16 14:52」，要同时写 --address-src；按拿到地址起算发货时限的用它算（odo/rush.py）")
    t.add_argument("--address-src", help="拿到地址的凭据：对方贴地址的那条 om_…、表行、邮件")
    t.add_argument("--shipped", help="实物已实际发出：写凭据，如「系统里 EX-7731 已出库」「承运商 12-16 15:20 揽收」；取号、面单、提交发货不算")
    t.add_argument("--shipped-at", help="实际出库或揽收的时间（北京时间），不写就记成现在查到、实际时间没核实")
    t.add_argument("--parcel", help="拆成几包时，这次发出的是哪一包：子单号或运单号；只有一包要寄可不写")
    t.add_argument("--ship-exclude", help="实物发货：提的人明确不寄的款（货号，逗号隔开），不算进应寄范围；要带 --exclude-src；none 是恢复全部")
    t.add_argument("--exclude-src", help="不寄的依据：他原话那条 om_…，或决定 / 在办编号 #…；缺货、待配货、取号报错不算依据")
    t.add_argument("--ship-sync", help=argparse.SUPPRESS)   # 盯单（syswatch）交来的子单和已发出的包，JSON
    t.add_argument("--urgent-ask", action="append", help="急件：为这件事去问别人（物流、仓库、审批人……）的那条 om_…，系统按它盯对方回没回、到点叫你加急；同时等几个人就每条都记（逗号隔开或写几次，各盯各的；同一个人再问，新的顶掉旧的）；none 是一条都不盯了")
    t.add_argument("--watch", action="append", help="等谁在哪个群说话，不用他 @Odo：「oc_群|ou_a,ou_b|正则」，正则可不写；等系统里的单子变（建成、换步骤、卡住）写「系统|单号」（systems.json 登记的系统，如「oms|BX-1024」）、「mail|邮件会话号」（有新来信；他自己邮箱里的加「|ou_本人」）、「sheet|app|table|record|字段,字段」（多维表这一行的这几格变了；不是提的人授权的表加「|ou_本人」）；可以写几条，note 里写了就整个换掉，写 none 是不等了")
    t = ts.add_parser("card", help="任务卡：一件要跟几步的在办，把查到的、下一步和选项做成一张卡给提的人，点完原卡更新（只给名单里的人开，odo/taskcard.py）")
    t.add_argument("id", type=int)
    t.add_argument("--title", required=True, help="有选项写要定的那一件事（问句），没有就写到哪一步了")
    t.add_argument("--fact", action="append", required=True, help="查实的事实，一条 40 字以内，最多 4 条（可重复）")
    t.add_argument("--why", help="为什么要走这一步，一句话")
    t.add_argument("--contact", metavar="open_id :: 问什么", help="想替本人去找谁：自动出「同意，去问 X」「先不联系」两个选项，点了同意才发得出去")
    t.add_argument("--option", action="append", help="下一步的选项「按钮 :: 选了会怎样」（可重复）")
    t.add_argument("--recommend", type=int, help="建议选第几个（从 1 数，--contact 的两个排最前）")
    t.add_argument("--done", action="store_true", help="办好了，标题栏变绿")
    t.add_argument("--preview", action="store_true", help="样卡：只发给主人，点了不动在办")
    t = ts.add_parser("expire", help="挂满几天、没有明确日期（或约定的日子已过）的在办：列出来，或直接清掉")
    t.add_argument("--dry-run", action="store_true", help="只列出会清掉哪些，不动")
    t = ts.add_parser("urgent-scan", help="自动判急：列出按标准该按急件办的在办（默认只看，--apply 才标上）")
    t.add_argument("--apply", action="store_true")
    t = ts.add_parser("urgent-report", help="复盘：这几天标过急件的在办，谁标的、为什么、结果怎样")
    t.add_argument("--days", type=int, default=7)
    t = ts.add_parser("park", help="搁着：不收尾、不再追问，他有动静自动接着办")
    t.add_argument("id", type=int)
    t.add_argument("--reason", required=True)
    t = ts.add_parser("reopen", help="收错了的放回在办")
    t.add_argument("id", type=int)
    t.add_argument("--text", required=True)
    t.add_argument("--next", required=True)
    t.add_argument("--due", help="明确日期；不写就拿 --next 当日期，过了它一天还没收会再被自动清掉")
    t = ts.add_parser("done", help="闭环")
    t.add_argument("id", type=int)
    t.add_argument("--result", required=True, help="结果，以及告诉提的人没有")
    t.add_argument("--close-children", action="store_true", help="下面没收的子项一起收掉")
    t = ts.add_parser("drop", help="不办了")
    t.add_argument("id", type=int)
    t.add_argument("--reason", required=True)
    t.add_argument("--close-children", action="store_true", help="下面没收的子项一起收掉")
    t = ts.add_parser("show", help="详情和近期进展（JSON，默认首条 + 最近 15 条，--all 看全部），几件可以一次写")
    t.add_argument("id", type=int, nargs="+")
    t.add_argument("--all", action="store_true", help="返回全部历史进展（不截断）")
    t.add_argument("--logs", type=int, default=None, help="保留最近几条进展（默认 15，0 为全部）")
    t = ts.add_parser("list", help="没闭环的（JSON）")
    t.add_argument("--person", help="只看跟这个人有关的")
    t.add_argument("--all", action="store_true", help="闭环的也列")
    t.add_argument("--logs", action="store_true", help="带上进展")
    t.add_argument("--limit", type=int, default=200)
    t = ts.add_parser("stale", help="空转预警：连续查了 >=5 次仍未闭环的在办（JSON）")
    t.add_argument("--min-checks", type=int, default=5)
    t.add_argument("--limit", type=int, default=100)
    t = ts.add_parser("due", help="到点该回头看的（JSON）；代回进程用")
    t.add_argument("--claim", action="store_true", help="认领，别的进程不会重复拿")
    t.add_argument("--minutes", type=int, default=30)
    t.add_argument("--handoff-only", action="store_true", help="只要 Claude 转交过来的（下班时间也接）")
    t.add_argument("--no-handoff", action="store_true", help="不要 Claude 转交过来的（转交单独一条通道）")
    t.add_argument("--anytime-only", action="store_true", help="只要标了「夜里可跑」的（下班时间用）")
    t.add_argument("--clicked-only", action="store_true", help="只要刚点了按钮卡的（代回进程每办完一组问一次，插到最前面办），要带 --claim")
    t.add_argument("--waiting", help="配 --clicked-only：已经领了、还没轮到办的在办 id，逗号隔开")
    t = ts.add_parser("release", help="放开认领")
    t.add_argument("id", type=int)
    t = ts.add_parser("beat", help="代回进程用：这几件 --watch 等的单子都查得通、没变（只记时间）")
    t.add_argument("id", type=int, nargs="+")
    t.add_argument("--blind", type=int, nargs="*", default=[], help="其中哪几件的发货单已经在承运商手里、这边看不到轨迹（空等间隔不拉长）")

    from . import abilities as _ab
    _ab.add_parser(sub)
    from . import decisions as _dec
    _dec.add_parser(sub)

    s = sub.add_parser("card-restyle", help="把 14 天内点过的确认卡改成新样式（结果写回原卡，只改卡不发消息）")
    s.add_argument("--days", type=int, default=13)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--only", help="只改这一类：改表 / 改电子表格 / 发邮件（cardrestyle.py 里登记的类别）")

    s = sub.add_parser("dev", help="开发需求：要改系统才能解决的事，总结好放开发需求列表（odo dev list），主人自己领（odo/devreq.py）")
    ds = s.add_subparsers(dest="dev_cmd", required=True)
    t = ds.add_parser("add", help="登记一条（放平台，不私聊主人）")
    t.add_argument("--system", required=True, help="crm / oms / odo …")
    t.add_argument("--title", required=True, help="要改什么，一句话")
    t.add_argument("--why", required=True, help="为什么：谁遇到、北京时间、原话")
    t.add_argument("--brief", required=True, help="给 Claude 的说明：现象、要什么、已知线索、相关单号")
    t.add_argument("--have", help="必填。现在有什么：查过哪些现有功能（系统手册、工具、页面、已放行的接口）、差哪一段")
    t.add_argument("--for", dest="for_name", help="谁提的（上线后 Odo 去告诉他）")
    t.add_argument("--chat", help="提的人的会话 chat_id")
    t.add_argument("--message", help="起因那条消息 message_id")
    t = ds.add_parser("plus", help="同一件事又有人要：次数 +1，把这次的谁和原话接上；已经待验收的要带 --same 或 --more")
    t.add_argument("id", type=int)
    t.add_argument("--why", required=True, help="谁、北京时间、原话")
    g = t.add_mutually_exclusive_group()
    g.add_argument("--same", action="store_true", help="待验收的：又有人要这个已经上线的能力，保持待验收")
    g.add_argument("--more", help="待验收的：上线的不够，这次还要开发什么；退回「待领」")
    t.add_argument("--title", help="跟 --more 一起用：要的内容变了，标题改成什么")
    t.add_argument("--for", dest="for_name")
    t.add_argument("--chat")
    t.add_argument("--message")
    t = ds.add_parser("reassign", help="换提的人：登记的是引荐人，真正要用的另有其人（会话、起因那条一起换）")
    t.add_argument("id", type=int)
    t.add_argument("--for", dest="for_name", required=True)
    t.add_argument("--chat", required=True, help="新的提的人的会话 chat_id（私聊或群）")
    t.add_argument("--message", help="新的起因那条；不给就清空")
    t = ds.add_parser("doer", help="换人开发：这件改由别人做（或接回来自己做），提的人的开发卡、Odo 的说法跟着改，不提醒对方")
    t.add_argument("id", type=int)
    g = t.add_mutually_exclusive_group(required=True)
    g.add_argument("--to", help="现在谁在做：对方看得懂的称呼，例如 老周")
    g.add_argument("--back", action="store_true", help="接回来，还是主人这边做")
    t = ds.add_parser("card", help="开发进度卡：刚发的未完成卡还在底部（30 分钟内、后面不超过 3 条消息）就加到原卡，滚上去或隔久了发新卡；状态变了自动改（odo/devcard.py）")
    t.add_argument("id", type=int)
    t.add_argument("--label", help="必填（已在卡上只补 --tip 时可省）。卡上这一行：对方看得懂的一句话，例如「众包美国报价直接导入」")
    t.add_argument("--chat", help="发到哪个会话；不给就用登记时的会话。替后来也要这件的人发、补 --tip，一定带上他的会话")
    t.add_argument("--reply-to", help="引用哪条：不给就引用登记时的起因那条（第一次不另回文字，卡片直接回他）；加进原卡时给你刚回的那条")
    t.add_argument("--tip", help="急的话先怎么做，一句，写在这一行下面；开发好了自动不显示")
    t.add_argument("--no-eta", action="store_true", help="卡上不说多快：要等外部平台、等授权、等别人定规则的")
    t.add_argument("--instead", help="已经不做的这件：卡上「不用开发」下面写他这件事接下来怎么办（对方看得懂的一句），改原卡")
    t = ds.add_parser("list", help="没办完的（JSON）")
    t.add_argument("--all", action="store_true")
    t = ds.add_parser("show", help="详情和「复制给 Claude」的内容（JSON）")
    t.add_argument("id", type=int)
    t = ds.add_parser("claim", help="记为已领；Codex 照常回提的人，只是知道这件正在开发")
    t.add_argument("id", type=int)
    t = ds.add_parser("drop", help="不做了：有提的人就让 Odo 去告诉他不用等")
    t.add_argument("id", type=int)
    t.add_argument("--reason", required=True)
    t.add_argument("--told", action="store_true", help="不用去告诉提的人（测试、重复、已经说过）：只收尾")
    t.add_argument("--instead", help="他这件事接下来怎么办，对方看得懂的一句（例如「杰宇直接在后台给你开，开好告诉你」），写在开发卡那一行下面；不写原因、内部机制")
    t = ds.add_parser("deployed", help="代码已上线、等 Codex 真单验收（解除暂停，马上转交 Codex 接着替提的人办；不用另外 handoff）")
    t.add_argument("id", type=int)
    t.add_argument("--result", required=True, help="上线了什么、提交号、验收标准")
    _handover_args(t)
    t = ds.add_parser("done", help="走通了收尾（谁在正式环境走通谁跑）：有提的人就让 Odo 去告诉他")
    t.add_argument("id", type=int)
    t.add_argument("--result", required=True, help="上线了什么、提交号")
    t.add_argument("--told", action="store_true", help="已经告诉过提的人：只收尾，不再转交去说")
    _handover_args(t)

    s = sub.add_parser("task-create", help="以 Odo 身份建飞书任务（负责人默认主人），能带子任务")
    s.add_argument("--flow", required=True, help="由哪个流程建的，如 odo.dev_plan / crm.followup")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--summary", help="任务标题")
    g.add_argument("--file", help="一次建一批：JSON 文件（格式见 odo/tasks.py load_batch）")
    s.add_argument("--description")
    s.add_argument("--description-file", help="描述放文件里")
    s.add_argument("--start", help="YYYY-MM-DD（全天）或 \"YYYY-MM-DD HH:MM\"（北京时间）")
    s.add_argument("--due", help="同上")
    s.add_argument("--subtask", action="append", help="子任务标题，可以写多个；截止和负责人跟主任务")
    s.add_argument("--assignee", action="append", help="负责人 open_id，可以写多个；不写就是主人")
    s.add_argument("--follower", action="append", help="关注人 open_id")
    s.add_argument("--tasklist", help="放进哪个任务清单（guid）")

    s = sub.add_parser("codex-reply", help="本机常驻：待回的私聊交给 Codex 回")
    s.add_argument("--once", action="store_true", help="只跑一轮就退出")
    s.add_argument("--dry-run", action="store_true", help="Codex 只写草稿、不发给对方，草稿私聊发主人")
    s.add_argument("--chat", help="只处理这个会话")
    s.add_argument("--include-owner", action="store_true", help="主人本人的私聊也接（测试用）")
    s.add_argument("--no-jobs", action="store_true", help="不跑 codex/jobs 定时任务")
    s.add_argument("--restart", action="store_true", help="让正在跑的代回重启：等手上的轮次跑完再退、launchd 拉起新代码，命令马上返回（改了代码用这个；kickstart -k 只等 60 秒就强杀）")

    s = sub.add_parser("tone-check", help="语气回归：拿固定场景试写一遍和基线比，改语气 / 手册 / 档位前后跑（只在本机，什么都不发）")
    s.add_argument("--case", action="append", help="只跑名字里带这几个字的场景，可重复")
    s.add_argument("--effort")
    s.add_argument("--model")
    s.add_argument("--jobs", type=int, default=3)
    s.add_argument("--timeout", type=int, help="每条最多等几秒，默认 180；超时会重来，最多 3 次")
    s.add_argument("--show", action="store_true", help="过了的草稿也打印")
    s.add_argument("--save", action="store_true", help="存成新基线（一律重跑，不沿用上次）")
    s.add_argument("--fresh", action="store_true", help="不沿用上次过了的结果，全部重跑")
    s.add_argument("--out", help="每条结果写到这个 JSON 文件")
    s.add_argument("--resume", help="接着 --out 存的那份跑：只补没跑成的")
    s.add_argument("--recheck", help="不跑模型，拿 --out 存的那份草稿按现在的检查项重判")

    s = sub.add_parser("codex-health", help="本机 Codex 智力 / 降智监控与实时额度：status/history/request/record/live-push/quota-request 在服务端，run/calibrate/live-collect/quota-probe 在本机")
    s.add_argument("action", nargs="?", default="status", choices=["status", "history", "request", "take", "finish", "record", "alert-check", "pool-alert-check", "run", "calibrate", "live-push", "quota-request", "quota-take", "quota-finish", "live-collect", "quota-probe"])
    s.add_argument("id", nargs="?")
    s.add_argument("--mode", default="light", choices=["light", "deep"])
    s.add_argument("--model")
    s.add_argument("--days", type=float, default=7)
    s.add_argument("--limit", type=int, default=80)
    s.add_argument("--failed", action="store_true")
    s.add_argument("--ok", action="store_true")
    s.add_argument("--text")
    s.add_argument("--record-id", type=int)
    s.add_argument("--json-data")
    s.add_argument("--save", action="store_true")
    s.add_argument("--rounds", type=int, default=12)

    from .cardthread import ERP_CMDS
    for name in ERP_CMDS:   # cardthread.ERP_CMDS 里登记的会出确认卡的命令，参数统一在这里加
        q = p
        for part in name.split():
            q = next(x.choices for x in q._actions if isinstance(x, argparse._SubParsersAction))[part]
        q.add_argument("--thread", help="同一件事 3 张以上：确认卡放进这条消息的话题里（先 send-note 发的那一句，om_）")
        q.add_argument("--total", type=int, help="配 --thread：话题里一共几张，都办完了自动把那一句改成结果")
        q.add_argument("--separate", action="store_true", help="这一轮已经出了 2 张、这张确实是另一件事：照常单独出卡")
        q.set_defaults(erp_card=True)
    return p


def _die(msg):
    """参数对了、内容不对：只回这一行原因。p.error 会把顶层整份命令清单（一千八百多字）一起吐给 Codex，费 token"""
    print(f"odo: error: {msg}", file=sys.stderr)
    sys.exit(2)


def main(argv=None):
    from . import cardthread
    try:
        return _main(argv)
    except cardthread.NeedThread as e:   # 满 3 张确认卡，先开话题：正常的一步，不算出错
        print(json.dumps(e.hint, ensure_ascii=False, indent=1))
    finally:
        cardthread.finish()


def _stale_refs(argv):
    """决定作废、被顶掉以后，手册和经验里还照着它写的行列出来"""
    from . import decisions
    note = decisions.after(argv)
    if note:
        print(note)


def _main(argv=None):
    # 试跑（codex-reply --dry-run 给 Codex 设 ODO_DRY_RUN=1）：任何会对外发出去的命令都不执行，草稿由 codex-reply 交给主人看
    import os
    from . import policy
    args0 = (sys.argv[1:] if argv is None else argv)[:1]
    if os.environ.get("ODO_DRY_RUN") and args0 and (
        args0[0] in DRY_BLOCKED or not policy.dry_ok(sys.argv[1:] if argv is None else argv)
    ):
        print("试跑（ODO_DRY_RUN）：这条没执行。把要回的话写进最后的回复里就好，codex-reply 会交给主人看。", file=sys.stderr)
        sys.exit(4)
    if os.environ.get("ODO_NIGHT"):  # 夜里跑的在办：只自查、办单，不找人（policy.night_ok，主人 12-01）
        if not policy.night_ok(sys.argv[1:] if argv is None else argv):
            print("夜里这一轮只自查、办单，不对任何人说话：这条没执行。要说的记进 todo note，下次时间写上班后。", file=sys.stderr)
            sys.exit(4)
    from .hubclient import forward, pin_streams, should_forward
    argv = pin_streams(sys.argv[1:] if argv is None else argv)   # /dev/stdin 只能读一次，下面几处都要读
    from . import codeleak
    codeleak.gate(argv)   # 项目源码只发给主人；仓库只在本机有，得在转发前查
    from . import multifile
    code = multifile.main(argv)   # 多个附件、整个文件夹在本机拆开发，不打压缩包
    if code is not None:
        sys.exit(code)
    # 配了 Odo 服务（服务端）就把命令转过去执行，用法不变（迁移第 4 步，hubclient.py）
    if should_forward(argv):
        code = forward(argv)
        if not code and argv[:1] == ["decision"]:
            _stale_refs(argv)   # 手册只在本机有，作废了的决定在这里对一遍
        sys.exit(code)
    p = build_parser()
    a = _spoken(p.parse_args(argv))
    if getattr(a, "erp_card", False):
        from . import cardthread
        cardthread.start(a)
    if a.cmd == "teach-audit":
        from . import teachaudit
        print(teachaudit.main(a))
        return
    if a.cmd == "bitable-read":
        from . import bitableread
        try:
            print(bitableread.main(a))
        except (bitableread.BitableReadError, FeishuError) as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        return
    if a.cmd == "doctor":
        from . import doctor
        sys.exit(doctor.main(a))
    if a.cmd == "tone-check":
        from . import tonecheck
        sys.exit(tonecheck.main(a))
    if a.cmd == "codex-audit":
        from . import codexaudit
        print(codexaudit.main(a))
        return
    if a.cmd == "discover-check":
        from . import discover
        print(discover.main_json(a))
        return
    if a.cmd == "picked-up":
        from . import pending
        print(json.dumps({"by": pending.picked_up(a.chat, a.message, a.since),
                          "sent": pending.last_said(a.chat, a.message, a.since)}, ensure_ascii=False))
        return
    if a.cmd == "reply-closed":
        from . import pending
        print(json.dumps({"by": pending.reply_closed(a.chat, a.message, a.until)}, ensure_ascii=False))
        return
    if a.cmd == "pending":
        from . import pending
        print(pending.main_json(a))
        return
    if a.cmd == "takeover":
        from . import pending
        if a.action != "list" and not a.chat_id:
            sys.exit("要给 chat_id")
        try:
            print(pending.takeover_json(a))
        except pending.TakeoverError as e:
            sys.exit(str(e))
        return
    if a.cmd == "run":
        from . import runs
        if a.action in ("show", "start", "end", "event") and not a.id:
            sys.exit("要给这一轮的 id")
        print(runs.main_json(a))
        return
    if a.cmd == "codex-memory":
        from . import codexmemory
        print(codexmemory.main_json(a))
        return
    if a.cmd == "workday":
        import datetime as _dt
        from . import workhours
        d = _dt.date.fromisoformat(a.date) if a.date else _dt.datetime.now(workhours.BJ).date()
        r = {"date": d.isoformat(), "workday": workhours.is_workday(d), "kind": workhours.day_kind(d)}
        if not workhours.is_known_year(d.year):
            r["note"] = f"{d.year} 年的放假安排还没写进 odo/workhours.py，按周一到周五算的"
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.cmd == "think":
        from . import owner, think
        try:
            print(json.dumps(think.save(a.to, owner.current(), intent=a.intent, confirmed_by=a.confirmed_by, checked=a.checked,
                                        kind=getattr(a, "kind", None), work=getattr(a, "work", None), must_self=getattr(a, "must_self", None), past=getattr(a, "past", None),
                                        need=a.need, block=a.block, unasked=a.unasked, say=a.say), ensure_ascii=False))
        except ValueError as e:
            _die(str(e))
        return
    if a.cmd == "review":
        from . import owner, review
        if owner.current() == "codex" and a.action not in ("list", "due", "fetch", "escalate"):
            if a.action not in ("approve", "drop") or not str(a.target or "").isdigit() or not review.may_decide(int(a.target)):
                print("复核由别的会话来做，代回 Codex 不能自己放行", file=sys.stderr)
                sys.exit(3)
        if a.action not in ("list", "due") and not a.target:
            _die("要给 oc_… 或编号")
        print(json.dumps(review.main(a), ensure_ascii=False, indent=1))
        return
    if a.cmd == "later":
        from . import later
        print(json.dumps(later.main(a), ensure_ascii=False, indent=1))
        return
    if a.cmd == "task-create":
        from . import tasks
        try:
            print(tasks.main(a))
        except ValueError as e:
            _die(str(e))
        return
    if a.cmd in ("report", "reports"):
        from . import reports
        print(reports.main(a))
        return
    if a.cmd in ("todo", "handoff"):
        from . import todos
        try:
            print(todos.handoff_main(a) if a.cmd == "handoff" else todos.main(a))
        except todos.TodoError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        return
    if a.cmd == "ability":
        from . import abilities
        try:
            print(abilities.main(a))
        except abilities.AbilityError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        return
    if a.cmd == "decision":
        from . import decisions
        try:
            print(decisions.main(a))
        except decisions.DecisionError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        _stale_refs(argv)
        return
    if a.cmd == "card-restyle":
        from . import cardrestyle
        print(json.dumps(cardrestyle.run(a.days, a.dry_run, a.only), ensure_ascii=False, indent=1))
        return
    if a.cmd == "dev":
        from . import devreq
        try:
            print(devreq.main(a))
        except devreq.DevError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
        return
    if a.cmd in ("digest", "history"):
        from . import digest
        print(digest.main_json(a))
        return
    if a.cmd == "emoji-usage":
        from . import emojiusage
        print(json.dumps(emojiusage.usage(a.date, a.days), ensure_ascii=False, indent=1))
        return
    if a.cmd == "codex-health":
        from . import codexhealth
        print(codexhealth.main(a))
        return
    if a.cmd == "codex-reply":
        from . import codexreply
        codexreply.main(a)
        return
    if a.cmd == "serve":
        from .web import serve
        serve(a.port, a.open, ws=not a.no_ws, mirror=a.mirror)
        return
    if a.cmd == "thinking":
        reactions.sweep()
        if a.action == "list":
            r = reactions.active()
        elif not a.message_id:
            _die("thinking start/stop 需要 message_id")
        elif a.action == "start":
            try:
                rid = reactions.start(a.message_id, flow=a.flow, timeout=a.timeout, emoji=a.emoji, kind=a.kind, silent=a.silent)
            except reactions.Claimed as e:  # 另一个会话已经在回这条（reactions.start）
                print(str(e), file=sys.stderr)
                sys.exit(3)
            r = {"message_id": a.message_id, "started": bool(rid), "already": rid is None}
        else:
            r = {"message_id": a.message_id, "stopped": reactions.stop(a.message_id, a.stop_reason)}
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd in ("react", "ack", "done", "edit-note"):   # 默认不说话的群（silentgroup.py）：先看能不能贴、能不能改
        from . import silentgroup
        try:
            (silentgroup.gate_edit if a.cmd == "edit-note" else silentgroup.gate_react)(a.message_id)
        except send.SilentSend as e:
            print(str(e), file=sys.stderr)
            sys.exit(3)
    if a.cmd == "react":
        if a.emoji:
            emoji = reactions.vary(a.message_id, a.emoji)   # 同组里换着用（emojipick）
            rid = reactions.react(a.message_id, emoji)
            r = {"message_id": a.message_id, "emoji": emoji, "added": bool(rid)}
        else:
            msg = store.db().execute("SELECT msg_type, content FROM messages WHERE message_id=?",
                                     (a.message_id,)).fetchone()
            text = reactions.message_text(*msg) if msg else ""
            r = {"message_id": a.message_id, "emoji": reactions.react_emotion(a.message_id, text), "text": text}
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "ack":
        r = {"message_id": a.message_id, "emoji": reactions.ack(a.message_id, a.emoji)}
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "done":
        print(json.dumps({"message_id": a.message_id, "emoji": reactions.done(a.message_id, a.emoji)}, ensure_ascii=False, indent=1))
        return
    if a.cmd == "edit-note":
        from . import review
        try:
            review.check_edit(a.message_id)
        except review.ReviewHeld as e:
            print(str(e), file=sys.stderr)
            sys.exit(3)
        if a.card_file:  # 带表格的卡片补一格：改原卡片、不另发
            raw = _spoken_raw(open(a.card_file, encoding="utf-8").read())
            r0 = store.db().execute("SELECT chat_id FROM sends WHERE message_id=?", (a.message_id,)).fetchone()
            _card_gate(a, json.loads(raw), r0[0] if r0 else None)
            print(json.dumps(send.edit_card(a.message_id, raw, a.flow), ensure_ascii=False, indent=1))
            return
        text = a.text
        if a.text_file:
            text = sys.stdin.read() if a.text_file == "-" else open(a.text_file, encoding="utf-8").read()
        mood = "" if a.mood == "none" else a.mood
        r0 = store.db().execute("SELECT chat_id FROM sends WHERE message_id=?", (a.message_id,)).fetchone()
        _style_gate(a, text, r0[0] if r0 else None)
        print(json.dumps(send.edit_note(a.message_id, text, a.flow, a.footnote, a.identity, mood), ensure_ascii=False, indent=1))
        return
    if a.cmd == "urgent":
        from . import urgent
        try:
            r = urgent.urgent(a.message, a.reason, user=a.user, flow=a.flow)
        except urgent.UrgentError as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.cmd == "leave":
        from . import leave
        sys.exit(leave.main(a))
    if a.cmd == "chat-rename":
        from . import chatrename
        try:
            r = chatrename.rename(a.chat_id, a.name, a.flow)
        except (ValueError, FeishuError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.cmd == "chat-avatar":
        from . import chatrename
        try:
            r = chatrename.set_avatar(a.chat_id, a.image, a.flow)
        except (ValueError, OSError, FeishuError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.cmd == "chat-create":
        from . import chatcreate
        try:
            r = chatcreate.create(a.name, a.member, a.flow, a.bot)
        except (ValueError, FeishuError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.cmd == "recall":
        try:
            r = send.recall(a.message_id, a.flow, a.reason, a.force)
        except send.RecallHeld as e:
            print(str(e), file=sys.stderr)
            sys.exit(3)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "choice":
        try:
            r = (choices.wait_choice(a.message_id, a.wait, receipt=a.receipt) if a.wait
                 else choices.get_choice(a.message_id, receipt=a.receipt))
        except choices.ReceiptError as e:
            p.exit(1, f"无法核验回执：{e}\n")
        choices.mark_seen(r)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "confirm-all":
        from . import confirmall
        code, out = confirmall.main(a)
        print(out, file=sys.stderr if code else sys.stdout)
        sys.exit(code)
    if a.cmd == "query":
        r = userauth.wait_query(a.id, a.wait) if a.wait else userauth.get_query(a.id)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "query-result":
        text = a.conclusion
        if a.conclusion_file:
            text = sys.stdin.read() if a.conclusion_file == "-" else open(a.conclusion_file, encoding="utf-8").read()
        print(json.dumps({"message_id": userauth.send_query_result(a.id, text, a.title)}, ensure_ascii=False))
        return
    if a.cmd == "who":
        from . import todos
        asker = a.asker
        if asker and not asker.startswith("ou_"):
            asker, _, _ = todos.resolve_person(asker)
        hits = todos.find_people(a.name, asker=asker)
        if not hits:
            note = "通讯录里没有，再请对方转名片或给全名"
        elif len(hits) > 1:
            note = (f"叫这个名字的有 {len(hits)} 个，按部门跟这件事对（职称不可靠，找采购就找采购部的），"
                    "same_team 是跟指路的人同组的；对得上唯一一个才去找，拿不准就问指路的人是哪个部门的")
        else:
            note = "只有一个，但部门跟这件事明显对不上时先问指路的人一句"
        print(json.dumps({"query": a.name, "count": len(hits), "people": hits, "note": note}, ensure_ascii=False, indent=1))
        return
    if a.cmd == "sheet-update":
        from . import sheetupdate
        code, out = sheetupdate.main(a)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        if code:
            sys.exit(code)
        return
    if a.cmd == "meeting":
        from . import meetings
        code, out = meetings.main(a)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        if code:
            sys.exit(code)
        return
    if a.cmd == "msg-info":
        from . import msginfo
        msginfo.main(a)
        return
    if a.cmd == "roster":
        from . import agentroster
        agentroster.main(a)
        return
    if a.cmd == "chat-bots":
        from . import chatbots
        chatbots.main(a)
        return
    if a.cmd == "bot-line":
        from . import botline
        try:
            botline.main(a)
        except (ValueError, FeishuError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        return
    if a.cmd == "bot-search":
        from . import agentdir
        agentdir.main(a)
        return
    if a.cmd == "watch-probe":
        from . import watchprobe
        watchprobe.main(a)
        return
    if a.cmd == "chat-todo":
        from . import chattodo
        try:
            if a.status:
                r = chattodo.status(a.user)
            elif a.link_sent:
                r = chattodo.mark_link_sent(a.user)
            elif a.read:
                r = chattodo.read(a.user, a.reason, a.flow, a.identity or chattodo.IDENTITY, a.day)
            else:
                if not a.file:
                    raise chattodo.SheetError("要写事项就给 --file")
                items = json.load(sys.stdin if a.file == "-" else open(a.file, encoding="utf-8"))
                r = chattodo.sync(a.user, items, a.reason, a.flow, a.identity or chattodo.IDENTITY, a.day,
                                  a.scanned_until, a.dry_run)
        except chattodo.NeedAuth as e:
            print(json.dumps({"status": "waiting_auth", "message": str(e)}, ensure_ascii=False))
            sys.exit(2)
        except (chattodo.SheetError, chattodo.FeishuError, ValueError) as e:
            print(json.dumps({"status": "failed", "message": str(e)}, ensure_ascii=False))
            sys.exit(1)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if r.get("status") != "failed" else 1)
    if a.cmd in ("sheet-fill", "sheet-write", "sheet-copy", "sheet-copy-col"):
        from . import usersheet
        try:
            if a.cmd == "sheet-fill":
                items = json.load(sys.stdin if a.file == "-" else open(a.file, encoding="utf-8"))
                r = usersheet.fill(a.user, a.spreadsheet, a.sheet, a.key_column, a.column, items, a.reason, a.flow, a.dry_run)
            elif a.cmd == "sheet-copy":
                from . import sheetcopy
                r = sheetcopy.copy_sheets(a.user, a.url, a.name, a.message, a.reason, a.flow, a.identity, a.dry_run)
            elif a.cmd == "sheet-write":
                spec = json.load(sys.stdin if a.file == "-" else open(a.file, encoding="utf-8"))
                r = usersheet.write_private_spreadsheet(
                    a.user, spec.get("title"), spec.get("sheets"), a.reason, a.flow,
                    spreadsheet_token=spec.get("spreadsheet_token"), identity=a.identity)
            else:
                r = usersheet.copy_column(
                    a.user, a.src_spreadsheet, a.src_sheet, a.dst_spreadsheet, a.dst_sheet,
                    a.key_column, a.column, a.reason, a.flow,
                    dst_key_column=a.dst_key_column, dst_value_column=a.dst_column, dry_run=a.dry_run)
        except usersheet.NeedAuth as e:
            print(json.dumps({"status": "waiting_auth", "message": str(e)}, ensure_ascii=False))
            sys.exit(2)
        except usersheet.SheetError as e:
            print(json.dumps({"status": "failed", "message": str(e)}, ensure_ascii=False))
            sys.exit(1)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "secret-card":
        from . import secretcard, vault
        try:
            if a.status:
                print(json.dumps(secretcard.status(a.key, a.name), ensure_ascii=False))
                return
            if a.copy:
                print(json.dumps(secretcard.copy(a.key, a.name), ensure_ascii=False))
                return
            if not a.to:
                sys.exit("要给 --to（填口令的人，本人 open_id）")
            r = secretcard.send_card(a.to, a.key, reply_to=a.reply_to, body=a.body, identity=a.identity, name=a.name)
        except vault.VaultError as e:
            sys.exit(str(e))
        print(json.dumps({"message_id": r.get("message_id")}, ensure_ascii=False))
        return
    if a.cmd == "base-build":
        from . import basebuild
        try:
            r = basebuild.run(a)
        except basebuild.ERRORS as e:
            print(json.dumps({"status": "failed", "message": str(e)[:600], **getattr(e, "extra", {})}, ensure_ascii=False, indent=1))
            sys.exit(1)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if r["status"] != "failed" else 1)
    if a.cmd == "doc-publish":
        from . import docpublish
        md = sys.stdin.read() if a.body_file == "-" else open(a.body_file, encoding="utf-8").read()
        try:
            print(json.dumps(docpublish.publish(a.title, md, a.doc, a.share_to), ensure_ascii=False))
        except (FeishuError, ValueError) as e:
            p.exit(1, f"文档没发布：{e}\n")
        return
    if a.cmd == "chat-pack":
        from . import chatpack
        try:
            r = chatpack.run(a)
        except (FeishuError, ValueError, OSError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if r.get("status") == "done" and (r.get("sent") or {}).get("code", 0) == 0 else 1)
    if a.cmd == "make-docx":
        from . import makedocx
        md = open(a.markdown, encoding="utf-8").read()
        print(json.dumps(makedocx.build(md, a.out, title=a.title, base_dir=os.path.dirname(os.path.abspath(a.markdown))), ensure_ascii=False))
        return
    if a.cmd == "web-read":
        from . import webread
        if a.stop:
            print(json.dumps(webread.stop(), ensure_ascii=False))
            return
        if not a.url:
            sys.exit("要给网址")
        print(json.dumps(webread.read(a.url, wait_texts=a.wait_text, timeout=a.timeout, js=a.js, screenshot=a.screenshot,
                                      max_chars=a.max_chars, wait_gone=a.wait_gone, fill=a.fill, click=a.click),
                         ensure_ascii=False, indent=1))
        return
    if a.cmd == "msg-file":
        from . import msgimage
        notes = []
        try:
            paths = msgimage.download_files(a.message_id, notes=notes)
        except Exception as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print("\n".join(paths))
        for n in notes:
            print(f"注意：{n}", file=sys.stderr)
        return
    if a.cmd == "doc-media":
        from . import docmedia
        try:
            r = docmedia.fetch(a)
        except (FeishuError, ValueError, OSError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if all("path" in x for x in r) else 1)
    if a.cmd == "drive-file":
        from . import drivefile
        if not (a.url or a.token):
            print("错误：要给 --url（…/file/…）或 --token", file=sys.stderr)
            sys.exit(2)
        try:
            r = drivefile.fetch(a)
        except (FeishuError, ValueError, OSError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        sys.exit(0 if "path" in r else 1)
    if a.cmd == "doc-export":
        from . import docexport
        if not (a.url or (a.token and a.type)):
            print("错误：要给 --url，或者 --type 加 --token", file=sys.stderr)
            sys.exit(2)
        try:
            r = docexport.fetch(a)
        except (FeishuError, ValueError, OSError) as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        if r.get("status") == "not_applicable":   # 飞书认不出本人、又不是协作者：正常答复，留一笔（runs.not_applicable）
            from . import runs
            runs.not_applicable(r.get("error") or "认不出本人，读不了")
            sys.exit(0)
        sys.exit(0 if "path" in r else 1)
    if a.cmd == "msg-image":
        from . import msgimage
        try:
            if a.user:
                from . import chatpack
                paths = chatpack.fetch_images(a.user, a.message_id, a.reason, a.flow, a.identity, a.requested_by)
            else:
                paths = msgimage.download(a.message_id)
        except Exception as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        print("\n".join(paths) if paths else "这条消息里没有图片")
        return
    if a.cmd in ("usermail", "usermail-attachment"):
        from . import usermail
        if a.cmd == "usermail-attachment":
            a.mail_cmd = "attachment"
        code, out = usermail.main(a)
        print(out, file=sys.stderr if code else sys.stdout)
        sys.exit(code)
    if a.cmd == "auth-card":
        import os
        if os.environ.get("ODO_DRY_RUN"):
            print(json.dumps({"dry_run": "空跑：不发卡片"}, ensure_ascii=False))
            sys.exit(4)
        try:
            print(json.dumps(userauth.resend_card(a.to, a.what, a.reason, a.identity, a.flow), ensure_ascii=False))
        except FeishuError as e:
            print(f"错误：{e}", file=sys.stderr)
            sys.exit(2)
        return
    if a.cmd == "mail-connect":
        from . import usermail
        code, out = usermail.main(a)
        print(out, file=sys.stderr if code else sys.stdout)
        sys.exit(code)
    if a.cmd in ("knowledge", "knowledge-read"):
        if a.cmd == "knowledge":
            r = knowledge.search(a.user, a.query, a.reason, a.flow, a.identity, a.requested_by, a.limit,
                                 not a.no_messages, a.exclude, a.message_limit, a.ask_auth)
        else:
            try:
                r = knowledge.read(a.user, a.reason, a.flow, a.identity, a.url, a.type, a.token, a.sheet, a.keyword,
                                   a.requested_by, a.max_chars, a.title)
            except ValueError as e:
                print(json.dumps({"status": "refused", "message": str(e)}, ensure_ascii=False))
                sys.exit(1)
        if a.wait and r and r["status"] == "waiting_auth":
            r = userauth.wait_query(r["id"], a.wait)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        if r and r["status"] == "not_applicable":   # 飞书认不出本人、又不是协作者：正常答复，留一笔（runs.not_applicable）
            from . import runs
            runs.not_applicable(r.get("error") or "认不出本人，读不了")
        return
    if a.cmd == "user-scan":
        from . import userscan
        if a.message:
            r = userscan.fetch_messages(a.user, a.message, a.reason, a.flow, a.identity, a.requested_by)
        else:
            r = userscan.scan(a.user, a.reason, a.flow, a.identity, a.hours, a.start, a.end, a.max_chats, a.per_chat,
                              a.requested_by, a.chat)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "user-search":
        r = userauth.user_search(a.user, a.query, a.reason, a.flow, a.identity, a.requested_by, a.start, a.end,
                                 a.from_ids, a.chat_ids, a.chat_type, a.limit, a.auto_send and not a.no_auto_send)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "bitable-update":
        import os
        user = a.user or os.environ.get("FEISHU_OWNER_OPEN_ID")
        if not user:
            _die("要给 --user，或设好 FEISHU_OWNER_OPEN_ID")
        if a.file == "-":
            raw = sys.stdin.read()
        else:
            with open(a.file, encoding="utf-8") as f:
                raw = f.read()
        r = userbitable.user_bitable_update(user, a.app, a.table, json.loads(raw), a.reason, a.flow, a.identity,
                                            a.requested_by, a.table_name, a.notice, a.settle, a.offer_autofill, a.said, a.asked)
        if a.wait and r["status"] not in userbitable.FINAL:
            r = userbitable.wait_write(r["id"], a.wait)
        print(json.dumps(_brief_write(r), ensure_ascii=False, indent=1))
        return
    if a.cmd == "bitable-add":
        if a.file == "-":
            raw = sys.stdin.read()
        else:
            with open(a.file, encoding="utf-8") as f:
                raw = f.read()
        r = userbitable.user_bitable_add(a.user, a.app, a.table, json.loads(raw), a.unique.replace("，", ",").split(","),
                                         a.reason, a.flow, a.identity, a.requested_by, a.table_name, a.notice, a.settle, a.said, a.asked)
        if a.wait and r["status"] not in userbitable.FINAL:
            r = userbitable.wait_write(r["id"], a.wait)
        print(json.dumps(_brief_write(r), ensure_ascii=False, indent=1))
        return
    if a.cmd == "bitable-split":
        if a.dry_run:
            try:
                print(json.dumps(_brief_write({"plan": userbitable.preview_split(a.user, a.app, a.table, a.record, a.field)}), ensure_ascii=False, indent=1))
            except (ValueError, userbitable.WriteError) as e:
                _die(str(e))
            return
        r = userbitable.user_bitable_split(a.user, a.app, a.table, a.record, a.field, a.reason, a.flow, a.identity,
                                           a.requested_by, a.table_name, a.notice, a.settle)
        if a.wait and r["status"] not in userbitable.FINAL:
            r = userbitable.wait_write(r["id"], a.wait)
        print(json.dumps(_brief_write(r), ensure_ascii=False, indent=1))
        return
    if a.cmd == "bitable-delete":
        if a.file == "-":
            raw = sys.stdin.read()
        else:
            with open(a.file, encoding="utf-8") as f:
                raw = f.read()
        r = userbitable.user_bitable_delete(a.user, a.app, a.table, json.loads(raw), a.reason, a.flow, a.identity,
                                            a.requested_by, a.table_name, a.notice, a.settle)
        if a.wait and r["status"] not in userbitable.FINAL:
            r = userbitable.wait_write(r["id"], a.wait)
        print(json.dumps(_brief_write(r), ensure_ascii=False, indent=1))
        return
    if a.cmd == "lark":
        from . import larkrun
        sys.exit(larkrun.main(a))
    if a.cmd in ("bitable-workflows", "bitable-workflow-create", "bitable-workflow-update", "bitable-workflow-disable",
                 "bitable-workflow-status"):
        from . import userworkflow
        if a.cmd == "bitable-workflows":
            try:
                r = userworkflow.user_workflows(a.user, a.app, a.id)
            except ValueError as e:
                print(json.dumps({"status": "refused", "message": str(e)}, ensure_ascii=False))
                sys.exit(1)
        elif a.cmd == "bitable-workflow-status":
            r = userworkflow.wait(a.id, a.wait) if a.wait else userworkflow.get(a.id)
        else:
            try:
                if a.cmd == "bitable-workflow-disable":
                    r = userworkflow.user_workflow_disable(a.user, a.app, a.id, a.reason, a.flow, a.identity,
                                                           requested_by=a.requested_by)
                else:
                    raw = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
                    if a.cmd == "bitable-workflow-update":
                        r = userworkflow.user_workflow_update(a.user, a.app, a.id, json.loads(raw), a.describe, a.reason,
                                                              a.flow, a.identity, enable=not a.no_enable,
                                                              requested_by=a.requested_by)
                    else:
                        r = userworkflow.user_workflow_create(a.user, a.app, json.loads(raw), a.describe, a.reason,
                                                              a.flow, a.identity, enable=not a.no_enable,
                                                              requested_by=a.requested_by)
            except ValueError as e:
                print(json.dumps({"status": "refused", "message": str(e)}, ensure_ascii=False))
                sys.exit(1)
            if a.wait and r["status"] not in userworkflow.FINAL:
                r = userworkflow.wait(r["id"], a.wait)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    if a.cmd == "bitable-write":
        r = userbitable.wait_write(a.id, a.wait) if a.wait else userbitable.get_write(a.id)
        print(json.dumps(_brief_write(r), ensure_ascii=False, indent=1))
        return
    if a.cmd == "sync":
        r = sync.sync_all(a.full)
    elif a.cmd == "add-chat":
        r = {"chat_id": a.chat_id, "count": sync.add_chat(a.chat_id)}
    else:
        send.guard_repeats(not a.repeat)  # 防两个会话各报一遍同一件事（send.py「防重复发送」）
        from . import review
        # Claude 会话、Codex 应用里别的对话不直接对同事说话，交给 Codex（send.py）；只有主人本人和长期接管的私聊不拦
        send.guard_claude(True)
        send.pace(True)  # 连着发按字数留打字时间（send.typing_wait）
        try:
            d = _send(a)
        except (send.RepeatSend, review.ReviewHeld) as e:
            print(str(e), file=sys.stderr)
            sys.exit(3)
        except send.ThreadSend as e:
            print(str(e), file=sys.stderr)
            sys.exit(5)
        r = d if d.get("queued") or d.get("how") else {"message_id": d.get("message_id"), "chat_id": d.get("chat_id")}
        if getattr(a, "in_thread", False) and not d.get("queued"):
            r["thread_id"] = d.get("thread_id")
            if d.get("thread_warning"):
                r["warning"] = d["thread_warning"]
        if d.get("card_again"):
            r["card_again"] = d["card_again"]
    print(json.dumps(r, ensure_ascii=False, indent=1))


def _raw_body(a):
    if a.body_file:
        return sys.stdin.read() if a.body_file == "-" else open(a.body_file, encoding="utf-8").read()
    return a.body or ""


# ---- --later-min 只排自己想补充的话，回他问过的事不排 ----
# 防的是：对方连着问了两件，照「一次只说一件」把早查好的那件排到后面，他问完过了一刻钟才收到。
# 带 --reply-to 回的是对方发来的消息，就是在答他问过的事，延时不生效，照常发。
def _answers_user(reply_to):
    if not reply_to:
        return False
    r = store.db().execute("SELECT sender_type FROM messages WHERE message_id=?", (reply_to,)).fetchone()
    return bool(r) and r["sender_type"] == "user"


def _maybe_later(a, text=None, body=None):
    """--later-min N：排到 N 分钟后，返回排队结果；不用排就返回 None 照常发"""
    delay = getattr(a, "later_min", None)
    if not delay or _answers_user(a.reply_to):  # 回他问过的事不往后排
        return None
    from . import later, owner
    due = later.due_after(delay * 60)
    if due <= store.now() + 60:
        return None
    params = {k: getattr(a, k, None) for k in ("to_type", "flow", "reply_to", "uuid", "mood", "footnote", "identity", "title", "template", "with_card",
                                               "in_thread", "no_at")}
    params.update(text=text, body=body)
    rid = later.queue(a.cmd, a.to, params, due, owner.current(), (text or body or "").strip())
    return {"queued": rid, "due_at": later._bj(due),
            "note": f"排好了，北京时间 {later._bj(due)} 发出（#{rid}）；对方再来消息时可以 odo later --send-now {rid} 马上发"}


def _send(a):
    from . import consent, employment, forwork, nocontact, onemessage, ownership, review, shortreply, think
    nocontact.gate(a)   # 不主动找的人（nocontact.py 的名单）
    consent.gate(a, "\n".join(x for x in (getattr(a, k, None) for k in ("title", "text", "body")) if isinstance(x, str) and x))   # 替名单里的人找别人先经本人同意（consent.py）
    if a.cmd in review.BLOCKED or a.cmd in review.FILES:
        q = review.hold(a)
        if q:
            return q
    if a.cmd == "roster-post":
        from . import agentroster
        try:
            return agentroster.post(a)
        except ValueError as e:
            if isinstance(e, (send.RepeatSend, review.ReviewHeld)):
                raise
            print(f"没发：{e}", file=sys.stderr)
            sys.exit(5)
    if a.cmd == "send-choice":
        raw = _raw_body(a) if (a.body or a.body_file) else ""
        try:
            options = choices.parse_options(a.option, a.recommend)
        except ValueError as e:
            print(f"没发：{e}", file=sys.stderr)
            sys.exit(5)
        _choice_gate(a, raw, options)
        nocontact.gate(a, raw)
        employment.gate(a)
        forwork.gate(a, "\n".join([a.title or "", raw, *(a.option or [])]))
        ownership.gate(a, "\n".join([a.title or "", raw, *(a.option or [])]))
        q = review.hold(a, body=raw)
        if q:
            return q
        body = _body(a, raw) if raw else []
        d = choices.send_choice_card(a.to, a.title, body, options, a.identity, a.flow, a.to_type, a.template,
                                     a.allow, a.notify_url, a.uuid, a.reply_to, multi=a.multi)
        if not a.multi:
            choices.mark_codex(d)
    elif a.cmd == "send-card":
        raw = _raw_body(a)
        _style_gate(a, "\n".join(x for x in _body(a, raw) if x != "---"))
        onemessage.gate(a, "\n".join([a.title or "", raw]))
        nocontact.gate(a, raw)
        think.gate(a, raw)
        employment.gate(a)
        forwork.gate(a, "\n".join([a.title or "", raw]))
        ownership.gate(a, "\n".join([a.title or "", raw]))
        q = review.hold(a, body=raw) or _maybe_later(a, body=raw)
        if q:
            return q
        d = send.send_card(a.to, a.title, _body(a, raw), a.identity, a.flow, a.template, a.to_type, a.uuid, a.reply_to,
                            _mood(a))
    elif a.cmd == "send-note":
        text = a.text if a.text is not None else (
            sys.stdin.read() if a.text_file == "-" else open(a.text_file, encoding="utf-8").read())
        if a.in_thread:   # 回不了的先说，别排了队才发现
            send.thread_target(a.to, a.reply_to)
        with send.replacing(a.update or []):
            _style_gate(a, text)
        onemessage.gate(a, text)
        if not a.update:
            _self_fix_gate(a, text)
        nocontact.gate(a, text)
        from . import devcard
        card_owed = devcard.gate(a, text)
        if getattr(a, "with_card", None):
            try:   # 卡点过了、不在这个会话：话也先别发，按实际情况重说
                choices.check_again(a.with_card, a.to)
            except choices.CardAgainError as e:
                print(f"没发：{e}", file=sys.stderr)
                sys.exit(6)
        think.gate(a, text)
        employment.gate(a)
        forwork.gate(a, text)
        ownership.gate(a, text)
        shortreply.gate(a, text)   # 放最后：它只提醒一次，前面的检查改完字再看长短
        q = review.hold(a, text=text) or (None if a.update else _maybe_later(a, text=text))
        if q:
            return q
        if a.update:
            try:
                return onemessage.update(a, text)
            except onemessage.OneMessageError as e:
                print(str(e), file=sys.stderr)
                sys.exit(5)
        d = send.send_note(a.to, text, a.flow, a.footnote, a.identity, a.to_type, a.uuid, a.reply_to, _mood(a),
                           at=None if getattr(a, "no_at", False) else "auto", in_thread=a.in_thread)
        if getattr(a, "with_card", None):
            c = choices.card_again(a.with_card, a.to, a.to_type, a.flow)
            d = {**d, "card_again": c.get("message_id")} if c.get("message_id") else {**d, "card_again_skipped": c.get("skipped")}
        if card_owed:
            d = {**d, "dev_card": card_owed}
    elif a.cmd == "send-image":
        from .feishu import client
        key = client().upload_image(a.image)
        d = send.send_message(a.to, "image", json.dumps({"image_key": key}), None, a.flow, a.to_type, a.uuid, a.reply_to)
    elif a.cmd == "send-file":
        import os
        from . import bigfile
        from .feishu import client
        if not a.drive_token and not a.attach:
            raise ValueError("要给 --attach")
        if not a.drive_token and bigfile.is_big(a.attach):
            a.name = a.name or a.attach_name or os.path.basename(a.attach)
            a.drive_size, a.drive_token = str(os.path.getsize(a.attach)), bigfile.upload(a.attach, a.name)
        if a.drive_token:
            return bigfile.send(a)
        name = a.name or a.attach_name or os.path.basename(a.attach)
        key = client().upload_file(a.attach, name)
        d = send.send_message(a.to, "file", json.dumps({"file_key": key}), None, a.flow, a.to_type, a.uuid, a.reply_to)
        d = {**d, **send.replace_old_file(d.get("message_id"), name, a.flow, keep=getattr(a, "keep_old", False))}
    elif a.cmd == "send-text":
        nocontact.gate(a, a.text)
        _style_gate(a, a.text)
        onemessage.gate(a, a.text)
        _self_fix_gate(a, a.text)
        forwork.gate(a, a.text)
        q = review.hold(a, text=a.text)
        if q:
            return q
        d = send.send_text(a.to, a.text, a.flow, a.identity, a.to_type, a.uuid, a.reply_to, _mood(a))
    else:
        raw = _spoken_raw(sys.stdin.read() if a.content_file == "-" else open(a.content_file, encoding="utf-8").read())
        card = json.loads(raw)
        if a.msg_type == "interactive":
            _card_gate(a, card)
        d = send.send_message(a.to, a.msg_type, raw, a.identity, a.flow, a.to_type, a.uuid, a.reply_to,
                              _mood(a))
    return d


if __name__ == "__main__":
    main()
