#!/usr/bin/env bash
# 仅准备release，不切换、不停服、不写生产DB。
set -Eeuo pipefail
COMMIT=${1:?full commit required}
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
ROOT=/opt/mouse-annotation
OLD=$ROOT/releases/cbc0d227c11a8e4e8a6459859112e3b8b9ab0b17
WORK=/data/mouse-annotation/candidates/display-aspect-production-20261121-a1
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
export npm_config_offline=true
export npm_config_audit=false
export npm_config_fund=false
export VITE_API_BASE=/api
bash "$WORK/prepare-release.sh" "$COMMIT" "$WORK/code.bundle"
NEW=$ROOT/releases/$COMMIT
(
    cd "$NEW/backend"
    .venv/bin/python -B scripts/media_preflight.py --env-file /home/jinghan/.config/mouse-annotation/backend.env
)
"$NEW/backend/.venv/bin/python" -B "$NEW/deploy/operations/repair_display_names.py" plan
printf '%s\n' "$COMMIT" > "$WORK/PREPARED"
echo "DISPLAY_ASPECT_PREPARED commit=$COMMIT"
