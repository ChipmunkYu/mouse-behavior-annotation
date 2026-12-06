"""验收：视频元数据创建 / 列表 / 流。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import event

from app.models import ProjectMembership, Video
from app.routers import videos as videos_module
from app.schemas import DistanceCalibrationPut


def _set_storage_path(ctx, video_id: int, path: str) -> None:
    with ctx.session_factory() as db:
        db.get(Video, video_id).storage_path = path
        db.commit()


def test_create_and_list_video(ctx, login_headers):
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "视频项目"}, headers=headers
    ).json()
    pid = project["id"]

    resp = ctx.client.post(
        f"/api/projects/{pid}/videos",
        json={
            "filename": "cage1.mp4",
            "duration": 300.5,
            "fps": 30.0,
            "width": 1920,
            "height": 1080,
            "status": "metadata",
        },
        headers=headers,
    )
    assert resp.status_code == 201
    video = resp.json()
    assert video["filename"] == "cage1.mp4"
    assert video["duration"] == 300.5
    assert video["fps"] == 30.0
    assert video["width"] == 1920
    assert video["height"] == 1080

    items = ctx.client.get(f"/api/projects/{pid}/videos", headers=headers).json()
    assert len(items) == 1
    assert items[0]["id"] == video["id"]

    # 非成员不可见
    alice_id = ctx.create_user("alice")
    alice_headers = login_headers(username="alice", password="pw123")
    assert (
        ctx.client.get(f"/api/projects/{pid}/videos", headers=alice_headers).status_code == 403
    )


def test_list_skips_heuristic_input_through_serialization(ctx, login_headers):
    headers = login_headers()
    pid = ctx.client.post("/api/projects", json={"name": "列表轻量查询"}, headers=headers).json()["id"]
    base = f"/api/projects/{pid}/videos"
    with ctx.session_factory() as db:
        mid = db.query(ProjectMembership).filter_by(project_id=pid).one().id
        rows = [Video(project_id=pid, filename=f"{source}.mp4", source=source,
                      judgment_status="pending" if source == "heuristic" else None,
                      heuristic_input={"payload": "x" * 10000} if source == "heuristic" else None)
                for source in ("manual", "heuristic")]
        db.add_all(rows)
        db.commit()
        manual_id, heuristic_id = [row.id for row in rows]
        engine = db.get_bind()

    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        for query, expected in (
            ("", {manual_id, heuristic_id}),
            ("?source=manual", {manual_id}),
            ("?source=heuristic&view=unassigned&workflow_status=draft", {heuristic_id}),
            ("?view=mine", set()),
        ):
            statements.clear()
            response = ctx.client.get(base + query, headers=headers)
            assert response.status_code == 200, response.text
            assert {item["id"] for item in response.json()} == expected
            assert all("heuristic_input" not in item for item in response.json())
            video_selects = [sql for sql in statements if "FROM videos" in sql]
            assert len(video_selects) == 1
            assert all("heuristic_input" not in sql.lower() for sql in statements)

        statements.clear()
        detail = ctx.client.get(f"{base}/{heuristic_id}", headers=headers)
        assert detail.status_code == 200
        assert any("videos.heuristic_input" in sql for sql in statements)
        claim = ctx.client.post(f"{base}/{heuristic_id}/claim", headers=headers)
        assert claim.status_code == 200, claim.text
        assert claim.json()["assignee_membership_id"] == mid
        statements.clear()
        mine = ctx.client.get(f"{base}?view=mine&assignee_membership_id={mid}", headers=headers)
        assert mine.status_code == 200
        assert [item["id"] for item in mine.json()] == [heuristic_id]
        assert all("heuristic_input" not in sql.lower() for sql in statements)
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_unusable_heuristic_hidden_but_history_and_assignment_totals_retained(ctx, login_headers):
    headers = login_headers()
    pid = ctx.client.post("/api/projects", json={"name": "不可用历史"}, headers=headers).json()["id"]
    base = f"/api/projects/{pid}/videos"
    with ctx.session_factory() as db:
        membership = db.query(ProjectMembership).filter_by(project_id=pid).one()
        mid = membership.id
        rows = [
            Video(project_id=pid, filename=f"{source}-{status}.mp4", source=source,
                  judgment_status=("unusable" if status == "unusable" else "pending") if source == "heuristic" else None,
                  heuristic_input={} if source == "heuristic" else None,
                  workflow_status=status, assignee_membership_id=mid)
            for source, status in (("heuristic", "unusable"), ("heuristic", "draft"),
                                   ("manual", "draft"), ("manual", "unusable"))
        ]
        db.add_all(rows)
        db.commit()
        hidden_id, *visible_ids = [row.id for row in rows]

    for query in ("", "?view=all", "?view=mine"):
        response = ctx.client.get(base + query, headers=headers)
        assert response.status_code == 200
        assert {item["id"] for item in response.json()} == set(visible_ids)
    for query in ("?source=heuristic&workflow_status=unusable", "?view=mine&workflow_status=unusable"):
        response = ctx.client.get(base + query, headers=headers)
        assert hidden_id not in {item["id"] for item in response.json()}
    assert ctx.client.get(base + "?view=unassigned", headers=headers).json() == []

    detail = ctx.client.get(f"{base}/{hidden_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["workflow_status"] == "unusable"
    assert detail.json()["assignee_membership_id"] == mid
    stats = ctx.client.get(f"/api/projects/{pid}/assignment-stats", headers=headers).json()
    assert stats["total"] == 4
    assert next(item for item in stats["by_assignee"] if item["assignee_membership_id"] == mid)["total"] == 4

    other_pid = ctx.client.post("/api/projects", json={"name": "另一项目"}, headers=headers).json()["id"]
    assert ctx.client.get(f"/api/projects/{other_pid}/videos/{hidden_id}", headers=headers).status_code == 404
    assert ctx.client.get(f"{base}/999999", headers=headers).status_code == 404
    assert ctx.client.get(f"{base}/{hidden_id}").status_code == 401
    outsider_id = ctx.create_user("history-outsider")
    outsider_headers = login_headers(username="history-outsider", password="pw123")
    assert ctx.client.get(f"{base}/{hidden_id}", headers=outsider_headers).status_code == 403
    ctx.add_member(pid, outsider_id, role="viewer")
    assert ctx.client.get(f"{base}/{hidden_id}", headers=outsider_headers).status_code == 403
    with ctx.session_factory() as db:
        retained = db.get(Video, hidden_id)
        assert retained.workflow_status == "unusable"
        assert retained.assignee_membership_id == mid


def test_put_and_delete_distance_calibration(ctx, login_headers):
    headers = login_headers()
    project = ctx.client.post("/api/projects", json={"name": "标定项目"}, headers=headers).json()
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "calibration.mp4", "width": 100, "height": 80},
        headers=headers,
    ).json()
    url = f"/api/projects/{project['id']}/videos/{video['id']}/distance-calibration"
    body = {"point_a": {"x": 10, "y": 10}, "point_b": {"x": 40, "y": 50}, "distance_cm": 25}

    response = ctx.client.put(url, json=body, headers=headers)
    assert response.status_code == 200
    assert response.json()["distance_calibration"] == {**body, "cm_per_pixel": 0.5}
    assert ctx.client.put(url, json={**body, "point_b": body["point_a"]}, headers=headers).status_code == 422
    assert ctx.client.put(url, json={**body, "point_b": {"x": 101, "y": 50}}, headers=headers).status_code == 422
    assert ctx.client.put(url, json={**body, "distance_cm": "25"}, headers=headers).status_code == 422

    response = ctx.client.delete(url, headers=headers)
    assert response.status_code == 200
    assert response.json()["distance_calibration"] is None


@pytest.mark.parametrize("invalid", [True, "25", float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("field", ["x", "distance_cm"])
def test_distance_calibration_rejects_non_json_or_nonfinite_numbers(field, invalid):
    body = {"point_a": {"x": 10, "y": 10}, "point_b": {"x": 40, "y": 50}, "distance_cm": 25}
    if field == "x":
        body["point_a"]["x"] = invalid
    else:
        body[field] = invalid

    with pytest.raises(ValidationError):
        DistanceCalibrationPut.model_validate(body)


def test_unassigned_view_only_lists_drafts_and_combines_workflow_filter(ctx, login_headers):
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "待领取筛选"}, headers=headers
    ).json()
    videos = [
        ctx.client.post(
            f"/api/projects/{project['id']}/videos",
            json={"filename": f"{status}.mp4"},
            headers=headers,
        ).json()
        for status in ("draft", "submitted", "approved", "rejected")
    ]
    with ctx.session_factory() as db:
        for video, status in zip(videos, ("draft", "submitted", "approved", "rejected")):
            db.get(Video, video["id"]).workflow_status = status
        db.commit()

    unassigned = ctx.client.get(
        f"/api/projects/{project['id']}/videos?view=unassigned", headers=headers
    ).json()
    assert [item["workflow_status"] for item in unassigned] == ["draft"]

    draft = ctx.client.get(
        f"/api/projects/{project['id']}/videos?view=unassigned&workflow_status=draft",
        headers=headers,
    ).json()
    submitted = ctx.client.get(
        f"/api/projects/{project['id']}/videos?view=unassigned&workflow_status=submitted",
        headers=headers,
    ).json()
    assert [item["id"] for item in draft] == [videos[0]["id"]]
    assert submitted == []


def test_stream_404_without_storage_path(ctx, login_headers):
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目"}, headers=headers
    ).json()
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "nofile.mp4"},
        headers=headers,
    ).json()
    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=headers)
    assert resp.status_code == 404


def test_stream_serves_file(ctx, tmp_path, login_headers):
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目2"}, headers=headers
    ).json()

    # 文件必须位于配置的视频目录（data_dir/videos）内
    video_file = tmp_path / "videos" / "clip.mp4"
    video_file.parent.mkdir(parents=True, exist_ok=True)
    video_file.write_bytes(b"FAKE-VIDEO-BYTES")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "clip.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], str(video_file))

    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=headers)
    assert resp.status_code == 200
    assert resp.content == b"FAKE-VIDEO-BYTES"


def test_stream_relative_path_within_videos_dir(ctx, tmp_path, login_headers):
    """相对路径按 data/videos/ 解析，且不允许逃逸到视频目录之外。"""
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目4"}, headers=headers
    ).json()

    video_file = tmp_path / "videos" / "relclip.mp4"
    video_file.parent.mkdir(parents=True, exist_ok=True)
    video_file.write_bytes(b"REL-BYTES")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "relclip.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], "relclip.mp4")

    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=headers)
    assert resp.status_code == 200
    assert resp.content == b"REL-BYTES"


def test_stream_outside_videos_dir_rejected(ctx, tmp_path, login_headers):
    """安全边界：绝对路径指向视频目录外的文件 → 404，禁止任意文件读取。"""
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目5"}, headers=headers
    ).json()

    sensitive = tmp_path / "sensitive.txt"  # 在 videos_dir 之外
    sensitive.write_text("secret")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "evil.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], str(sensitive))

    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=headers)
    assert resp.status_code == 404


def test_stream_traversal_rejected(ctx, tmp_path, login_headers):
    """安全边界：../ 路径穿越不允许逃出视频目录。"""
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目6"}, headers=headers
    ).json()

    sensitive = tmp_path / "sensitive2.txt"  # data_dir 根下，视频目录之外
    sensitive.write_text("secret")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "evil.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], "../sensitive2.txt")

    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=headers)
    assert resp.status_code == 404


def test_stream_storage_path_missing_on_disk(ctx, login_headers):
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目3"}, headers=headers
    ).json()
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "ghost.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], r"C:\does\not\exist\ghost.mp4")
    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=headers)
    assert resp.status_code == 404


def test_stream_non_member_rejected(ctx, login_headers):
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "私有视频"}, headers=headers
    ).json()
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "private.mp4"},
        headers=headers,
    ).json()

    alice_id = ctx.create_user("alice")
    alice_headers = login_headers(username="alice", password="pw123")
    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=alice_headers)
    assert resp.status_code == 403


def test_stream_active_member_allowed(ctx, tmp_path, login_headers):
    """active 成员（非 owner）可流式读取视频。"""
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目-活动成员"}, headers=headers
    ).json()
    video_file = tmp_path / "videos" / "member.mp4"
    video_file.parent.mkdir(parents=True, exist_ok=True)
    video_file.write_bytes(b"MEMBER-BYTES")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "member.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], str(video_file))

    alice_id = ctx.create_user("alice")
    alice_headers = login_headers(username="alice", password="pw123")
    ctx.add_member(project["id"], alice_id)  # 默认 status=active

    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=alice_headers)
    assert resp.status_code == 200
    assert resp.content == b"MEMBER-BYTES"


def test_stream_inactive_membership_rejected(ctx, tmp_path, login_headers):
    """成员存在但 status != active → 403，复用与 upload 一致的稳定文案。"""
    headers = login_headers()
    project = ctx.client.post(
        "/api/projects", json={"name": "流项目-停用成员"}, headers=headers
    ).json()
    video_file = tmp_path / "videos" / "private2.mp4"
    video_file.parent.mkdir(parents=True, exist_ok=True)
    video_file.write_bytes(b"SECRET-BYTES")
    video = ctx.client.post(
        f"/api/projects/{project['id']}/videos",
        json={"filename": "private2.mp4"},
        headers=headers,
    ).json()
    _set_storage_path(ctx, video["id"], str(video_file))

    alice_id = ctx.create_user("alice")
    alice_headers = login_headers(username="alice", password="pw123")
    with ctx.session_factory() as db:
        db.add(
            ProjectMembership(
                project_id=project["id"], user_id=alice_id, role="member", status="inactive"
            )
        )
        db.commit()

    resp = ctx.client.get(f"/api/videos/{video['id']}/stream", headers=alice_headers)
    assert resp.status_code == 403
    assert resp.json()["detail"] == videos_module.ERR_MEMBERSHIP_INACTIVE
