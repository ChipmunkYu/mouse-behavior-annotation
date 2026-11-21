"""本次四个真实样本的隔离验收；所有写入仅限固定候选根。"""
import argparse
from datetime import datetime
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time

ROOT = Path('/data/mouse-annotation/candidates/display-aspect-20261121-a1')
PROD = Path('/data/mouse-annotation/data')
API = 'http://127.0.0.1:18081/api'
SAMPLES = (82, 695, 696, 49)
sys.dont_write_bytecode = True


def write(name, value):
    (ROOT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def read(name):
    return json.loads((ROOT / name).read_text(encoding='utf-8'))


def app():
    sys.path.insert(0, str(ROOT / 'backend'))
    os.environ['ANNOTATION_BACKEND_SKIP_APP'] = '1'
    from app.config import Settings
    from app.main import create_app
    credentials = read('account.json')
    settings = Settings(_env_file=None, env='development', data_dir=ROOT / 'data',
                        database_url=f'sqlite:///{ROOT}/data/annotation.db',
                        secret_key=credentials['secret_key'],
                        demo_username=credentials['username'], demo_password=credentials['password'],
                        ffmpeg_path='/usr/bin/ffmpeg', ffprobe_path='/usr/bin/ffprobe',
                        display_proxies_enabled=True, cleanup_enabled=False,
                        context_prewarm_enabled=False,
                        cors_origins='http://127.0.0.1:15181,http://localhost:15181')
    return create_app(settings=settings)


def prepare():
    assert ROOT.is_dir() and not (ROOT / 'prepared.json').exists(), 'candidate already prepared'
    os.umask(0o077)
    (ROOT / 'tmp').mkdir(exist_ok=True)
    os.environ.update(TMPDIR=str(ROOT / 'tmp'), SQLITE_TMPDIR=str(ROOT / 'tmp'))
    tools = {}
    for tool in ('ffmpeg', 'ffprobe'):
        result = subprocess.run(['/usr/bin/' + tool, '-version'], capture_output=True, text=True, check=True)
        tools[tool] = result.stdout.splitlines()[0]
    if not (ROOT / 'account.json').exists():
        write('account.json', dict(username='display-isolation', password=secrets.token_urlsafe(24),
                                   secret_key=secrets.token_urlsafe(48)))
    os.chmod(ROOT / 'account.json', 0o600)
    with sqlite3.connect(f'file:{PROD}/annotation.db?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        categories = [dict(row) for row in db.execute(
            'SELECT * FROM behavior_categories WHERE project_id=2 ORDER BY id')]
        project = dict(db.execute('SELECT * FROM projects WHERE id=2').fetchone())
        samples = []
        for video_id in SAMPLES:
            row = dict(db.execute('''SELECT v.id,v.width,v.height,v.duration,v.display_status,
                b.id AS batch_id,b.video_path,b.tracks_path,b.metadata_path,b.annotation_path
                FROM videos v JOIN video_import_batches b ON b.created_video_id=v.id
                WHERE v.project_id=2 AND v.id=?''', (video_id,)).fetchone())
            destination = ROOT / 'samples' / str(video_id)
            destination.mkdir(parents=True, exist_ok=True)
            files, hashes = {}, {}
            for role in ('video', 'tracks', 'metadata', 'annotation'):
                source_root = PROD / ('videos' if role == 'video' else 'detection_imports')
                source = (source_root / row[role + '_path']).resolve()
                assert source.is_relative_to(source_root) and source.is_file()
                target = destination / ('clip.mp4' if role == 'video' else role + '.json')
                if not target.exists():
                    shutil.copyfile(source, target)
                files[role] = str(target)
                hashes[role] = hashlib.sha256(target.read_bytes()).hexdigest()
            samples.append(dict(source=row, files=files, sha256=hashes))
    application = app()
    from app import database
    from app.models import BehaviorCategory, Project, ProjectMembership, User
    with database.SessionLocal() as db:
        owner = db.query(User).filter_by(username=read('account.json')['username']).one()
        candidate_project = Project(id=2, name='Project 2 播放与改名隔离验收', created_by=owner.id)
        db.add(candidate_project)
        db.flush()
        db.add(ProjectMembership(project_id=2, user_id=owner.id, role='owner', can_review=True))
        for category in categories:
            category.pop('created_at', None)
            if isinstance(category['role_definitions'], str):
                category['role_definitions'] = json.loads(category['role_definitions'])
            db.add(BehaviorCategory(**category))
        db.flush()
        candidate_project.category_scheme_version = project['category_scheme_version']
        candidate_project.category_scheme_locked_at = datetime.utcnow()
        candidate_project.category_scheme_locked_by = owner.id
        db.commit()
    write('samples.json', samples)
    write('prepared.json', dict(samples=list(SAMPLES), tools=tools, categories=len(categories),
                                source='production read-only; copied four selected packages only'))
    print('ISOLATION_PREPARED', flush=True)


def client():
    sys.path.insert(0, str(ROOT / 'uploader'))
    from upload_website_packages import _request
    account = read('account.json')
    token = _request(API, 'POST', '/auth/login', payload={
        key: account[key] for key in ('username', 'password')})['access_token']
    return lambda method, path, **kwargs: _request(API, method, path, token, **kwargs)


