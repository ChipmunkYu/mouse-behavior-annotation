#!/usr/bin/env bash
# L2候选准备：固定提交、独立环境/前端构建、媒体预检与真实缺点原包。
set -Eeuo pipefail
COMMIT=${1:?full commit required}
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
ROOT=/opt/mouse-annotation
WORK=/data/mouse-annotation/candidates/optional-pose-20261206-a1
OLD=$ROOT/releases/0bd39de1c1fa64db812bb17ccc9d90c97d962b9e
test "$(id -un)" = jinghan
test "$(readlink -f "$ROOT/current")" = "$OLD"
test ! -e "$ROOT/releases/$COMMIT"
test -s "$WORK/code.bundle"
printf '%s\n' "$COMMIT" > "$WORK/commit.txt"
printf '%s\n' "$OLD" > "$WORK/old-release.txt"
python3 - "$WORK" <<'PY'
from pathlib import Path
import sys
work = Path(sys.argv[1])
source = Path('/home/jinghan/release.sh').read_text()
marker = '# ---- 第 8 步: 原子切换 current ----'
assert source.count(marker) == 1
(work / 'prepare-release.sh').write_text(source.split(marker)[0])
PY
export PIP_NO_INDEX=1
export PIP_FIND_LINKS=/data/mouse-annotation/candidates/export-cache-production-20261120-wheelhouse
export PIP_CONSTRAINT="$OLD/backend/constraints-py310-linux.txt"
export npm_config_offline=true npm_config_audit=false npm_config_fund=false VITE_API_BASE=/api
bash "$WORK/prepare-release.sh" "$COMMIT" "$WORK/code.bundle"
NEW=$ROOT/releases/$COMMIT
(
    cd "$NEW/backend"
    .venv/bin/python -B scripts/media_preflight.py --env-file /home/jinghan/.config/mouse-annotation/backend.env
    .venv/bin/python -B "$NEW/deploy/operations/check_optional_pose.py" --work "$WORK"
)
printf '%s\n' "$COMMIT" > "$WORK/PREPARED"
echo "OPTIONAL_POSE_PREPARED commit=$COMMIT"
