"""本次生产数据更新的最小事务检查，不运行媒体或额外全量回归。"""
import copy
import importlib.util
from pathlib import Path

import pytest

from app.models import BackgroundJob, RawDetection, Video
from tests.test_heuristic_judgment import setup_project, upload


def test_scoped_rename_requeue_and_rollback(media_ctx):
    path = Path(__file__).resolve().parents[2] / 'deploy/operations/repair_display_names.py'
    spec = importlib.util.spec_from_file_location('repair_display_names', path)
    operation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(operation)
    setup_project(media_ctx)
    headers, pid, _categories = setup_project(media_ctx)
    assert pid == 2
    imported = [upload(media_ctx, headers, pid)[1]['video_id'] for _ in range(2)]
    with media_ctx.session_factory() as db:
        for index, video_id in enumerate(imported):
            video = db.get(Video, video_id)
            video.filename = 'clip.mp4'
            video.display_status = 'failed'
            video.display_error = operation.ERROR if index == 0 else 'unrelated failure'
        db.commit()
        raw_count = db.query(RawDetection).count()
        plan = operation.read_plan(db.connection().connection.driver_connection)
        assert plan['retry_video_ids'] == imported[:1]
        invalid = copy.deepcopy(plan)
        invalid['names'][0]['old_name'] = 'wrong baseline'
        with pytest.raises(AssertionError):
            operation.apply_changes(db, invalid)
        db.rollback()
        operation.apply_changes(db, plan)
        db.rollback()
        assert db.get(Video, imported[0]).filename == 'clip.mp4'
        assert db.query(BackgroundJob).count() == 0
        jobs = operation.apply_changes(db, plan)
        db.commit()
        assert len(jobs) == 1 and jobs[0]['video_id'] == imported[0]
        for item in plan['names']:
            assert db.get(Video, item['video_id']).filename == item['new_name']
        assert db.get(Video, imported[0]).display_status == 'pending'
        assert db.get(Video, imported[1]).display_error == 'unrelated failure'
        assert db.query(Video).count() == 2
        assert db.query(RawDetection).count() == raw_count
