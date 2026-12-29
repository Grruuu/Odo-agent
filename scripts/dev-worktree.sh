#!/bin/bash
# 开发隔离 worktree 管理：
# 本机的 codex-reply 常驻直接跑在仓库主目录（main），在主目录切分支或大改会影响代回和它的自动提交；
# 几个开发会话都在主目录改，还会互相盖暂存区。改 odo/、agents/、tests/ 的代码用本脚本在
# <仓库上一级>/.<仓库名>-worktrees/<分支> 建独立目录（ODO_WORKTREE_BASE 可改）。只改 codex/ 手册、考题、文档的照常在主目录改。
#
# 用法：
#   bash scripts/dev-worktree.sh new <分支名> [基线分支，默认 main]
#   bash scripts/dev-worktree.sh land <分支名>   # 接到最新 main 后面、快进合回 main、删掉 worktree 和分支
#   bash scripts/dev-worktree.sh list
#   bash scripts/dev-worktree.sh rm <分支名>
set -euo pipefail

ODO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WT_BASE="${ODO_WORKTREE_BASE:-$(dirname "$ODO_ROOT")/.$(basename "$ODO_ROOT")-worktrees}"

cmd="${1:-help}"
case "$cmd" in
  new)
    branch="${2:-}"
    base="${3:-main}"
    if [ -z "$branch" ]; then
      echo "用法: bash scripts/dev-worktree.sh new <分支名> [基线分支]" >&2
      exit 2
    fi
    safe="${branch//\//-}"
    dir="$WT_BASE/$safe"
    mkdir -p "$WT_BASE"
    if [ -d "$dir" ]; then
      echo "目录已存在：$dir" >&2
      exit 1
    fi
    if git -C "$ODO_ROOT" show-ref --verify --quiet "refs/heads/$branch"; then
      git -C "$ODO_ROOT" worktree add "$dir" "$branch"
    else
      git -C "$ODO_ROOT" worktree add -b "$branch" "$dir" "$base"
    fi
    echo ""
    echo "已建好隔离开发目录：$dir"
    echo "提示：在这个目录里开发、测试、提交都不影响 $ODO_ROOT 上正在跑的 codex-reply；跑单测带上 PYTHONPATH=. ，不然载入的是主目录的代码。"
    echo "      改完提交后跑 bash $ODO_ROOT/scripts/dev-worktree.sh land $branch 合回 main。"
    ;;
  land)
    branch="${2:-}"
    if [ -z "$branch" ]; then
      echo "用法: bash scripts/dev-worktree.sh land <分支名>" >&2
      exit 2
    fi
    safe="${branch//\//-}"
    dir="$WT_BASE/$safe"
    [ -d "$dir" ] || { echo "没有这个 worktree：$dir" >&2; exit 1; }
    if [ -n "$(git -C "$dir" status --porcelain)" ]; then
      echo "$dir 里还有没提交的改动，先提交（或丢掉）再 land：" >&2
      git -C "$dir" status --short >&2
      exit 1
    fi
    # 代回会在主目录自动提交笔记，main 随时往前走：接到最新 main 后面再快进，快进不上就再接一次
    ok=
    for i in 1 2 3; do
      if ! git -C "$dir" rebase -q main; then
        git -C "$dir" rebase --abort 2>/dev/null || true
        echo "接到最新 main 后面时有冲突，没合。到 $dir 里 git rebase main 解决冲突、提交后再 land。" >&2
        exit 1
      fi
      if out=$(git -C "$ODO_ROOT" merge -q --ff-only "$branch" 2>&1); then ok=1; break; fi
      if echo "$out" | grep -q "would be overwritten"; then
        echo "主目录里别的会话没提交的改动和这次要合的文件撞了，没合（不要替它们提交或丢掉）：" >&2
        echo "$out" >&2
        echo "等那个会话提交了再 land。" >&2
        exit 1
      fi
      sleep 2
    done
    [ -n "$ok" ] || { echo "main 一直在动，三次都没快进上：$out" >&2; exit 1; }
    git -C "$ODO_ROOT" worktree remove "$dir"
    git -C "$ODO_ROOT" branch -q -d "$branch"
    echo "已合回 main（$(git -C "$ODO_ROOT" rev-parse --short HEAD)），worktree 和分支 $branch 已删。"
    echo "改了代回本机跑的代码：python3 -m odo codex-reply --restart；双机模式的服务端照 deploy/hub/README.md 更新。"
    ;;
  list)
    git -C "$ODO_ROOT" worktree list
    ;;
  rm)
    branch="${2:-}"
    if [ -z "$branch" ]; then
      echo "用法: bash scripts/dev-worktree.sh rm <分支名>" >&2
      exit 2
    fi
    safe="${branch//\//-}"
    dir="$WT_BASE/$safe"
    git -C "$ODO_ROOT" worktree remove "$dir"
    echo "已移除 worktree：$dir（分支 $branch 本身保留，不需要时可自行 git branch -d $branch）"
    ;;
  *)
    echo "用法："
    echo "  bash scripts/dev-worktree.sh new <分支名> [基线分支=main]"
    echo "  bash scripts/dev-worktree.sh land <分支名>"
    echo "  bash scripts/dev-worktree.sh list"
    echo "  bash scripts/dev-worktree.sh rm <分支名>"
    ;;
esac
