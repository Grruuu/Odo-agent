# 启动脚本共用：找到仓库、读机器人的短名（slug）、加载凭证文件 ~/.config/feishu/<slug>.env。
# launchd 不读 ~/.zshenv，凭证要在这里自己加载。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${ODO_PYTHON:-/usr/bin/python3}"
SLUG="$(cd "$ROOT" && "$PY" -c 'from odo import botconfig; print(botconfig.SLUG)')"
ENV_FILE="${ODO_ENV_FILE:-$HOME/.config/feishu/$SLUG.env}"
if [ -f "$ENV_FILE" ]; then
  set -a; source "$ENV_FILE"; set +a
else
  echo "找不到凭证文件 $ENV_FILE（按 SETUP_FOR_AI.md 第 3 步生成）" >&2
  exit 1
fi
# PATH：Codex 的 MCP 常要 node；ODO_EXTRA_PATH 可以补自己的 nvm 路径
export PATH="${ODO_EXTRA_PATH:+$ODO_EXTRA_PATH:}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PYTHONUNBUFFERED=1
cd "$ROOT"
