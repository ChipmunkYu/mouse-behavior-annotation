#!/usr/bin/env bash
# 用户交互激活；不改DB、不取消批次，失败则恢复旧链接/服务。
set -Eeuo pipefail
WORK=/data/mouse-annotation/candidates/optional-pose-20261206-a1
ROOT=/opt/mouse-annotation
COMMIT=$(cat "$WORK/PREPARED")
OLD=$(cat "$WORK/old-release.txt")
NEW=$ROOT/releases/$COMMIT
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
test "$(id -un)" = jinghan
test "$(readlink -f "$ROOT/current")" = "$OLD"
test -f "$WORK/candidate-verification.json"
python3 - "$WORK/candidate-verification.json" <<'PY'
import json, sys
assert json.load(open(sys.argv[1]))['status'] == 'complete'
PY
sudo -v
rollback() {
    trap - ERR
    ln -s "$OLD" "$ROOT/current.optional-pose-rollback.$$"
    mv -Tf "$ROOT/current.optional-pose-rollback.$$" "$ROOT/current"
    sudo systemctl restart mouse-annotation.service
    exit 1
}
trap 'rollback' ERR
test ! -e "$ROOT/current.optional-pose-next"
ln -s "$NEW" "$ROOT/current.optional-pose-next"
mv -Tf "$ROOT/current.optional-pose-next" "$ROOT/current"
sudo systemctl restart mouse-annotation.service
for attempt in {1..30}; do
    if curl --fail --silent --show-error --resolve jerrylab.xyz:443:127.0.0.1 https://jerrylab.xyz/api/health > "$WORK/health.json"; then
        break
    fi
    sleep 2
done
python3 - "$WORK/health.json" <<'PY'
import json, sys
assert json.load(open(sys.argv[1])).get('status') == 'ok'
PY
curl --fail --silent --show-error http://127.0.0.1:8000/openapi.json > "$WORK/openapi.json"
python3 - "$WORK" "$NEW" <<'PY'
import json, sys
from pathlib import Path
work = Path(sys.argv[1])
document = json.loads((work / 'openapi.json').read_text())
route = '/api/projects/{project_id}/video-import-batches/{batch_id}/complete'
assert any(p['name'] == 'retry_validation' for p in document['paths'][route]['post']['parameters'])
(work / 'activation_receipt.json').write_text(json.dumps(dict(status='active', release=sys.argv[2],
    previous_release=(work / 'old-release.txt').read_text().strip(), health='ok', retry_validation_available=True), indent=2))
PY
trap - ERR
echo "OPTIONAL_POSE_ACTIVATED commit=$COMMIT"
