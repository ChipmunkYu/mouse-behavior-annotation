#!/usr/bin/env bash
# 由用户在交互SSH终端执行；sudo仅用于停止/启动指定服务。
set -Eeuo pipefail
ROOT=/opt/mouse-annotation
WORK=/data/mouse-annotation/candidates/display-aspect-production-20261121-a1
COMMIT=$(<"$WORK/commit.txt")
NEW=$ROOT/releases/$COMMIT
OLD=$(<"$WORK/old-release.txt")
test "$(id -un)" = jinghan
test "$(<"$WORK/PREPARED")" = "$COMMIT"
test "$(readlink -f "$ROOT/current")" = "$OLD"
test ! -e "$ROOT/current.next" && test ! -L "$ROOT/current.next"
"$NEW/backend/.venv/bin/python" -B "$NEW/deploy/operations/repair_display_names.py" plan
# 维护开始前仅拒绝活动任务，不取消其他业务任务。
python3 - "$WORK/plan.json" <<'PY'
import json, sys
assert not json.load(open(sys.argv[1]))['active_jobs'], 'active jobs; retry after they finish'
PY
sudo -v
trap 'echo "ACTIVATION_STOPPED: 保留现场与before.json/applied.json；不要重复apply，需分别处理代码与数据回滚。" >&2' ERR
echo '[1/4] 停止唯一生产服务'
sudo systemctl stop mouse-annotation.service
echo '[2/4] 一致性备份、事务改名及播放任务重排'
"$NEW/backend/.venv/bin/python" -B "$NEW/deploy/operations/repair_display_names.py" apply
echo '[3/4] 原子切换并启动生产服务'
ln -s "$NEW" "$ROOT/current.next"
mv -Tf "$ROOT/current.next" "$ROOT/current"
sudo systemctl start mouse-annotation.service
echo '[4/4] HTTPS health与本次数据核对'
OK=false
for _ in {1..15}; do
    if curl --fail --silent --show-error --connect-timeout 3 --max-time 5 \
        --resolve jerrylab.xyz:443:127.0.0.1 https://jerrylab.xyz/api/health > "$WORK/health.json"; then
        OK=true; break
    fi
    sleep 2
done
test "$OK" = true
"$NEW/backend/.venv/bin/python" -B "$NEW/deploy/operations/repair_display_names.py" verify
printf '%s\n' "$COMMIT" > "$WORK/ACTIVATED"
trap - ERR
echo "DISPLAY_ASPECT_PRODUCTION_SWITCHED commit=$COMMIT; 播放任务继续单队列后台处理，无需等待全部完成。"
