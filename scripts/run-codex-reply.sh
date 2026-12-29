#!/bin/zsh
# Codex 代回：每 15 秒看一次待回的私聊、群里该接的、到点的在办和定时任务，交给 Codex 处理。launchd 拉起。
set -e
source "$(dirname "$0")/_env.sh"
echo "=== start $(date) ==="
exec "$PY" -m odo codex-reply "$@"