def start():
    assert (ROOT / 'prepared.json').is_file() and not (ROOT / 'services.json').exists()
    environment = dict(os.environ, TMPDIR=str(ROOT / 'tmp'), PYTHONDONTWRITEBYTECODE='1')
    pids = {}
    for role in ('backend', 'frontend'):
        with (ROOT / (role + '.log')).open('ab') as log:
            process = subprocess.Popen([sys.executable, '-B', str(ROOT / 'check_display_aspect.py'), role],
                cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            pids[role] = process.pid
    write('services.json', pids)
    print('ISOLATION_STARTED', json.dumps(pids), flush=True)


def upload():
    from urllib.request import Request, urlopen
    request = client()
    from upload_website_packages import _upload_one
    ledger = read('upload-state.json') if (ROOT / 'upload-state.json').exists() else {}
    results = []
    for sample in read('samples.json'):
        source_id = str(sample['source']['id'])
        entry = ledger.setdefault(source_id, dict(status='pending'))
        started = time.monotonic()
        _upload_one(entry, sample, request, lambda: write('upload-state.json', ledger), 120, .5)
        assert entry['status'] == 'ready', entry
        video_id = entry['video_id']
        path = f'/projects/2/videos/{video_id}'
        for _ in range(180):
            video = request('GET', path)
            if video['playback_status'] == 'ready':
                break
            assert video['playback_status'] != 'failed', video
            time.sleep(.5)
        assert video['playback_status'] == 'ready', video
        assert video['filename'] == f"clip-{entry['batch_id']}.mp4"
        with sqlite3.connect(ROOT / 'data/annotation.db') as db:
            stored = db.execute('SELECT storage_path,display_path FROM videos WHERE id=?', (video_id,)).fetchone()
        proxy = ROOT / 'data/display_proxies' / stored[1]
        probe = json.loads(subprocess.check_output(['/usr/bin/ffprobe', '-v', 'error', '-count_frames',
            '-show_entries', 'stream=width,height,nb_read_frames', '-of', 'json', str(proxy)], text=True))
        results.append(dict(source_video_id=int(source_id), video_id=video_id, batch_id=entry['batch_id'],
                            filename=video['filename'], playback_status=video['playback_status'],
                            source_bytes=Path(sample['files']['video']).stat().st_size,
                            proxy_bytes=proxy.stat().st_size, probe=probe['streams'][0],
                            elapsed_seconds=round(time.monotonic() - started, 3)))
        write('api-results.json', results)
        print('PLAYBACK_READY', source_id, video_id, flush=True)
    # Reproduce the legacy display names on these already-imported test records.
    # The later rename phase will not upload, recreate, or requeue them.
    with sqlite3.connect(ROOT / 'data/annotation.db') as db:
        db.executemany("UPDATE videos SET filename='clip.mp4' WHERE id=? AND project_id=2",
                       [(row['video_id'],) for row in results])
    write('legacy-names.json', dict(video_ids=[row['video_id'] for row in results]))
    print('LEGACY_RECORDS_READY', flush=True)


def snapshot(db, ids):
    db.row_factory = sqlite3.Row
    marks = ','.join('?' for _ in ids)
    rows = [dict(row) for row in db.execute(f'SELECT * FROM videos WHERE id IN ({marks}) ORDER BY id', ids)]
    for row in rows:
        row.pop('filename')
    related = {}
    for table in ('annotations', 'detection_imports', 'submissions', 'video_import_batches'):
        column = 'created_video_id' if table == 'video_import_batches' else 'video_id'
        related[table] = [dict(row) for row in db.execute(
            f'SELECT * FROM {table} WHERE {column} IN ({marks}) ORDER BY id', ids)]
    imports = [row['id'] for row in related['detection_imports']]
    if imports:
        related['raw_detections'] = [dict(row) for row in db.execute(
            'SELECT * FROM raw_detections WHERE detection_import_id IN (' + ','.join('?' for _ in imports) + ') ORDER BY id', imports)]
    return dict(videos=rows, related=related)


def rename():
    results = read('api-results.json')
    ids = [row['video_id'] for row in results]
    database_path = ROOT / 'data/annotation.db'
    assert database_path.is_relative_to(ROOT)
    with sqlite3.connect(database_path) as db:
        before = snapshot(db, ids)
        mapping = []
        for row in results:
            old = db.execute('SELECT filename FROM videos WHERE id=?', (row['video_id'],)).fetchone()[0]
            assert old == 'clip.mp4', 'expected legacy name'
            mapping.append(dict(video_id=row['video_id'], old_name=old,
                                new_name=f"clip-{row['batch_id']}.mp4"))
        write('rename-mapping.json', mapping)
        for item in mapping:
            assert db.execute('UPDATE videos SET filename=? WHERE id=? AND project_id=2 AND filename=?',
                              (item['new_name'], item['video_id'], item['old_name'])).rowcount == 1
        assert snapshot(db, ids) == before, 'rename changed non-name data'
        db.commit()
    request = client()
    for item in mapping:
        video = request('GET', f"/projects/2/videos/{item['video_id']}")
        assert video['filename'] == item['new_name'] and video['playback_status'] == 'ready'
    write('rename-results.json', dict(status='passed', mapping=mapping,
        same_video_ids=True, non_name_video_fields_unchanged=True,
        associated_records_unchanged=True, reupload=False, new_batches=False))
    print('IN_PLACE_RENAME_PASSED', flush=True)


class Frontend(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / 'frontend-dist'), **kwargs)

    def do_GET(self):
        if not Path(self.translate_path(self.path)).is_file() and '.' not in self.path.rsplit('/', 1)[-1]:
            self.path = '/index.html'
        super().do_GET()


if __name__ == '__main__':
    mode = argparse.ArgumentParser()
    mode.add_argument('mode', choices=('prepare', 'start', 'backend', 'frontend', 'upload', 'rename'))
    args = mode.parse_args()
    os.chdir(ROOT)
    if args.mode == 'backend':
        import uvicorn
        uvicorn.run(app(), host='127.0.0.1', port=18081, workers=1)
    elif args.mode == 'frontend':
        ThreadingHTTPServer(('127.0.0.1', 15181), Frontend).serve_forever()
    else:
        globals()[args.mode]()
