"""Phase 4: immutable Submission project ZIP and independent consumer contract."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.export_contract import (FILES, TracksSummary, safe_part, transform_detection,
                                 validate_clip_directory)
from app.media import MediaCommandError
from app.media_jobs import CLEANUP_INCOMPLETE_PREFIX, reset_interrupted_job_clips
from app.export_jobs import ExportWorker, enqueue_export_job, export_dedupe_key
from app.models import (Annotation, BackgroundJob, BehaviorCategory, Clip, Project, Submission,
                        SubmissionAnnotation)
from tests.conftest import auth_headers
from tests.test_reviews import (_add_reviewer, _annotate_with_mouse, _review,
                                _setup_video_with_import, _submit)


def _approved(ctx, *, two_categories=False):
    login = lambda username="demo", password="demo123": auth_headers(ctx.client, username, password)
    headers, project, categories, video = _setup_video_with_import(ctx, login)
    suitable = [c for c in categories if c["mouse_count_min"] <= 1 <= c["mouse_count_max"]]
    first = _annotate_with_mouse(ctx, headers, project, video, suitable[0]["id"], mouse_ids=[1])
    annotations = [first]
    if two_categories:
        annotations.append(_annotate_with_mouse(
            ctx, headers, project, video, suitable[1]["id"], start_time=0.08, mouse_ids=[1]))
    _add_reviewer(ctx, project["id"])
    assert _submit(ctx, headers, project, video).status_code == 200
    assert _review(ctx, login("reviewer1", "pw123"), project, video, "approved").status_code == 200
    return headers, project, suitable, video, annotations


def _export(ctx, project, headers, category_ids=None, *, purpose="导出回归", **options):
    body = {"purpose": purpose, **options}
    if category_ids is not None:
        body["category_ids"] = category_ids
    response = ctx.client.post(f"/api/projects/{project['id']}/export", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _archive(ctx, job):
    with ctx.session_factory() as db:
        result_path = db.get(BackgroundJob, job["id"]).result_path
    return ctx.app.state.settings.exports_dir / result_path


def _clip_dirs(archive):
    with zipfile.ZipFile(archive) as zf:
        files = [name for name in zf.namelist() if not name.endswith("/")]
    directories = sorted({name.rsplit("/", 1)[0] for name in files})
    return directories, files


def _remove_submission_clips(ctx):
    with ctx.session_factory() as db:
        clips = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).all()
        ids = [clip.submission_annotation_id for clip in clips]
        for clip in clips:
            for stored, root in ((clip.clip_path, ctx.app.state.settings.clips_dir),
                                 (clip.thumbnail_path, ctx.app.state.settings.thumbnails_dir)):
                if stored:
                    (root / stored).unlink(missing_ok=True)
            db.delete(clip)
        db.commit()
    return ids


def _remove_submission_clip_files(ctx):
    """Delete asset entities but keep the Clip rows: the published fact stays."""
    with ctx.session_factory() as db:
        clips = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).all()
        ids = [clip.submission_annotation_id for clip in clips]
        for clip in clips:
            for stored, root in ((clip.clip_path, ctx.app.state.settings.clips_dir),
                                 (clip.thumbnail_path, ctx.app.state.settings.thumbnails_dir)):
                if stored:
                    (root / stored).unlink(missing_ok=True)
        db.commit()
    return ids


def _history(ctx, url, headers, source="manual", **params):
    response = ctx.client.get(url + "/history", params={"source": source, **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_export_purpose_and_history_contract(media_ctx):
    ctx = media_ctx
    headers, project, categories, _, _ = _approved(ctx)
    url = f"/api/projects/{project['id']}/export"
    for body in ({}, {"purpose": None}, {"purpose": " \t\n"}, {"purpose": "测" * 501}):
        assert ctx.client.post(url, json=body, headers=headers).status_code == 422
    purpose = "测" * 500
    job = _export(ctx, project, headers, purpose=f"  {purpose}\n")
    page = _history(ctx, url, headers)
    assert page["total"] == 1
    assert page["official_baseline_id"] is None and page["increment_count"] is None
    item, = page["items"]
    assert item["created_at"] and isinstance(item["operator"], str) and item["operator"].strip()
    assert {"id": job["id"], "status": "succeeded", "source": "manual", "purpose": purpose,
            "category_ids": [categories[0]["id"]], "clip_count": 1, "baseline_id": None,
            "can_baseline": True, "downloadable": True, "all_categories": True}.items() <= item.items()


def test_export_increment_only_new_publications_and_manual_promotion(media_ctx):
    from tests.test_media import (_carry_and_publish_approved, _published_setup,
                                  _publish_rejected_with_approved_subset)

    ctx = media_ctx
    headers, reviewer, project, video, annotations = _published_setup(ctx)
    url = f"/api/projects/{project['id']}/export"
    _publish_rejected_with_approved_subset(ctx, headers, reviewer, project, video)
    first = _export(ctx, project, headers)["id"]
    assert ctx.client.put(url + "/baseline", json={"job_id": first}, headers=headers).status_code == 200
    assert _history(ctx, url, headers)["increment_count"] == 0

    published = _carry_and_publish_approved(ctx, headers, reviewer, project, video, annotations)
    new_id = published["annotations"][1]["id"]
    assert _history(ctx, url, headers)["increment_count"] == 1
    assert ctx.client.post(url, json={"baseline_id": first}, headers=headers).status_code == 422
    invalid = {"purpose": "子集", "baseline_id": first, "category_ids": [annotations[1]["category_id"]]}
    assert ctx.client.post(url, json=invalid, headers=headers).status_code in (400, 422)
    delta = _export(ctx, project, headers, [], baseline_id=first, purpose=" 增 ")
    assert delta["status"] == "succeeded", delta
    with ctx.session_factory() as db:
        assert db.get(BackgroundJob, delta["id"]).payload["submission_annotation_ids"] == [new_id]
    with zipfile.ZipFile(_archive(ctx, delta)) as archive:
        name, = [n for n in archive.namelist() if n.endswith("/annotation.json")]
        assert json.loads(archive.read(name))["mouse_ids"] == [2]

    page = _history(ctx, url, headers, limit=1, offset=0)
    assert page["total"] == 2 and page["official_baseline_id"] == first and page["increment_count"] == 1
    item, = page["items"]
    assert item["id"] == delta["id"] and item["baseline_id"] == first and item["can_baseline"] is True
    assert item["clip_count"] == 1 and item["purpose"] == "增"
    preview = _history(ctx, url, headers, limit=1, offset=1, baseline_id=delta["id"])
    assert preview["items"][0]["id"] == first and preview["total"] == 2
    assert preview["official_baseline_id"] == first and preview["increment_count"] == 0
    assert ctx.client.put(url + "/baseline", json={"job_id": delta["id"]}, headers=headers).status_code == 200
    assert _history(ctx, url, headers)["increment_count"] == 0
    assert _history(ctx, url, headers, baseline_id=first)["increment_count"] == 1
    full = _export(ctx, project, headers)
    page = _history(ctx, url, headers)
    assert page["official_baseline_id"] == delta["id"] and page["items"][0]["clip_count"] == 2
    assert page["items"][0]["id"] == full["id"] and page["items"][0]["baseline_id"] is None
    with ctx.session_factory() as db:
        clip = db.query(Clip).filter_by(submission_annotation_id=new_id).one()
        clip.retired_at = datetime.utcnow()
        clip.retired_reason = "taxonomy migration"
        db.commit()
    assert _history(ctx, url, headers, baseline_id=first)["increment_count"] == 0


def test_export_baseline_requires_trusted_scope_and_exact_source(media_ctx):
    ctx = media_ctx
    headers, project, categories, _, _ = _approved(ctx)
    url = f"/api/projects/{project['id']}/export"
    # 显式选择恰好覆盖当前所有命中类别，仍不等于请求全类别。
    subset = _export(ctx, project, headers, [categories[0]["id"]])
    mixed = _export(ctx, project, headers, source="all")
    manual, = _history(ctx, url, headers)["items"]
    combined, = _history(ctx, url, headers, "all")["items"]
    assert manual["id"] == subset["id"] and manual["all_categories"] is False
    assert combined["id"] == mixed["id"] and combined["source"] == "all"
    assert _history(ctx, url, headers, "heuristic")["total"] == 0
    for item in (manual, combined):
        assert item["can_baseline"] is False
        assert ctx.client.put(url + "/baseline", json={"job_id": item["id"]}, headers=headers).status_code in (400, 422)
    first = _export(ctx, project, headers)["id"]
    for source in ("heuristic", "all"):
        params = {"source": source, "baseline_id": first}
        assert ctx.client.get(url + "/history", params=params, headers=headers).status_code in (400, 404, 422)
        assert ctx.client.post(url, json={**params, "purpose": "跨来源"}, headers=headers).status_code in (400, 404, 422)


def test_export_history_legacy_and_expired_download(media_ctx):
    ctx = media_ctx
    headers, project, *_ = _approved(ctx)
    url = f"/api/projects/{project['id']}/export"
    legacy = _export(ctx, project, headers)
    current = _export(ctx, project, headers)
    with ctx.session_factory() as db:
        old = db.get(BackgroundJob, legacy["id"])
        old.payload = {k: old.payload[k] for k in ("project_id", "category_ids", "submission_annotation_ids", "refs")}
        db.get(BackgroundJob, current["id"]).expires_at = datetime(2000, 1, 1)
        db.commit()
    items = {row["id"]: row for row in _history(ctx, url, headers)["items"]}
    old, expired = items[legacy["id"]], items[current["id"]]
    assert old["purpose"] is None and old["operator"] is None and old["can_baseline"] is False
    assert ctx.client.put(url + "/baseline", json={"job_id": old["id"]}, headers=headers).status_code in (400, 422)
    download = ctx.client.get(f"{url}/history/{old['id']}/download", headers=headers)
    assert download.status_code == 200 and download.content == _archive(ctx, legacy).read_bytes()
    assert expired["downloadable"] is False and expired["can_baseline"] is True
    assert ctx.client.get(f"{url}/history/{expired['id']}/download", headers=headers).status_code in (404, 410)
    assert ctx.client.put(url + "/baseline", json={"job_id": expired["id"]}, headers=headers).status_code == 200


def test_export_history_manager_and_project_isolation(media_ctx):
    ctx = media_ctx
    headers, project, *_ = _approved(ctx)
    job_id = _export(ctx, project, headers)["id"]
    other = ctx.client.post("/api/projects", json={"name": "隔离项目"}, headers=headers).json()
    reviewer = auth_headers(ctx.client, "reviewer1", "pw123")
    for pid, auth, denied in ((project["id"], reviewer, (403,)), (other["id"], headers, (400, 404))):
        url = f"/api/projects/{pid}/export"
        assert ctx.client.get(f"{url}/history/{job_id}/download", headers=auth).status_code in denied
        assert ctx.client.put(url + "/baseline", json={"job_id": job_id}, headers=auth).status_code in denied
        assert ctx.client.get(f"{url}/history?source=manual&baseline_id={job_id}", headers=auth).status_code in denied
        assert ctx.client.post(url, json={"baseline_id": job_id, "purpose": "权限"}, headers=auth).status_code in denied
    assert _history(ctx, f"/api/projects/{other['id']}/export", headers)["total"] == 0


def test_export_worker_rejects_retired_frozen_clip(media_ctx):
    ctx = media_ctx
    _headers, project, _categories, _video, _annotations = _approved(ctx)
    with ctx.session_factory() as db:
        job = enqueue_export_job(db, db.get(Project, project["id"]), None, purpose="导出回归")
        clip = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one()
        clip.retired_at = datetime.utcnow(); clip.retired_reason = "taxonomy migration"; db.commit()
        with pytest.raises(MediaCommandError, match="no longer exists"):
            ctx.app.state.export_worker._frozen_rows(db, db.get(BackgroundJob, job.id), require_ready=False)


def test_export_schedule_exception_fails_job_releases_key_and_allows_retry(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    worker = ctx.app.state.export_worker
    original_schedule = worker.schedule
    calls = 0

    def fail_once(job_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("executor unavailable")
        return original_schedule(job_id)

    monkeypatch.setattr(worker, "schedule", fail_once)

    response = ctx.client.post(
        f"/api/projects/{project['id']}/export", json={"purpose": "调度回归"}, headers=headers)

    assert response.status_code == 503
    with ctx.session_factory() as db:
        failed = db.query(BackgroundJob).filter_by(job_type="export").one()
        failed_id = failed.id
        assert failed.status == "failed"
        assert failed.finished_at is not None
        assert "executor unavailable" in failed.error
        assert failed.dedupe_key != export_dedupe_key(project["id"])
        assert db.query(BackgroundJob).filter_by(
            dedupe_key=export_dedupe_key(project["id"])).count() == 0

    retry = ctx.client.post(
        f"/api/projects/{project['id']}/export", json={"purpose": "重试"}, headers=headers)
    assert retry.status_code == 201, retry.text
    assert retry.json()["id"] != failed_id
    assert retry.json()["status"] == "succeeded"
    url = f"/api/projects/{project['id']}/export"
    failed_item = next(row for row in _history(ctx, url, headers)["items"] if row["id"] == failed_id)
    assert failed_item["status"] == "failed" and not failed_item["can_baseline"] and not failed_item["downloadable"]
    assert ctx.client.put(url + "/baseline", json={"job_id": failed_id}, headers=headers).status_code in (400, 422)


def test_export_schedule_exception_preserves_job_claimed_by_worker(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    active_key = export_dedupe_key(project["id"])

    def claim_then_fail(job_id):
        with ctx.session_factory() as db:
            claimed = db.query(BackgroundJob).filter_by(
                id=job_id, status="queued", dedupe_key=active_key).update(
                    {"status": "running", "attempts": BackgroundJob.attempts + 1},
                    synchronize_session=False,
                )
            assert claimed == 1
            db.commit()
        raise RuntimeError("schedule failed after worker claim")

    monkeypatch.setattr(ctx.app.state.export_worker, "schedule", claim_then_fail)

    response = ctx.client.post(
        f"/api/projects/{project['id']}/export", json={"purpose": "调度回归"}, headers=headers)

    assert response.status_code == 503
    with ctx.session_factory() as db:
        running = db.query(BackgroundJob).filter_by(job_type="export").one()
        assert running.status == "running"
        assert running.error is None
        assert running.finished_at is None
        assert running.dedupe_key == active_key

    duplicate = ctx.client.post(
        f"/api/projects/{project['id']}/export", json={"purpose": "重复调度"}, headers=headers)
    assert duplicate.status_code == 409


def test_single_category_is_flat_and_has_exact_four_files(media_ctx):
    ctx = media_ctx
    headers, project, categories, _video, _annotations = _approved(ctx)
    job = _export(ctx, project, headers)
    assert job["status"] == "succeeded", repr(job)
    assert "payload" not in job
    with ctx.session_factory() as db:
        assert db.get(BackgroundJob, job["id"]).payload["category_ids"] == [categories[0]["id"]]
    directories, files = _clip_dirs(_archive(ctx, job))
    assert len(directories) == 1 and "/" not in directories[0]
    assert {name.rsplit("/", 1)[1] for name in files} == FILES
    assert not any("annotations.json" in name or "manifest" in name or "corrected_tracks" in name
                   for name in files)


def test_multiple_categories_use_snapshot_category_directories(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx, two_categories=True)
    job = _export(ctx, project, headers)
    directories, files = _clip_dirs(_archive(ctx, job))
    assert len(directories) == 2 and all(directory.count("/") == 1 for directory in directories)
    with zipfile.ZipFile(_archive(ctx, job)) as zf:
        annotations = [json.loads(zf.read(name)) for name in files if name.endswith("annotation.json")]
    assert {directory.split("/")[0] for directory in directories} == {
        item["behavior"] for item in annotations}


def test_category_rename_after_submission_does_not_change_export_names(media_ctx):
    ctx = media_ctx
    headers, project, categories, _video, _annotations = _approved(ctx, two_categories=True)
    snapshot_names = {category["name"] for category in categories[:2]}
    renamed_category = categories[0]
    current_name = "当前类别名称"
    with ctx.session_factory() as db:
        # 模拟历史项目在提交后仍允许改名；当前项目的锁定触发器会阻止这种写入。
        db.execute(text("DROP TRIGGER trg_category_locked_update"))
        db.execute(
            text("UPDATE behavior_categories SET name=:name WHERE id=:id"),
            {"name": current_name, "id": renamed_category["id"]},
        )
        db.commit()

    job = _export(ctx, project, headers)
    directories, files = _clip_dirs(_archive(ctx, job))
    with zipfile.ZipFile(_archive(ctx, job)) as zf:
        annotation_docs = [
            json.loads(zf.read(name)) for name in files if name.endswith("annotation.json")
        ]

    assert {directory.split("/")[0] for directory in directories} == snapshot_names
    assert {document["behavior"] for document in annotation_docs} == snapshot_names
    assert current_name not in {directory.split("/")[0] for directory in directories}
    assert current_name not in {document["behavior"] for document in annotation_docs}


def test_payload_freezes_submission_annotation_category_and_snapshot_ids(media_ctx):
    ctx = media_ctx
    headers, project, categories, _video, _annotations = _approved(ctx)
    worker = ctx.app.state.export_worker; worker.synchronous = False
    with ctx.session_factory() as db:
        job = __import__("app.export_jobs", fromlist=["enqueue_export_job"]).enqueue_export_job(
            db, db.get(Project, project["id"]), [], purpose="导出回归")
        payload = job.payload
        assert payload["category_ids"] == [categories[0]["id"]]
        assert len(payload["submission_ids"]) == len(payload["submission_annotation_ids"]) == 1
        assert payload["refs"][0]["snapshot_id"]


def test_superseded_frozen_submission_completes_without_current_draft_reads(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, source_annotations = _approved(ctx)
    worker = ctx.app.state.export_worker; original = worker.synchronous; worker.synchronous = False
    try:
        with ctx.session_factory() as db:
            job = __import__("app.export_jobs", fromlist=["enqueue_export_job"]).enqueue_export_job(
                db, db.get(Project, project["id"]), [], purpose="导出回归")
            job_id = job.id
            submission = db.query(Submission).filter_by(status="approved").one()
            submission.status = "superseded"
            db.get(Annotation, source_annotations[0]["id"]).start_time = 0.12
            db.commit()
        worker._run_job(job_id)
        with ctx.session_factory() as db:
            job = db.get(BackgroundJob, job_id); assert job.status == "succeeded"
        with zipfile.ZipFile(_archive(ctx, {"id": job_id})) as zf:
            annotation = json.loads(zf.read(next(n for n in zf.namelist() if n.endswith("annotation.json"))))
        assert annotation["behavior"] != "RENAMED"
        assert annotation["time_range"]["start"] == 0.0
    finally:
        worker.synchronous = original


def test_independent_consumer_relative_frames_empty_frames_and_no_forbidden_fields(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    job = _export(ctx, project, headers)
    with zipfile.ZipFile(_archive(ctx, job)) as zf:
        directory = next(name.rsplit("/", 1)[0] for name in zf.namelist() if name.endswith("tracks.json"))
        tracks = json.loads(zf.read(f"{directory}/tracks.json"))
        annotation = json.loads(zf.read(f"{directory}/annotation.json"))
        metadata = json.loads(zf.read(f"{directory}/metadata.json"))
    assert [frame["frame"] for frame in tracks] == list(range(len(tracks)))
    assert all(frame["time"] == pytest.approx(frame["frame"] / metadata["clip"]["fps"])
               for frame in tracks)
    assert annotation["frame_range"] == {"start": 0, "end": 1}
    assert annotation["time_range"] == {"start": 0.0, "end": pytest.approx(2 / 25)}
    assert metadata["schema_version"] == "2.0"
    assert metadata["clip"]["frame_count"] == len(tracks) == 5
    assert metadata["source"]["clip"]["start_frame"] == 0
    assert metadata["source"]["clip"]["end_frame"] == 4
    assert metadata["source"]["annotation"]["start_frame"] == 0
    assert metadata["source"]["annotation"]["end_frame"] == 1
    serialized = json.dumps([annotation, tracks, metadata]).lower()
    assert not any(term in serialized for term in ("annotation_id", "submission_id", "reviewer",
                                                    "annotator", "storage_key", "sha256"))


def test_export_metadata_includes_distance_scale_only_when_calibrated(media_ctx):
    ctx = media_ctx
    headers, project, _categories, video, _annotations = _approved(ctx)
    with ctx.session_factory() as db:
        row = db.get(__import__("app.models", fromlist=["Video"]).Video, video["id"])
        row.distance_calibration = {
            "point_a": {"x": 0.0, "y": 0.0}, "point_b": {"x": 3.0, "y": 4.0},
            "distance_cm": 10.0, "cm_per_pixel": 2.0,
        }
        db.commit()
    job = _export(ctx, project, headers)
    with zipfile.ZipFile(_archive(ctx, job)) as archive:
        metadata = json.loads(archive.read(next(
            name for name in archive.namelist() if name.endswith("metadata.json")
        )))
    assert metadata["distance_scale"] == {"cm_per_pixel": 2.0, "unit": "cm"}


class _NeighborQuery:
    def __init__(self, neighbors): self.neighbors = neighbors
    def filter(self, *args): return self
    def all(self): return self.neighbors


class _NeighborDb:
    def __init__(self, neighbors=()): self.neighbors = neighbors
    def query(self, _model): return _NeighborQuery(self.neighbors)


def _range_annotation(**overrides):
    values = {"id": 1, "submission_id": 7, "category_id": 9, "start_frame": 100,
              "end_frame": 129, "mouse_ids": [1]}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_export_range_adds_one_second_and_truncates_at_video_boundaries():
    submission = SimpleNamespace(id=7, detection_snapshot=SimpleNamespace(fps=30.0, frame_count=300))
    assert ExportWorker._export_range(_NeighborDb(), _range_annotation(), submission) == (70, 159)
    assert ExportWorker._export_range(_NeighborDb(), _range_annotation(start_frame=5, end_frame=20), submission) == (0, 50)
    assert ExportWorker._export_range(_NeighborDb(), _range_annotation(start_frame=280, end_frame=290), submission) == (250, 299)


def test_export_range_stops_outside_adjacent_same_category_shared_mouse_annotations():
    submission = SimpleNamespace(id=7, detection_snapshot=SimpleNamespace(fps=30.0, frame_count=300))
    neighbors = [_range_annotation(id=2, start_frame=75, end_frame=89, mouse_ids=[1, 2]),
                 _range_annotation(id=3, start_frame=140, end_frame=150, mouse_ids=[1]),
                 _range_annotation(id=4, start_frame=95, end_frame=99, mouse_ids=[8])]
    assert ExportWorker._export_range(_NeighborDb(neighbors), _range_annotation(), submission) == (90, 139)


def test_export_renders_extended_clip_from_staged_source(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    job = _export(ctx, project, headers)
    assert job["status"] == "succeeded"
    input_path, start_frame, frames, _output = ctx.processor.clip_calls[-1]
    assert ".submission-media-job-" in input_path and input_path.endswith(".staging")
    assert start_frame == 0
    assert frames == 5


@pytest.mark.parametrize("value,expected", [
    ("../攻击", "_攻击"), ("CON", "_CON"), ("  ", "untitled"),
    ("a/b\\c:*?", "a_b_c___"), ("Ａ", "A"),
])
def test_safe_directory_components(value, expected):
    assert safe_part(value) == expected


def test_windows_device_basename_with_extension_is_prefixed():
    assert safe_part("CON.txt") == "_CON.txt"
    assert safe_part("COM1.foo") == "_COM1.foo"


def test_safe_part_bounds_unicode_and_casefold_collisions():
    assert len(safe_part("鼠" * 200, limit=37)) == 37
    assert safe_part("ｅvil") == "e_vil"


def test_explicit_unrepresented_category_preserves_multi_category_layout(media_ctx):
    ctx = media_ctx
    headers, project, categories, _video, _annotations = _approved(ctx)
    job = _export(ctx, project, headers, [categories[0]["id"], categories[1]["id"]])
    assert "payload" not in job
    with ctx.session_factory() as db:
        assert db.get(BackgroundJob, job["id"]).payload["category_ids"] == [
            categories[0]["id"], categories[1]["id"]]
    directories, _files = _clip_dirs(_archive(ctx, job))
    assert len(directories) == 1 and directories[0].count("/") == 1


def test_no_eligible_rows_returns_400_without_job(media_ctx):
    ctx = media_ctx
    headers, project, categories, _video, _annotations = _approved(ctx)
    response = ctx.client.post(f"/api/projects/{project['id']}/export",
                               json={"purpose": "类别回归", "category_ids": [categories[1]["id"]]}, headers=headers)
    assert response.status_code == 400
    with ctx.session_factory() as db:
        assert db.query(BackgroundJob).filter_by(job_type="export").count() == 0


def test_export_category_ids_reject_booleans_without_job(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)

    response = ctx.client.post(
        f"/api/projects/{project['id']}/export",
        json={"purpose": "类别回归", "category_ids": [True]},
        headers=headers,
    )

    assert response.status_code == 422
    with ctx.session_factory() as db:
        assert db.query(BackgroundJob).filter_by(job_type="export").count() == 0


def test_opaque_token_is_high_entropy_and_retry_stable(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    worker = ctx.app.state.export_worker; worker.synchronous = False
    with ctx.session_factory() as db:
        job = __import__("app.export_jobs", fromlist=["enqueue_export_job"]).enqueue_export_job(
            db, db.get(Project, project["id"]), [], purpose="导出回归")
        token = job.payload["refs"][0]["opaque_token"]
        assert re.fullmatch(r"[0-9a-f]{32}", token)
        assert token != format(job.payload["refs"][0]["submission_annotation_id"], "032x")
        db.refresh(job)
        assert job.payload["refs"][0]["opaque_token"] == token


def test_crop_policy_excludes_outside_clamps_intersection_and_invalidates_keypoint():
    class Raw:
        detection_confidence = .9; class_id = 0
        box = {"x1": 5, "y1": 15, "x2": 25, "y2": 35}
        keypoints = [{"x_px": 5, "y_px": 15, "confidence": .8},
                     {"x_px": 20, "y_px": 30, "confidence": .7}]
    result = transform_detection(Raw(), 9, (10, 20, 20, 20), 20, 20)
    assert result["track_id"] == 9 and result["box"] == [0.0, 0.0, 15.0, 15.0]
    assert result["keypoints"][0] == [0.0, 0.0, 0.0]
    Raw.box = {"x1": 0, "y1": 0, "x2": 5, "y2": 5}
    assert transform_detection(Raw(), 9, (10, 20, 20, 20), 20, 20) is None


def test_probe_mismatch_and_render_failure_publish_no_final(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    original = ctx.processor.probe_clip
    ctx.processor.probe_clip = lambda path, expected=None: {
        **expected, "frame_count": 999, "duration": expected["frame_count"] / expected["fps"]}
    job = _export(ctx, project, headers)
    assert job["status"] == "failed" and "result_path" not in job
    assert list(ctx.app.state.settings.exports_dir.glob("*.zip")) == []
    assert list(ctx.app.state.settings.exports_dir.glob(".export-*")) == []
    ctx.processor.probe_clip = original


def test_missing_submission_clip_entity_is_regenerated_before_packaging(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    _remove_submission_clip_files(ctx)  # Clip rows remain as published facts
    calls = len(ctx.processor.clip_calls)
    job = _export(ctx, project, headers)
    assert job["status"] == "succeeded"
    assert len(ctx.processor.clip_calls) == calls + 2
    with ctx.session_factory() as db:
        clip = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one()
        assert clip.status == "ready"


def test_missing_submission_clip_row_is_not_invented(media_ctx):
    """Removing the published asset row must not let export fabricate a new one."""
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    _remove_submission_clips(ctx)
    response = ctx.client.post(f"/api/projects/{project['id']}/export", json={"purpose": "缺失片段"}, headers=headers)
    assert response.status_code == 400
    with ctx.session_factory() as db:
        assert db.query(BackgroundJob).filter_by(job_type="export").count() == 0
        assert db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).count() == 0


def _rejected_asset(ctx):
    """Terminal rejected attempt that already published its approved subset.

    Publish-on-rejected is owned by another lane; this reproduces its observable
    DB state directly (submitted -> rejected is a legal lifecycle transition).
    """
    login = lambda username="demo", password="demo123": auth_headers(ctx.client, username, password)
    headers, project, categories, video = _setup_video_with_import(ctx, login)
    suitable = [c for c in categories if c["mouse_count_min"] <= 1 <= c["mouse_count_max"]]
    _annotate_with_mouse(ctx, headers, project, video, suitable[0]["id"], mouse_ids=[1])
    assert _submit(ctx, headers, project, video).status_code == 200
    with ctx.session_factory() as db:
        submission = db.query(Submission).filter_by(video_id=video["id"], status="submitted").one()
        annotation = db.query(SubmissionAnnotation).filter_by(submission_id=submission.id).one()
        submission.status = "rejected"
        submission.decided_at = datetime.utcnow()
        clip = Clip(submission_annotation_id=annotation.id, status="ready",
                    clip_path="rejected_export.mp4", thumbnail_path="rejected_export.jpg")
        ctx.app.state.settings.clips_dir.joinpath("rejected_export.mp4").write_bytes(b"CLIP")
        ctx.app.state.settings.thumbnails_dir.joinpath("rejected_export.jpg").write_bytes(b"THUMB")
        db.add(clip)
        db.commit()
    return headers, project


def test_rejected_submission_asset_is_exportable(media_ctx):
    """Submission.status must not gate export of an already-published asset."""
    ctx = media_ctx
    headers, project = _rejected_asset(ctx)
    job = _export(ctx, project, headers)
    assert job["status"] == "succeeded", repr(job)
    directories, files = _clip_dirs(_archive(ctx, job))
    assert len(directories) == 1 and {name.rsplit("/", 1)[1] for name in files} == FILES


def test_current_export_startup_recovers_processing_clip_and_reruns(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    worker = ctx.app.state.export_worker
    original = worker.synchronous
    worker.synchronous = False
    try:
        with ctx.session_factory() as db:
            job = __import__("app.export_jobs", fromlist=["enqueue_export_job"]).enqueue_export_job(
                db, db.get(Project, project["id"]), [], purpose="导出回归")
            job_id = job.id
            job.status, job.attempts = "running", 1
            clip = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one()
            clip.status = "processing"
            db.commit()
        worker._recover_interrupted()
        with ctx.session_factory() as db:
            assert db.get(BackgroundJob, job_id).status == "queued"
            assert db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one().status == "pending"
        worker._run_job(job_id)
        with ctx.session_factory() as db:
            assert db.get(BackgroundJob, job_id).status == "succeeded"
            assert db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one().status == "ready"
    finally:
        worker.synchronous = original


def test_exhausted_submission_media_recovery_allows_export_to_reclaim_clip(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    with ctx.session_factory() as db:
        submission = db.query(Submission).filter_by(status="approved").one()
        annotation = db.query(SubmissionAnnotation).filter_by(submission_id=submission.id).one()
        clip = db.query(Clip).filter_by(submission_annotation_id=annotation.id).one()
        media_job = db.query(BackgroundJob).filter(
            BackgroundJob.job_type == "media",
            BackgroundJob.payload["submission_id"].as_integer() == submission.id,
        ).one()
        for stored, root in ((clip.clip_path, ctx.app.state.settings.clips_dir),
                             (clip.thumbnail_path, ctx.app.state.settings.thumbnails_dir)):
            if stored:
                (root / stored).unlink(missing_ok=True)
        media_job.status = "running"
        media_job.attempts = ctx.app.state.settings.media_max_attempts
        clip.status = "processing"
        db.commit()
        exhausted_job_id, clip_id = media_job.id, clip.id

    ctx.app.state.media_worker._recover_interrupted()

    with ctx.session_factory() as db:
        exhausted = db.get(BackgroundJob, exhausted_job_id)
        assert exhausted.status == "failed"
        assert "retry limit" in exhausted.error
        assert db.get(Clip, clip_id).status == "pending"

    calls = len(ctx.processor.clip_calls)
    replacement = _export(ctx, project, headers)
    assert replacement["status"] == "succeeded"
    assert len(ctx.processor.clip_calls) == calls + 2
    with ctx.session_factory() as db:
        clip = db.get(Clip, clip_id)
        assert clip.status == "ready"
        assert (ctx.app.state.settings.clips_dir / clip.clip_path).is_file()


def test_legacy_export_payload_processing_clip_recovery_compatibility(media_ctx):
    ctx = media_ctx
    _headers, project, _categories, video, annotations = _approved(ctx)
    with ctx.session_factory() as db:
        source = db.get(Annotation, annotations[0]["id"])
        current_video = db.get(__import__("app.models", fromlist=["Video"]).Video, video["id"])
        clip = Clip(project_id=project["id"], annotation_id=source.id,
                    source_revision=current_video.media_revision, status="processing")
        job = BackgroundJob(project_id=project["id"], job_type="export", status="running",
                            payload={"annotation_ids": [source.id],
                                     "video_revisions": {str(video["id"]): current_video.annotation_revision}})
        db.add_all([clip, job]); db.commit()
        assert reset_interrupted_job_clips(db, job) == 1
        db.commit(); db.refresh(clip)
        assert clip.status == "pending"


def test_render_failure_cleans_staging_and_never_publishes_final(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    submission_annotation_id = _remove_submission_clip_files(ctx)[0]
    ctx.processor.fail_clips.add(submission_annotation_id)
    job = _export(ctx, project, headers)
    assert job["status"] == "failed" and "result_path" not in job
    assert list(ctx.app.state.settings.exports_dir.iterdir()) == []


def test_staging_cleanup_failure_keeps_published_export_running_and_not_requeued(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    worker = ctx.app.state.export_worker
    original_sync = worker.synchronous
    worker.synchronous = False
    terminal_calls = []
    worker.before_terminal_hook = lambda: terminal_calls.append(True)
    try:
        with ctx.session_factory() as db:
            queued = __import__("app.export_jobs", fromlist=["enqueue_export_job"]).enqueue_export_job(
                db, db.get(Project, project["id"]), [], purpose="导出回归")
            job_id = queued.id
        real_rmtree = shutil.rmtree

        def fail_job_staging(path, *args, **kwargs):
            if str(path).endswith(f".export-{job_id}.staging"):
                raise OSError("injected staging cleanup denial")
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr("app.export_jobs.shutil.rmtree", fail_job_staging)
        worker._run_job(job_id)
        with ctx.session_factory() as db:
            job = db.get(BackgroundJob, job_id)
            assert job.status == "running"
            assert job.error.startswith(CLEANUP_INCOMPLETE_PREFIX)
            assert "staging" in job.error and "denial" in job.error
            assert job.result_path and (ctx.app.state.settings.exports_dir / job.result_path).is_file()
            attempts = job.attempts
        assert terminal_calls == []

        worker._recover_interrupted()
        with ctx.session_factory() as db:
            recovered = db.get(BackgroundJob, job_id)
            assert recovered.status == "running" and recovered.attempts == attempts
            assert recovered.result_path == job.result_path
    finally:
        worker.before_terminal_hook = None
        worker.synchronous = original_sync


def test_colliding_directory_names_receive_stable_unique_suffix(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx, two_categories=True)
    monkeypatch.setattr("app.export_jobs.clip_directory_name", lambda annotation, submission: "same")
    job = _export(ctx, project, headers)
    directories, _files = _clip_dirs(_archive(ctx, job))
    assert len(directories) == 2
    assert len({directory.casefold() for directory in directories}) == 2


def test_colliding_category_directories_use_frozen_opaque_tokens(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, project, categories, _video, _annotations = _approved(ctx, two_categories=True)
    from app import export_jobs
    original_safe_part = export_jobs.safe_part
    monkeypatch.setattr(
        export_jobs, "safe_part",
        lambda value, **kwargs: "same" if kwargs.get("limit") == 80
        else original_safe_part(value, **kwargs),
    )
    worker = ctx.app.state.export_worker; worker.synchronous = False
    with ctx.session_factory() as db:
        job = __import__("app.export_jobs", fromlist=["enqueue_export_job"]).enqueue_export_job(
            db, db.get(Project, project["id"]), [], purpose="导出回归")
        directories = list(job.payload["category_directories"].values())
        tokens = job.payload["category_tokens"]
        assert len({name.casefold() for name in directories}) == 2
        assert all(re.fullmatch(r"[0-9a-f]{32}", token) for token in tokens.values())
        assert any(token[:12] in name for token in tokens.values() for name in directories)


def test_track_export_streams_query_without_materializing_all(media_ctx, monkeypatch):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    from app import export_jobs

    original = export_jobs.effective_detection_query
    observed = {"yield_per": None}

    class StreamingOnly:
        def __init__(self, query):
            self.query = query

        def order_by(self, *args):
            self.query = self.query.order_by(*args)
            return self

        def yield_per(self, count):
            observed["yield_per"] = count
            return self.query.yield_per(count)

        def all(self):  # pragma: no cover - this is the forbidden regression path
            raise AssertionError("track export must not materialize the detection stream with .all()")

    monkeypatch.setattr(export_jobs, "effective_detection_query",
                        lambda *args, **kwargs: StreamingOnly(original(*args, **kwargs)))
    job = _export(ctx, project, headers)
    assert job["status"] == "succeeded"
    assert observed["yield_per"] == 500


def test_active_dedupe_download_and_retry_history_compatibility(media_ctx):
    ctx = media_ctx
    headers, project, _categories, _video, _annotations = _approved(ctx)
    first = _export(ctx, project, headers); second = _export(ctx, project, headers)
    assert first["id"] != second["id"]
    response = ctx.client.get(f"/api/projects/{project['id']}/export/download", headers=headers)
    assert response.status_code == 200 and zipfile.is_zipfile(__import__("io").BytesIO(response.content))


@pytest.mark.parametrize("mouse_ids,participants", [
    ([1, 2], [{"role_key": "a", "role_name": "A", "track_ids": [1]},
              {"role_key": "a", "role_name": "B", "track_ids": [2]}]),
    ([1], [{"role_key": "a", "role_name": " ", "track_ids": [1]}]),
    ([1], [{"role_key": "a", "role_name": "A", "track_ids": [1, 1]}]),
    ([1], [{"role_key": "a", "role_name": "A", "track_ids": [1]},
           {"role_key": "b", "role_name": "B", "track_ids": [1]}]),
    ([1, 2], [{"role_key": "a", "role_name": "A", "track_ids": [1]}]),
    ([9], [{"role_key": "a", "role_name": "A", "track_ids": [9]}]),
])
def test_export_contract_rejects_malformed_participant_authority(
    tmp_path, mouse_ids, participants
):
    directory = tmp_path / "item"
    directory.mkdir()
    (directory / "clip.mp4").write_bytes(b"x")
    (directory / "tracks.json").write_text("[]", encoding="utf-8")
    (directory / "annotation.json").write_text(json.dumps({
        "behavior": "追逐", "mouse_ids": mouse_ids, "participants": participants,
        "confidence": "certain", "frame_range": {"start": 0, "end": 0},
        "time_range": {"start": 0, "end": 0.04},
    }), encoding="utf-8")
    (directory / "metadata.json").write_text(json.dumps({
        "schema_version": "1.0", "clip": {"fps": 25.0, "width": 10,
        "height": 10, "frame_count": 1},
    }), encoding="utf-8")
    with pytest.raises(MediaCommandError):
        validate_clip_directory(
            directory,
            {"fps": 25.0, "width": 10, "height": 10, "frame_count": 1, "duration": 0.04},
            TracksSummary(frame_count=1, valid_track_ids=frozenset({1, 2})),
        )


def _valid_contract_directory(tmp_path, *, fps=25.0, frame_count=100):
    directory = tmp_path / "item"
    directory.mkdir()
    (directory / "clip.mp4").write_bytes(b"x")
    (directory / "tracks.json").write_text("[]", encoding="utf-8")
    (directory / "annotation.json").write_text(json.dumps({
        "behavior": "追逐", "mouse_ids": [], "participants": [],
        "confidence": "certain", "frame_range": {"start": 0, "end": frame_count - 1},
        "time_range": {"start": 0, "end": frame_count / fps},
    }), encoding="utf-8")
    (directory / "metadata.json").write_text(json.dumps({
        "schema_version": "1.0", "clip": {"fps": fps, "width": 10,
        "height": 10, "frame_count": frame_count},
    }), encoding="utf-8")
    summary = TracksSummary(frame_count=frame_count, valid_track_ids=frozenset())
    return directory, summary


def test_export_contract_accepts_production_probe_values(tmp_path):
    directory, summary = _valid_contract_directory(
        tmp_path, fps=29.96731670997195, frame_count=238)

    validate_clip_directory(directory, {
        "fps": 30, "width": 10, "height": 10, "frame_count": 238, "duration": 7.967,
    }, summary)


def test_export_contract_fps_cumulative_drift_boundary(tmp_path):
    canonical_fps = 25.0
    frame_count = 100
    tolerance = 1 / canonical_fps + 1e-6
    boundary_fps = 1 / (1 / canonical_fps + tolerance / frame_count)
    directory, summary = _valid_contract_directory(
        tmp_path, fps=canonical_fps, frame_count=frame_count)
    probe = {"fps": boundary_fps, "width": 10, "height": 10,
             "frame_count": frame_count, "duration": frame_count / canonical_fps}

    validate_clip_directory(directory, probe, summary)
    probe["fps"] = 1 / (1 / canonical_fps + (tolerance + 1e-6) / frame_count)
    with pytest.raises(MediaCommandError, match="fps mismatch"):
        validate_clip_directory(directory, probe, summary)


@pytest.mark.parametrize("probe_update,error", [
    ({"fps": 20.0}, "fps mismatch"),
    ({"duration": 4.1}, "duration mismatch"),
    ({"frame_count": 99}, "frame_count mismatch"),
])
def test_export_contract_rejects_independent_probe_mismatches(tmp_path, probe_update, error):
    directory, summary = _valid_contract_directory(tmp_path)
    probe = {"fps": 25.0, "width": 10, "height": 10,
             "frame_count": 100, "duration": 4.0, **probe_update}

    with pytest.raises(MediaCommandError, match=error):
        validate_clip_directory(directory, probe, summary)


@pytest.mark.parametrize("field,value", [
    ("fps", 0), ("fps", -1), ("fps", float("nan")), ("fps", float("inf")),
    ("duration", 0), ("duration", -1), ("duration", float("nan")),
    ("duration", float("inf")),
])
def test_export_contract_rejects_nonpositive_or_nonfinite_probe_timing(
    tmp_path, field, value
):
    directory, summary = _valid_contract_directory(tmp_path)
    probe = {"fps": 25.0, "width": 10, "height": 10,
             "frame_count": 100, "duration": 4.0, field: value}

    with pytest.raises(MediaCommandError, match=field):
        validate_clip_directory(directory, probe, summary)


@pytest.mark.parametrize("field,value", [
    ("frame_count", 0), ("frame_count", -1), ("frame_count", 1.5),
    ("frame_count", True), ("fps", 0), ("fps", -1),
    ("fps", float("nan")), ("fps", float("inf")),
])
def test_export_contract_rejects_invalid_canonical_timing(tmp_path, field, value):
    directory, summary = _valid_contract_directory(tmp_path)
    metadata_path = directory / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["clip"][field] = value
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    probe = {"fps": 25.0, "width": 10, "height": 10,
             "frame_count": 100, "duration": 4.0}

    with pytest.raises(MediaCommandError, match=field):
        validate_clip_directory(directory, probe, summary)


def test_formal_zip_role_participants_are_snapshot_ordered_and_tracks_are_role_free(media_ctx):
    from tests.test_participant_role_track_edits import _annotation, _keys, _setup

    ctx = media_ctx
    setup = _setup(ctx)
    headers, project_id, video_id, categories = setup
    first, second = _keys(setup)
    _annotation(ctx, setup, {first: [3], second: [1]})
    assert ctx.client.post(
        f"/api/projects/{project_id}/videos/{video_id}/submit", headers=headers
    ).status_code == 200
    from tests.test_reviews import _review as review_with_context
    approved = review_with_context(ctx, headers, {"id": project_id}, {"id": video_id}, "approved")
    assert approved.status_code == 200, approved.text
    job = _export(ctx, {"id": project_id}, headers)
    assert job["status"] == "succeeded"
    path = _archive(ctx, job)
    with zipfile.ZipFile(path) as archive:
        annotation_name = next(name for name in archive.namelist() if name.endswith("/annotation.json"))
        tracks_name = next(name for name in archive.namelist() if name.endswith("/tracks.json"))
        annotation = json.loads(archive.read(annotation_name))
        tracks = json.loads(archive.read(tracks_name))
    assert annotation["participants"] == [
        {"role_key": first, "role_name": "追逐者", "track_ids": [3]},
        {"role_key": second, "role_name": "被追逐者", "track_ids": [1]},
    ]
    assert sorted(track for item in annotation["participants"] for track in item["track_ids"]) \
        == annotation["mouse_ids"] == [1, 3]
    assert all("role" not in detection and "participants" not in detection
               for frame in tracks for detection in frame["detections"])
