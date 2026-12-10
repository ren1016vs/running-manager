#!/usr/bin/env bash
set -euo pipefail

cd /Users/sakaguchiren/projects/running-manager

python3 scripts/sync_calendar.py --pull
python3 scripts/sync_and_build.py

if grep -rn "歯科\|飲み会\|あや鶏\|サーティワン\|坂口" docs/ plans/ plan/ >/dev/null 2>&1; then
  echo "PRIVACY_CHECK_FAILED" >&2
  exit 1
fi

git add docs/ plans/ plan/
if [ -f scripts/auto_update.sh ]; then
  git add scripts/auto_update.sh
fi

if git diff --cached --quiet; then
  echo "NO_CHANGES"
  exit 0
fi

git commit -m "chore: ランニングデータ自動更新 ($(date +%Y-%m-%d))"
git push
