"""本次Project 2旧显示名与16:9播放失败修复；不上传、不创建Video。"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

ROOT = Path('/data/mouse-annotation')
DATABASE = ROOT / 'data/annotation.db'
WORK = ROOT / 'candidates/display-aspect-production-20261121-a1'
ERROR = 'candidate profile supports only 16:9 input'
RELEASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RELEASE / 'backend'))


def write(name, value):
    (WORK / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def read_plan(connection):
    assert connection.execute('SELECT version_num FROM alembic_version').fetchall() == [('0022',)]
    names = connection.execute('''SELECT v.id,b.id,v.filename FROM videos v
        JOIN video_import_batches b ON b.created_video_id=v.id
        WHERE v.project_id=2 AND v.source='heuristic' AND v.filename='clip.mp4'
        ORDER BY v.id''').fetchall()
    assert len(names) == len({row[0] for row in names}), 'ambiguous batch mapping'
    retry = [row[0] for row in connection.execute('''SELECT id FROM videos
        WHERE project_id=2 AND source='heuristic' AND display_status='failed'
        AND display_error=? AND workflow_status<>'unusable' AND status<>'archived'
        ORDER BY id''', (ERROR,))]
    active = connection.execute("SELECT job_type,status,count(*) FROM background_jobs WHERE status IN ('queued','running') GROUP BY job_type,status").fetchall()
    return dict(names=[dict(video_id=vid, batch_id=bid, old_name=old, new_name=f'clip-{bid}.mp4')
                       for vid, bid, old in names], retry_video_ids=retry, active_jobs=active)


def apply_changes(db, plan):
    from app.display_proxy_jobs import enqueue_display_proxy
    from app.models import Video
    for item in plan['names']:
        video = db.get(Video, item['video_id'])
        assert video and video.project_id == 2 and video.source == 'heuristic'
        assert video.filename == item['old_name']
        video.filename = item['new_name']
    jobs = []
    for video_id in plan['retry_video_ids']:
        video = db.get(Video, video_id)
        assert video.project_id == 2 and video.display_status == 'failed' and video.display_error == ERROR
        jobs.append(dict(video_id=video_id, job_id=enqueue_display_proxy(db, video).id))
    db.flush()
    return jobs


def authority(connection, ids):
    if not ids:
        return []
    marks = ','.join('?' for _ in ids)
    return connection.execute(f'''SELECT id,project_id,source,storage_path,source_sha256,
        annotation_revision,detection_import_revision,identity_revision,media_revision,
        assignee_membership_id,workflow_status,judgment_status,heuristic_input
        FROM videos WHERE id IN ({marks}) ORDER BY id''', ids).fetchall()


def main(mode):
    os.umask(0o077)
    from app.config import Settings
    settings = Settings(_env_file='/home/jinghan/.config/mouse-annotation/backend.env')
    assert settings.is_production and settings.resolved_database_url == f'sqlite:///{DATABASE}'
    assert WORK.is_dir()
    if mode == 'plan':
        with sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True) as connection:
            plan = read_plan(connection)
        write('plan.json', plan)
        print(json.dumps(dict(rename_count=len(plan['names']), retry_count=len(plan['retry_video_ids']),
                              active_jobs=plan['active_jobs'])), flush=True)
        return
    if mode == 'apply':
        assert subprocess.check_output(['systemctl', 'show', 'mouse-annotation.service',
                                       '-p', 'ActiveState', '--value'], text=True).strip() == 'inactive'
        assert not (WORK / 'applied.json').exists(), 'already applied; use verify'
        with sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True) as source:
            plan = read_plan(source)
            assert not plan['active_jobs'], 'active jobs; do not mutate'
            ids = sorted({item['video_id'] for item in plan['names']} | set(plan['retry_video_ids']))
            before = authority(source, ids)
            assert shutil.disk_usage(ROOT).free > DATABASE.stat().st_size + 1024**3
            backup = ROOT / 'backups' / ('pre-display-aspect-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.db')
            assert backup.parent.is_dir() and not backup.exists()
            with sqlite3.connect(backup) as target:
                source.backup(target)
                assert target.execute('PRAGMA quick_check').fetchall() == [('ok',)]
        write('before.json', dict(plan=plan, backup=str(backup), authority=before))
        print('CONSISTENT_BACKUP_OK', str(backup), flush=True)
        from app import database
        database.configure_engine(settings.resolved_database_url)
        with database.SessionLocal.begin() as db:
            jobs = apply_changes(db, plan)
            raw = db.connection().connection.driver_connection
            assert authority(raw, ids) == before, 'non-display authority changed'
        write('applied.json', dict(backup=str(backup), names=plan['names'], requeued_jobs=jobs))
        print('PRODUCTION_DATA_APPLIED', len(plan['names']), len(jobs), flush=True)
        return
    applied = json.loads((WORK / 'applied.json').read_text(encoding='utf-8'))
    with sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True) as db:
        for item in applied['names']:
            assert db.execute('SELECT filename FROM videos WHERE id=? AND project_id=2',
                              (item['video_id'],)).fetchone() == (item['new_name'],)
        states = Counter(db.execute('SELECT display_status FROM videos WHERE id=?',
                                   (item['video_id'],)).fetchone()[0] for item in applied['requeued_jobs'])
    result = dict(renamed=len(applied['names']), requeued=len(applied['requeued_jobs']),
                  playback=dict(states), backup=applied['backup'])
    write('verified.json', result)
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('plan', 'apply', 'verify'))
    main(parser.parse_args().mode)
