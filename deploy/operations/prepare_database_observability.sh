#!/usr/bin/env bash
# 仅准备固定提交的自包含候选；调用方使用nohup和timeout 900。
set -Eeuo pipefail
set +x
umask 077
export PYTHONDONTWRITEBYTECODE=1
COMMIT=${1:?full commit required}
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
ROOT=/opt/mouse-annotation
OLD=$ROOT/releases/1f82a5a8eef7743ffc0b1d3cc0dad0f02bef7c40
WORK=/data/mouse-annotation/candidates/db-connection-logs-20261207-a1
NEW=$ROOT/releases/$COMMIT
test "$(id -un)" = jinghan
test "$(readlink -f "$ROOT/current")" = "$OLD"
test ! -e "$NEW"
test ! -e "$WORK/PREPARED"
test -s "$WORK/code.bundle"
printf '%s\n' "$COMMIT" > "$WORK/commit.txt"
printf '%s\n' "$OLD" > "$WORK/old-release.txt"
python3 -B - "$WORK" <<'PY'
from pathlib import Path
import sys
source = Path('/home/jinghan/release.sh').read_text()
marker = '# ---- 第 8 步: 原子切换 current ----'
assert source.count(marker) == 1
(Path(sys.argv[1]) / 'prepare-release.sh').write_text(source.split(marker)[0])
PY
export PIP_NO_INDEX=1
export PIP_FIND_LINKS=/data/mouse-annotation/candidates/export-cache-production-20261120-wheelhouse
export PIP_CONSTRAINT="$OLD/backend/constraints-py310-linux.txt"
export npm_config_offline=true npm_config_audit=false npm_config_fund=false VITE_API_BASE=/api
(umask 022; bash "$WORK/prepare-release.sh" "$COMMIT" "$WORK/code.bundle")
test -f "$NEW/frontend/dist/index.html"
(
    cd "$NEW/backend"
    .venv/bin/python -B scripts/media_preflight.py --env-file /home/jinghan/.config/mouse-annotation/backend.env
    .venv/bin/python -u -B "$NEW/deploy/operations/check_database_observability.py" --work "$WORK"
)
test "$(readlink -f "$ROOT/current")" = "$OLD"
printf '%s\n' "$COMMIT" > "$WORK/PREPARED"
echo "DB_LOGGING_PREPARED commit=$COMMIT"
