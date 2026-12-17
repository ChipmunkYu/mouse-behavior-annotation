from sqlalchemy import event

from app.models import Annotation, BackgroundJob, BehaviorCategory, Clip, ProjectMembership, Video
from app.media_jobs import media_dedupe_key


def test_page_limits_search_filters_and_legacy_contract(ctx, login_headers):
    headers = login_headers()
    pid = ctx.client.post("/api/projects", json={"name": "paged"}, headers=headers).json()["id"]
    with ctx.session_factory() as db:
        membership = db.query(ProjectMembership).filter_by(project_id=pid).one()
        db.add_all([Video(project_id=pid, filename=f"mouse_{i:04}.mp4",
                          assignee_membership_id=membership.id) for i in range(1003)])
        db.add(Video(project_id=pid, filename="unassigned.mp4"))
        db.commit()
    base = f"/api/projects/{pid}/videos"
    first = ctx.client.get(base + "/page", headers=headers)
    assert first.status_code == 200, first.text
    assert len(first.json()["items"]) == 50 and first.json()["total"] == 1003
    second = ctx.client.get(base + "/page?page=2", headers=headers).json()
    assert not ({r["id"] for r in first.json()["items"]} & {r["id"] for r in second["items"]})
    found = ctx.client.get(base + "/page?q=mouse_1002", headers=headers).json()
    assert found["total"] == 1 and found["items"][0]["filename"] == "mouse_1002.mp4"
    pending = ctx.client.get(base + "/page?view=unassigned", headers=headers).json()
    assert pending["total"] == 1 and pending["items"][0]["filename"] == "unassigned.mp4"
    assert isinstance(ctx.client.get(base, headers=headers).json(), list)
    for query in ("page=0", "page_size=101", "page_size=0"):
        assert ctx.client.get(base + "/page?" + query, headers=headers).status_code == 422
    other = ctx.create_user("outsider")
    denied = ctx.client.get(base + "/page", headers=login_headers("outsider", "pw123"))
    assert other and denied.status_code == 403


def test_page_bulk_media_queries_are_bounded_and_match_detail(ctx, login_headers):
    headers = login_headers()
    pid = ctx.client.post("/api/projects", json={"name": "bulk-media"}, headers=headers).json()["id"]
    categories = ctx.configure_and_lock_minimal_scheme(pid, headers)
    with ctx.session_factory() as db:
        membership = db.query(ProjectMembership).filter_by(project_id=pid).one()
        category = db.get(BehaviorCategory, categories[0]["id"])
        videos = [Video(project_id=pid, filename=f"approved-{i}.mp4",
                        assignee_membership_id=membership.id) for i in range(60)]
        db.add_all(videos); db.flush()
        first_id = videos[-1].id
        annotation = Annotation(video_id=first_id, annotator_id=membership.user_id,
                                category_id=category.id, start_time=0, end_time=1, start_frame=0, end_frame=30)
        db.add(annotation); db.flush()
        db.add(Clip(annotation_id=annotation.id, source_revision=1, status="ready",
                    clip_path="missing.mp4", thumbnail_path="missing.jpg"))
        for video in videos:
            video.workflow_status = "approved"
        db.add(BackgroundJob(project_id=pid, job_type="media", status="succeeded", progress=100,
                            dedupe_key=media_dedupe_key(first_id, 1), payload={"large_unused": "x" * 10000}))
        db.commit()
        engine = db.get_bind()
    statements = []
    def capture(_conn, _cursor, sql, *_args):
        if sql.lstrip().upper().startswith("SELECT"):
            statements.append(sql)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = ctx.client.get(f"/api/projects/{pid}/videos/page", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 50
    assert len(statements) <= 12, statements
    assert not any("heuristic_input" in sql for sql in statements)
    assert not any("background_jobs.payload" in sql for sql in statements)
    row = next(r for r in response.json()["items"] if r["id"] == first_id)
    detail = ctx.client.get(f"/api/projects/{pid}/videos/{first_id}/media-status", headers=headers)
    assert row["media_status"] == detail.json()
    assert row["media_status"]["total"] == 1 and row["media_status"]["pending"] == 1
    assert row["media_status"]["latest_job"]["status"] == "succeeded"


def test_page_preserves_immutable_heuristic_media_authority(media_ctx):
    from tests.test_heuristic_judgment import setup_project, upload, save, approve
    headers, pid, categories = setup_project(media_ctx)
    _, completion = upload(media_ctx, headers, pid)
    vid = completion["video_id"]
    base = f"/api/projects/{pid}/videos/{vid}"
    save(media_ctx, base, headers, categories[0])
    from tests.test_heuristic_judgment import submit
    submit(media_ctx, base, headers)
    approve(media_ctx, base, headers)
    response = media_ctx.client.get(f"/api/projects/{pid}/videos/page?view=all", headers=headers)
    assert response.status_code == 200, response.text
    summary = response.json()["items"][0]["media_status"]
    detail = media_ctx.client.get(base + "/media-status", headers=headers)
    assert summary == detail.json()
    assert summary["total"] == 1 and summary["ready"] == 1
