import asyncio
import json

from anyio import to_thread
from fastapi import Depends
from urllib.parse import urlsplit

from app import database as db_mod
from app.database import get_db
from app.models import User, Video


async def drive(app, path, headers=None):
    messages = []
    url = urlsplit(path)
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "http_version": "1.1", "method": "GET", "scheme": "http", "path": url.path,
             "query_string": url.query.encode(), "root_path": "", "server": ("testserver", 80),
             "client": ("127.0.0.1", 1),
             "headers": [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()]}
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    async def send(message):
        messages.append(message)
    await app(scope, receive, send)
    status = next(message["status"] for message in messages if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in messages)
    return status, body


def test_concurrent_auth_requests_complete_and_return_all_leases(ctx, login_headers):
    headers = login_headers()
    async def scenario():
        results = await asyncio.wait_for(asyncio.gather(*[
            drive(ctx.raw_client.app, "/api/auth/me", headers) for _ in range(60)
        ]), 15)
        assert all(status == 200 for status, _ in results)
        assert ctx.raw_client.app.state.database_request_limiter.borrowed_tokens == 0
    asyncio.run(scenario())
    path = ctx.raw_client.app.state.settings.data_dir / "logs/db-connections.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert max(row.get("active_count", 0) for row in rows if row["event"] == "db_checkout") <= 10


def test_admission_waiting_is_bounded_and_does_not_block_health(ctx, monkeypatch):
    monkeypatch.setattr(db_mod, "DATABASE_QUEUE_TIMEOUT", 0.1)
    app = ctx.raw_client.app
    async def scenario():
        release, full = asyncio.Event(), asyncio.Event()
        entered = 0
        async def hold(db=Depends(get_db)):
            nonlocal entered
            await to_thread.run_sync(lambda: db.query(User.id).first())
            entered += 1
            if entered == 10:
                full.set()
            await release.wait()
            return {"ok": True}
        app.add_api_route("/_test/held-db", hold)
        holders = [asyncio.create_task(drive(app, "/_test/held-db")) for _ in range(10)]
        try:
            await asyncio.wait_for(full.wait(), 5)
            health, _ = await asyncio.wait_for(drive(app, "/api/health"), 1)
            assert health == 200
            status, body = await drive(app, "/_test/held-db")
            assert status == 503 and json.loads(body)["detail"]["code"] == "database_busy"
            waiter = asyncio.create_task(drive(app, "/_test/held-db"))
            await asyncio.sleep(0.01)
            waiter.cancel()
            try:
                await waiter
            except asyncio.CancelledError:
                pass
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*holders), 5)
        assert app.state.database_request_limiter.borrowed_tokens == 0
    asyncio.run(scenario())


def test_mixed_page_and_gateway_auth_burst_returns_success(ctx, login_headers):
    headers = login_headers()
    pid = ctx.client.post("/api/projects", json={"name": "burst"}, headers=headers).json()["id"]
    with ctx.session_factory() as db:
        db.add_all([Video(project_id=pid, filename=f"approved-{i}.mp4", workflow_status="approved")
                    for i in range(120)])
        db.commit()
    async def scenario():
        app = ctx.raw_client.app
        results = await asyncio.wait_for(asyncio.gather(*[
            drive(app, "/api/auth/me", headers) for _ in range(40)
        ], *[
            drive(app, f"/api/projects/{pid}/videos/page?view=all", headers) for _ in range(20)
        ]), 20)
        assert all(status == 200 for status, _ in results)
        for _, body in results[40:]:
            assert len(json.loads(body)["items"]) == 50
        assert app.state.database_request_limiter.borrowed_tokens == 0
    asyncio.run(scenario())
