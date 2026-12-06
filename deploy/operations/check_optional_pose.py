"""候选源码+实际失败原包的真实媒体/导入规范化检查；生产库与原件只读。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
os.environ['ANNOTATION_BACKEND_SKIP_APP'] = '1'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work', required=True, type=Path)
    args = p.parse_args()
    from dotenv import load_dotenv
    load_dotenv('/home/jinghan/.config/mouse-annotation/backend.env', override=True)
    from app.config import Settings
    from app.heuristic_judgment import prepare_input
    from app.media import FfmpegMediaProcessor
    from fastapi import HTTPException
    production = Settings()
    settings = Settings(data_dir=args.work / 'smoke-data')
    for directory in (settings.videos_dir, settings.detection_imports_dir):
        directory.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect((production.data_dir / 'annotation.db').as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT * FROM video_import_batches WHERE id=28406 AND project_id=2').fetchone()
    if row is None or row['source'] != 'heuristic' or row['created_video_id'] is not None:
        raise RuntimeError('expected untouched failed input batch')
    batch = SimpleNamespace(video_path='clip.mp4', tracks_path='tracks.json', metadata_path='metadata.json',
                            annotation_path='annotation.json')
    hashes = {}
    for role in ('video', 'tracks', 'metadata', 'annotation'):
        source_root = production.videos_dir if role == 'video' else production.detection_imports_dir
        target_root = settings.videos_dir if role == 'video' else settings.detection_imports_dir
        source = (source_root / row[role + '_path']).resolve()
        if not source.is_relative_to(source_root.resolve()):
            raise RuntimeError('input path outside production data')
        destination = target_root / getattr(batch, role + '_path')
        if destination.exists():
            raise FileExistsError(destination)
        shutil.copyfile(source, destination)
        hashes[role] = hashlib.sha256(source.read_bytes()).hexdigest()
    processor = FfmpegMediaProcessor(ffmpeg_path=settings.ffmpeg_path, ffprobe_path=settings.ffprobe_path)
    evidence, validated, tracks_name, _ = prepare_input(batch, settings, processor)
    meta, frames, detections = validated
    missing_pose = sum(d.get('keypoints') is None for _, _, d in detections)
    if not missing_pose or not detections:
        raise AssertionError('real failed sample must retain box-only detections')
    for role in hashes:
        target_root = settings.videos_dir if role == 'video' else settings.detection_imports_dir
        if hashlib.sha256((target_root / getattr(batch, role + '_path')).read_bytes()).hexdigest() != hashes[role]:
            raise AssertionError('source input rewritten')
    bad = json.loads((settings.detection_imports_dir / 'tracks.json').read_text())
    bad[0]['detections'][0]['keypoints'][0] = [meta['width'] + 1, 1, .5]
    (settings.detection_imports_dir / 'invalid-tracks.json').write_text(json.dumps(bad))
    invalid = SimpleNamespace(**vars(batch)); invalid.tracks_path = 'invalid-tracks.json'
    try:
        prepare_input(invalid, settings, processor)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
    else:
        raise AssertionError('invalid supplied geometry must still fail')
    receipt = dict(status='complete', source_batch_id=28406, source_sha256=hashes,
                   release=str(ROOT), frame_count=meta['frame_count'], detection_count=len(detections),
                   box_only_detection_count=missing_pose, normalized_tracks=tracks_name,
                   real_media_probe=True, original_files_unchanged=True, invalid_geometry_rejected=True)
    (args.work / 'candidate-verification.json').write_text(json.dumps(receipt, indent=2))
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
