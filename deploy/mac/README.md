# 在 Mac 上常驻

`bash scripts/install-mac.sh` 会按 `odo.config.json` 里的 `bot.slug` 装三个 launchd 用户服务（RunAtLoad + KeepAlive，挂了自动拉起）：

| 服务 | 做什么 |
|---|---|
| `com.<slug>.serve` | 后台服务：飞书长连接、消息同步、授权回调（`scripts/run-serve.sh`） |
| `com.<slug>.codex-reply` | Codex 代回（`scripts/run-codex-reply.sh`）。配了模型代理（`runtime.model_proxy`）时，先等代理连上再开始拉活 |
| `com.<slug>.keepawake` | `caffeinate -ims`：系统不睡眠，屏幕照常熄灭 |

凭证在 `~/.config/feishu/<slug>.env`，两个启动脚本自己加载（launchd 不读 `~/.zshenv`）。

```bash
python3 -m odo codex-reply --restart                         # 改了代码后重启代回：等正在跑的轮次跑完再退，命令马上返回（别用 kickstart -k：卡着等，60 秒后 launchd 强杀，跑一半的轮次只能下次启动接着办）
bash scripts/install-mac.sh uninstall                          # 全部卸掉
```

限制：开了 FileVault 又没开自动登录的 Mac，重启后要有人登录一次，这些服务才会起来。
