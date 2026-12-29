# 双机模式（可选）

默认单机：`serve` 和 `codex-reply` 都在你的 Mac 上，不用看这份。

想让飞书长连接、发送队列、会话库跑在一台常开的服务器上、Mac 只跑 Codex 代回时，在服务器上：

1. 把仓库的 `odo/`、`agents/` 拷到这个目录（和 `compose.yml` 同级）。
2. 这个目录放 `odo.env`：飞书凭证四项，加 `ODO_HUB=1` 和 `ODO_HUB_TOKEN=<一串随机字符>`。
   - 开了第二批用户权限（`deploy/feishu/scopes-L2.json`，发版以后）的，再加 `ODO_SCOPES_L2=1`；lark-cli 镜像里已经装好（x86 和 ARM 的服务器都行）。
3. `docker compose up -d --build`。数据在 `./data`。更新前先 `python3 backup_db.py ./data` 备份一份库（在线备份、查完整性，旧备份按天清）。

Mac 的 `~/.config/feishu/<slug>.env` 里加 `ODO_HUB_URL=http://<服务器>:18765` 和同一个 `ODO_HUB_TOKEN`，本机的 `python3 -m odo …` 会自动转到服务端执行。本机改了代码，照第 1、3 步更新服务端；临时只在本机跑某条命令加 `ODO_LOCAL=1`。
