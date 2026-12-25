#!/usr/bin/env bash
set -euo pipefail
EXPECTED_BRANCH="work/channel-whitelist"
CURRENT_BRANCH="$(git branch --show-current)"
if [[ "$CURRENT_BRANCH" != "$EXPECTED_BRANCH" ]]; then
  echo "拒绝执行：只允许分支 $EXPECTED_BRANCH，当前为 $CURRENT_BRANCH" >&2
  exit 2
fi
python -m compileall -q .
python -m unittest discover -s tests -v
docker compose build
echo "本地检查和构建完成；本脚本不会执行 git push。"
