"""验收：导出字段与类别名。"""
from __future__ import annotations

import pytest
from datetime import datetime

EXPECTED_FIELDS = {
    "annotation_id",
    "video_id",
    "clip_file",
    "start_time",
    "end_time",
    "start_frame",
    "end_frame",
    "behavior",
    "mouse_ids",
    "participants",
    "detection_import_revision",
    "identity_revision",
    "crop_region",
    "confidence",
    "annotator",
    "reviewer",
    "review_status",
}


def test_export_event_fields_and_behavior_name(ctx):
    setup = ctx.make_project_with_video()
    headers, project, categories, video = setup["headers"], setup["project"], setup["categories"], setup["video"]
    base_url = f"/api/projects/{project['id']}/videos/{video['id']}/annotations"

    # 用中文类别名标注，带 crop_region
    cat = next(c for c in categories if c["name"] == "奔跑")
    created = ctx.client.post(
        base_url,
        json={
            "category_id": cat["id"],
            "mouse_ids": [1],
            "start_time": 5.0,
            "end_time": 8.5,
            "start_frame": 125,
            "end_frame": 212,
            "confidence": "certain",
            "crop_region": {"x": 10, "y": 20, "w": 50, "h": 30},
        },
        headers=headers,
    )
    assert created.status_code == 201

    resp = ctx.client.get(f"{base_url}/export", headers=headers)
    assert resp.status_code == 200
    events = resp.json()
    assert len(events) == 1
    ev = events[0]

    assert set(ev.keys()) == EXPECTED_FIELDS
    assert ev["annotation_id"] == created.json()["id"]
    assert ev["video_id"] == f"video_{video['id']}"
    assert ev["clip_file"] is None
    assert ev["start_time"] == pytest.approx(125 / 25)
    assert ev["end_time"] == pytest.approx(213 / 25)
    assert ev["start_frame"] == 125
    assert ev["end_frame"] == 212
    assert ev["behavior"] == "奔跑"  # 类别名
    assert ev["mouse_ids"] == [1]
    assert ev["participants"] == []
    assert ev["detection_import_revision"] == 0
    assert ev["identity_revision"] == 0
    assert ev["crop_region"] == {"x": 10, "y": 20, "w": 50, "h": 30}
    assert ev["confidence"] == "certain"
    assert ev["annotator"] == "demo"
    assert ev["reviewer"] is None
    assert ev["review_status"] == "pending"


def test_export_empty_video(ctx):
    setup = ctx.make_project_with_video()
    headers, project, video = setup["headers"], setup["project"], setup["video"]
    resp = ctx.client.get(
        f"/api/projects/{project['id']}/videos/{video['id']}/annotations/export",
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json() == []


def test_export_non_member_rejected(ctx, login_headers):
    setup = ctx.make_project_with_video()
    project, video = setup["project"], setup["video"]
    alice_id = ctx.create_user("alice")
    alice_headers = login_headers(username="alice", password="pw123")
    resp = ctx.client.get(
        f"/api/projects/{project['id']}/videos/{video['id']}/annotations/export",
        headers=alice_headers,
    )
    assert resp.status_code == 403


def test_export_multiple_annotations_ordered(ctx):
    setup = ctx.make_project_with_video()
    headers, project, categories, video = setup["headers"], setup["project"], setup["categories"], setup["video"]
    base_url = f"/api/projects/{project['id']}/videos/{video['id']}/annotations"

    for cat, t0 in ((categories[0], 1.0), (categories[1], 10.0)):
        resp = ctx.client.post(
            base_url,
            json={
                "category_id": cat["id"],
                "mouse_ids": list(range(1, cat["mouse_count_min"] + 1)),
                "start_time": t0,
                "end_time": t0 + 2.0,
                "start_frame": int(t0 * 25),
                "end_frame": int((t0 + 2.0) * 25),
            },
            headers=headers,
        )
        assert resp.status_code == 201

    events = ctx.client.get(f"{base_url}/export", headers=headers).json()
    assert len(events) == 2
    assert [e["start_time"] for e in events] == [1.0, 10.0]
    assert events[0]["behavior"] == categories[0]["name"]
    assert events[1]["behavior"] == categories[1]["name"]


def test_asset_rows_ignore_submission_status_and_require_clip(media_ctx):
    """Published asset rows are keyed by Clip existence, not Submission.status."""
    from app.export_jobs import asset_rows
    from app.models import Clip, Submission

    from tests.test_project_export import _approved

    ctx = media_ctx
    _headers, project, _categories, _video, _annotations = _approved(ctx)
    with ctx.session_factory() as db:
        assert len(asset_rows(db, project["id"], None)) == 1
        db.query(Submission).one().status = "superseded"
        db.commit()
        assert len(asset_rows(db, project["id"], None)) == 1
        clip = db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).one()
        clip.retired_at = datetime.utcnow(); clip.retired_reason = "taxonomy migration"; db.commit()
        assert asset_rows(db, project["id"], None) == []
        clip.retired_at = None; clip.retired_reason = None; db.commit()
        db.query(Clip).filter(Clip.submission_annotation_id.is_not(None)).delete()
        db.commit()
        assert asset_rows(db, project["id"], None) == []
