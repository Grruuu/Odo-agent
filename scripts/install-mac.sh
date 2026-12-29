#!/bin/zsh
# 把 serve / codex-reply / keepawake 装成本机 launchd 服务（登录后自启、挂了自动拉起）。
#   bash scripts/install-mac.sh            装（已装的会重装）
#   bash scripts/install-mac.sh uninstall  卸
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SLUG="$(cd "$ROOT" && /usr/bin/python3 -c 'from odo import botconfig; print(botconfig.SLUG)')"
AGENTS="$HOME/Library/LaunchAgents"
mkdir -p "$AGENTS" "$HOME/Library/Logs/$SLUG"
chmod +x "$ROOT"/scripts/run-*.sh
for name in serve codex-reply keepawake; do
  label="com.$SLUG.$name"
  plist="$AGENTS/$label.plist"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$plist"
  [ "$1" = "uninstall" ] && { echo "卸了 $label"; continue; }
  sed -e "s|__ROOT__|$ROOT|g" -e "s|__SLUG__|$SLUG|g" -e "s|__HOME__|$HOME|g" "$ROOT/deploy/mac/templates/$name.plist" > "$plist"
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "装好 $label"
done
[ "$1" = "uninstall" ] || echo "日志在 ~/Library/Logs/$SLUG/。改了代码后重启：launchctl kickstart -k gui/$(id -u)/com.$SLUG.codex-reply"
