#!/bin/zsh
# 后台服务：飞书长连接、消息同步、授权回调、延迟发送、撤 Typing。launchd 拉起。
set -e
source "$(dirname "$0")/_env.sh"
echo "=== start $(date) ==="
exec "$PY" -m odo serve --port "${ODO_PORT:-8765}"
