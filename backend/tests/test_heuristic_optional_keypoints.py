"""Optional/masked pose must survive import, display API and approved export."""
import io
import json
import zipfile

import pytest
from fastapi import HTTPException

from app.export_contract import transform_detection, validate_track_frame
from app.heuristic_judgment import optional_keypoints
from app.models import RawDetection, VideoImportBatch
from tests.test_heuristic_judgment import files, setup_project, upload, save, submit, approve


@pytest.mark.parametrize("points", [None, [], [[None, None, 0.0]]])
def test_box_only_input_reaches_ready_without_rewriting_originals(media_ctx, points):
    ctx = media_ctx
    headers, pid, _ = setup_project(ctx)
    content = files()
    for frame in content["tracks"]:
        for detection in frame["detections"]:
            detection["keypoints"] = points
    bid, result = upload(ctx, headers, pid, content)
    assert result["status"] == "ready"
    with ctx.session_factory() as db:
        batch = db.get(VideoImportBatch, bid)
        original = ctx.app.state.settings.detection_imports_dir / batch.tracks_path
        assert json.loads(original.read_text()) == content["tracks"]
        raw = db.query(RawDetection).filter_by(detection_import_id=result["detection_import_id"]).all()
        assert len(raw) == 20 and all(row.keypoints is None for row in raw)


def test_partial_pose_is_preserved_and_masked_slots_export(media_ctx):
    ctx = media_ctx
    headers, pid, categories = setup_project(ctx)
    content = files()
    content["metadata"]["pose"] = dict(keypoint_names=["nose", "tail"], skeleton_edges=[[0, 1]])
    for frame in content["tracks"]:
        frame["detections"][0]["keypoints"] = [[3, 4, .9]]
        frame["detections"][1]["keypoints"] = [[None, None, 0], [None, None, 0]]
    _, result = upload(ctx, headers, pid, content)
    assert result["status"] == "ready"
    with ctx.session_factory() as db:
        rows = db.query(RawDetection).filter_by(detection_import_id=result["detection_import_id"]).all()
        measured = next(row for row in rows if row.raw_track_id == 1)
        assert measured.keypoints == [dict(x_px=3, y_px=4, confidence=.9),
                                      dict(x_px=None, y_px=None, confidence=0)]
        assert next(row for row in rows if row.raw_track_id == 2).keypoints is None
        transformed = transform_detection(measured, 1, None, 64, 48)
        assert transformed["keypoints"] == [[3., 4., .9], [None, None, 0.]]
        validate_track_frame(dict(frame=0, time=0., detections=[transformed]), expected_frame=0,
                             fps=10, width=64, height=48)
    base = f"/api/projects/{pid}/videos/{result['video_id']}"
    save(ctx, base, headers, categories[0])
    submit(ctx, base, headers)
    approve(ctx, base, headers)
    response = ctx.client.post(f"/api/projects/{pid}/export", json={"source": "heuristic", "purpose": "关键点回归"}, headers=headers)
    assert response.status_code == 201, response.text
    response = ctx.client.get(f"/api/projects/{pid}/export/download?source=heuristic", headers=headers)
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        tracks = json.loads(archive.read(next(name for name in archive.namelist() if name.endswith('/tracks.json'))))
        assert tracks[0]["detections"][0]["keypoints"][1] == [None, None, 0]
        assert tracks[0]["detections"][1]["keypoints"] == []


def test_failed_pose_validation_can_retry_same_batch_explicitly(media_ctx, monkeypatch):
    import app.heuristic_judgment as judgment
    ctx = media_ctx
    headers, pid, _ = setup_project(ctx)
    content = files()
    for frame in content["tracks"]:
        for detection in frame["detections"]:
            detection["keypoints"] = [[None, None, 0]]
    def old_validator(*args):
        judgment.invalid("Invalid keypoint geometry")
    with monkeypatch.context() as patch:
        patch.setattr(judgment, "optional_keypoints", old_validator)
        bid, failed = upload(ctx, headers, pid, content)
    assert failed["status"] == "failed"
    url = f"/api/projects/{pid}/video-import-batches/{bid}/complete"
    assert ctx.client.post(url, headers=headers).status_code == 400
    recovered = ctx.client.post(url + "?retry_validation=true", headers=headers)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["status"] == "ready" and recovered.json()["batch_id"] == bid, recovered.text
    repeated = ctx.client.post(url + "?retry_validation=true", headers=headers)
    assert repeated.json()["video_id"] == recovered.json()["video_id"]
    with ctx.session_factory() as db:
        assert db.query(VideoImportBatch).filter_by(project_id=pid).count() == 1
        batch = db.get(VideoImportBatch, bid)
        assert batch.validation_errors is None


@pytest.mark.parametrize("point", [[True, 4, .9], ["3", 4, .9], [65, 4, .9], [3, 4, -1], [None, None, 2]])
def test_present_geometry_still_must_be_valid(point):
    with pytest.raises(HTTPException):
        optional_keypoints([point], ["nose"], 64, 48)


def test_retry_flag_does_not_reopen_non_validation_failure(media_ctx):
    ctx = media_ctx
    headers, pid, _ = setup_project(ctx)
    content = files()
    content["tracks"][0]["detections"][0]["box"] = [10, 10, 1, 1]
    bid, failed = upload(ctx, headers, pid, content)
    assert failed["status"] == "failed"
    with ctx.session_factory() as db:
        batch = db.get(VideoImportBatch, bid)
        batch.validation_errors = {"code": "import_failed"}
        db.commit()
    response = ctx.client.post(f"/api/projects/{pid}/video-import-batches/{bid}/complete?retry_validation=true",
                               headers=headers)
    assert response.status_code == 400
