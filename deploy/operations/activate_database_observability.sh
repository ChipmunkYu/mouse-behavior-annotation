#!/usr/bin/env bash
# 用户交互激活；不迁移/维护DB，不恢复上传；失败则回滚代码并restart。
set -Eeuo pipefail
set +x
umask 077
WORK=/data/mouse-annotation/candidates/db-connection-logs-20261207-a1
ROOT=/opt/mouse-annotation
OLD=$ROOT/releases/1f82a5a8eef7743ffc0b1d3cc0dad0f02bef7c40
COMMIT=$(cat "$WORK/PREPARED")
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
NEW=$ROOT/releases/$COMMIT
test "$(id -un)" = jinghan
test -t 0
test "$(readlink -f "$ROOT/current")" = "$OLD"
test ! -e "$WORK/activation_receipt.json"
python3 -B - "$WORK/candidate-verification.json" <<'PY'
import json, sys
result = json.load(open(sys.argv[1]))
assert result['status'] == 'complete' and result['periodic_held_snapshot'] is True
PY
sudo -v
rollback() {
    trap - ERR INT TERM
    ln -s "$OLD" "$ROOT/current.db-log-rollback.$$"
    mv -Tf "$ROOT/current.db-log-rollback.$$" "$ROOT/current"
    sudo -n systemctl restart mouse-annotation.service
    exit 1
}
trap rollback ERR INT TERM
ln -s "$NEW" "$ROOT/current.db-log-next.$$"
mv -Tf "$ROOT/current.db-log-next.$$" "$ROOT/current"
sudo -n systemctl restart mouse-annotation.service
healthy=false
for attempt in {1..12}; do
    if curl --fail --silent --show-error --connect-timeout 3 --max-time 10 \
        --resolve jerrylab.xyz:443:127.0.0.1 https://jerrylab.xyz/api/health > "$WORK/health.json" \
        && python3 -B -c 'import json,sys; assert json.load(open(sys.argv[1])).get("status")=="ok"' "$WORK/health.json"; then
        healthy=true
        break
    fi
    sleep 2
done
test "$healthy" = true
curl --fail --silent --show-error --max-time 10 --resolve jerrylab.xyz:443:127.0.0.1 \
    https://jerrylab.xyz/ > "$WORK/homepage.html"
python3 -B - "$WORK/homepage.html" <<'PY'
from pathlib import Path
import re, subprocess, sys
html = Path(sys.argv[1]).read_text()
assert 'id="root"' in html
assets = re.findall(r'(?:src|href)="(/assets/[^" ]+\.(?:js|css))"', html)
assert any(p.endswith('.js') for p in assets) and any(p.endswith('.css') for p in assets)
for path in ['/login'] + assets:
    headers = subprocess.check_output(['curl', '--fail', '--silent', '--show-error', '--head',
        '--connect-timeout', '3', '--max-time', '10', '--resolve', 'jerrylab.xyz:443:127.0.0.1',
        'https://jerrylab.xyz' + path], text=True).lower()
    assert ('javascript' in headers) if path.endswith('.js') else ('text/css' in headers) if path.endswith('.css') else ('text/html' in headers)
PY
PID=$(systemctl show mouse-annotation.service -p MainPID --value)
python3 -B - "$WORK" "$COMMIT" "$PID" <<'PY'
import json, sys
from pathlib import Path
work = Path(sys.argv[1])
pid = int(sys.argv[3])
path = Path('/data/mouse-annotation/data/logs/db-connections.jsonl')
with path.open('rb') as stream:
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(max(0, size - 65536))
    if size > 65536:
        stream.readline()
    rows = [json.loads(line) for line in stream]
assert any(row.get('pid') == pid for row in rows)
(work / 'activation_receipt.json').write_text(json.dumps(dict(status='active', commit=sys.argv[2],
    pid=pid, health='ok', homepage_verified=True, static_assets_verified=True,
    log_path=str(path), log_current_pid_verified=True, authenticated_api_verified=False), indent=2))
PY
trap - ERR INT TERM
echo "DB_LOGGING_ACTIVATED commit=$COMMIT"
