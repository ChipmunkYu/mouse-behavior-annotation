#!/usr/bin/env bash
# 本次L1发布：复用release.sh准备自包含候选，单独激活，不重启后端。
set -Eeuo pipefail
set +x
umask 077
export PYTHONDONTWRITEBYTECODE=1
MODE=${1:?prepare or activate}
ROOT=/opt/mouse-annotation
OLD=$ROOT/releases/120c640e18d560e1118f644749393edcadee0087
WORK=/data/mouse-annotation/candidates/task-shortcuts-20261207-a1
test "$(id -un)" = jinghan
test "$(readlink -f "$ROOT/current")" = "$OLD"

case "$MODE" in
prepare)
    COMMIT=${2:?full commit required}
    [[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
    NEW=$ROOT/releases/$COMMIT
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
    (
        cd "$NEW/backend"
        .venv/bin/python -B scripts/media_preflight.py --env-file /home/jinghan/.config/mouse-annotation/backend.env
    )
    test -r "$NEW/backend/app/database_observability.py"
    test -r "$NEW/frontend/dist/index.html"
    test "$(readlink -f "$ROOT/current")" = "$OLD"
    printf '%s\n' "$COMMIT" > "$WORK/PREPARED"
    echo "TASK_SHORTCUTS_PREPARED commit=$COMMIT"
    ;;
activate)
    COMMIT=$(cat "$WORK/PREPARED")
    [[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
    NEW=$ROOT/releases/$COMMIT
    test ! -e "$WORK/activation_receipt.json"
    test -r "$NEW/frontend/dist/index.html"
    PID=$(systemctl show mouse-annotation.service -p MainPID --value)
    test "$PID" -gt 0
    rollback() {
        trap - ERR INT TERM
        ln -s "$OLD" "$ROOT/current.task-shortcuts-rollback.$$"
        mv -Tf "$ROOT/current.task-shortcuts-rollback.$$" "$ROOT/current"
        echo "TASK_SHORTCUTS_ROLLED_BACK" >&2
        exit 1
    }
    trap rollback ERR INT TERM
    ln -s "$NEW" "$ROOT/current.task-shortcuts-next.$$"
    mv -Tf "$ROOT/current.task-shortcuts-next.$$" "$ROOT/current"
    test "$(readlink -f "$ROOT/current")" = "$NEW"
    python3 -B - "$WORK" "$NEW" "$PID" <<'PY'
from pathlib import Path
import json, re, subprocess, sys
from datetime import datetime, timezone
work, release = map(Path, sys.argv[1:3])
def fetch(path):
    return subprocess.check_output(['curl', '--fail', '--silent', '--show-error',
        '--connect-timeout', '3', '--max-time', '10', '--resolve',
        'jerrylab.xyz:443:127.0.0.1', 'https://jerrylab.xyz' + path])
html = fetch('/')
assert b'id="root"' in html
assert b'id="root"' in fetch('/login')
paths = re.findall(r'(?:src|href)="(/assets/[^" ]+\.(?:js|css))"', html.decode())
assert any(p.endswith('.js') for p in paths) and any(p.endswith('.css') for p in paths)
scripts = []
for path in paths:
    assert '..' not in path
    data = fetch(path)
    assert data == (release / 'frontend/dist' / path.lstrip('/')).read_bytes(), path
    if path.endswith('.js'):
        scripts.append(data.decode())
script = '\n'.join(scripts)
assert '批量选中' in script and '下一个待判断' in script and 'batch-size-select' in script
pid = int(subprocess.check_output(['systemctl', 'show', 'mouse-annotation.service', '-p', 'MainPID', '--value']))
assert pid == int(sys.argv[3])
receipt = dict(status='active', commit=release.name, previous_release='120c640e18d560e1118f644749393edcadee0087',
    activated_at=datetime.now(timezone.utc).isoformat(), homepage_verified=True, login_verified=True,
    static_assets_verified=True, feature_strings_verified=True, assets=paths, backend_pid=pid,
    backend_restarted=False, production_data_modified=False, browser_interaction_verified=False)
(work / 'activation_receipt.json').write_text(json.dumps(receipt, indent=2))
PY
    trap - ERR INT TERM
    echo "TASK_SHORTCUTS_ACTIVATED commit=$COMMIT backend_pid=$PID"
    ;;
*) echo 'expected prepare or activate' >&2; exit 2 ;;
esac
