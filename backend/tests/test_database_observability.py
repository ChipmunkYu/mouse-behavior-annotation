from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json

from fastapi import Depends
import pytest

from app.database import get_db
from app.models import User, Video


def events(ctx):
    path = ctx.raw_client.app.state.settings.data_dir / "logs/db-connections.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_request_connection_pair_and_private_inputs(ctx, login_headers):
    headers = login_headers()
    headers["X-Private-Header"] = "HEADER_SECRET"
    result = ctx.client.get("/api/projects?token=QUERY_SECRET", headers=headers)
    assert result.status_code == 200
    ctx.client.get("/PRIVATE_PATH_SECRET", headers=headers)
    ctx.client.post("/api/auth/login", json={"username": "demo", "password": "BODY_SECRET"})
    rows = events(ctx)
    borrowed = [row for row in rows if row["event"] == "db_checkout" and row.get("route") == "/api/projects"]
    assert borrowed
    returned = {row["lease_id"]: row for row in rows if row["event"] == "db_checkin"}
    ended = {row["request_id"]: row for row in rows if row["event"] == "request_end"}
    for row in borrowed:
        match = returned[row["lease_id"]]
        assert row["connection_id"] == match["connection_id"]
        assert row["request_id"] == match["request_id"]
        assert match["held_ms"] >= 0
        assert ended[row["request_id"]]["status"] == 200
    text = json.dumps(rows)
    for secret in ("HEADER_SECRET", "QUERY_SECRET", "BODY_SECRET", "PRIVATE_PATH_SECRET",
                   headers["Authorization"], "demo123"):
        assert secret not in text


def test_exception_returns_connection_and_keeps_exception_text_private(ctx):
    def fail(db=Depends(get_db)):
        db.query(User.id).first()
        raise RuntimeError("EXCEPTION_SECRET")
    ctx.raw_client.app.add_api_route("/_test/db-error", fail)
    with pytest.raises(RuntimeError, match="EXCEPTION_SECRET"):
        ctx.client.get("/_test/db-error")
    rows = events(ctx)
    borrowed = next(row for row in rows if row["event"] == "db_checkout"
                    and row.get("route") == "/_test/db-error")
    assert any(row["event"] == "db_checkin" and row["lease_id"] == borrowed["lease_id"] for row in rows)
    ended = next(row for row in rows if row["event"] == "request_end"
                 and row["request_id"] == borrowed["request_id"])
    assert ended["status"] == 500 and ended["error_type"] == "RuntimeError"
    assert "EXCEPTION_SECRET" not in json.dumps(rows)


@pytest.mark.parametrize("cancel", [False, True], ids=["completed", "cancelled"])
def test_video_response_releases_database_before_transport(ctx, login_headers, cancel):
    headers = login_headers()
    project = ctx.client.post("/api/projects", json={"name": "held-response"}, headers=headers).json()
    video = ctx.client.post(f"/api/projects/{project['id']}/videos",
                            json={"filename": "held.mp4"}, headers=headers).json()
    path = ctx.raw_client.app.state.settings.videos_dir / "held.mp4"
    path.write_bytes(b"video-bytes")
    with ctx.session_factory() as db:
        db.get(Video, video["id"]).storage_path = str(path)
        db.commit()
    observer = ctx.raw_client.app.state.connection_observer

    async def scenario():
        blocked, release = asyncio.Event(), asyncio.Event()
        statuses = []
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": f"/api/videos/{video['id']}/stream", "query_string": b"",
                 "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
                 "headers": [(b"authorization", headers["Authorization"].encode())]}
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message):
            if message["type"] == "http.response.start":
                statuses.append(message["status"])
            if message["type"] == "http.response.body":
                blocked.set()
                await release.wait()
        task = asyncio.create_task(ctx.raw_client.app(scope, receive, send))
        try:
            await asyncio.wait_for(blocked.wait(), 5)
            assert statuses == [200]
            await asyncio.sleep(0.025)
            observer.snapshot()
            snapshot = [row for row in events(ctx) if row["event"] == "db_connections_snapshot"][-1]
            assert snapshot["active_count"] == 0
            loan = next(row for row in events(ctx) if row["event"] == "db_checkout"
                        and row.get("video_id") == video["id"])
            assert loan["route"] == "/api/videos/{video_id}/stream"
            assert loan["owner_kind"] == "request"
            assert any(row["event"] == "db_checkin" and row["lease_id"] == loan["lease_id"]
                       for row in events(ctx))
            assert ctx.raw_client.app.state.database_request_limiter.borrowed_tokens == 0
        finally:
            if cancel:
                task.cancel()
            release.set()
            try:
                await asyncio.wait_for(task, 5)
            except asyncio.CancelledError:
                assert cancel
        observer.snapshot()
        assert [row for row in events(ctx) if row["event"] == "db_connections_snapshot"][-1]["active_count"] == 0
        assert any(row["event"] == "db_checkin" and row["lease_id"] == loan["lease_id"] for row in events(ctx))
    asyncio.run(scenario())


def test_background_job_identity_does_not_leak_between_threads(ctx):
    worker = ctx.raw_client.app.state.export_worker
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(worker._run_job, 999999).result(timeout=5)
        def unlabelled_query():
            with ctx.session_factory() as db:
                db.query(User.id).first()
        executor.submit(unlabelled_query).result(timeout=5)
    rows = [row for row in events(ctx) if row["event"] == "db_checkout"]
    assert any(row.get("job_id") == 999999 and row.get("job_type") == "export_or_prewarm" for row in rows)
    assert rows[-1]["owner_kind"] == "system" and "job_id" not in rows[-1]


def test_logging_failure_does_not_change_request_result(ctx, login_headers, monkeypatch):
    headers = login_headers()
    def broken(*args, **kwargs):
        raise OSError("logging unavailable")
    monkeypatch.setattr(ctx.raw_client.app.state.connection_observer.logger, "info", broken)
    response = ctx.client.get("/api/projects", headers=headers)
    assert response.status_code == 200


def test_invalidated_connection_leaves_no_stale_loan(ctx):
    with ctx.session_factory() as db:
        engine = db.get_bind()
    with engine.connect() as connection:
        connection.invalidate()
    ctx.raw_client.app.state.connection_observer.snapshot()
    rows = events(ctx)
    assert [row for row in rows if row["event"] == "db_connections_snapshot"][-1]["active_count"] == 0
    borrowed = [row for row in rows if row["event"] == "db_checkout"][-1]
    assert any(row["event"] == "db_checkin" and row["lease_id"] == borrowed["lease_id"] for row in rows)


def test_log_rotation_keeps_bounded_history(ctx):
    observer = ctx.raw_client.app.state.connection_observer
    handler = observer.logger.handlers[0]
    assert handler.maxBytes == 20 * 1024 * 1024 and handler.backupCount == 4
    handler.maxBytes = 300
    for index in range(10):
        observer.emit("rotation_check", index=index)
    directory = ctx.raw_client.app.state.settings.data_dir / "logs"
    paths = list(directory.glob("db-connections.jsonl*"))
    assert 1 < len(paths) <= 5
    assert events(ctx)[-1]["index"] == 9
