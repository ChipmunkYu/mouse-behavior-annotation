"""候选运行时隔离验收：临时SQLite及ASGI请求，不读取生产配置或数据库。"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

from fastapi import FastAPI
from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from app.database_observability import ConnectionObserver, DatabaseRequestContext


async def check(work):
    directory = work / "smoke-data"
    directory.mkdir(parents=True, exist_ok=False)
    engine = create_engine("sqlite:///" + str(directory / "probe.db"))
    observer = ConnectionObserver(engine)
    observer.configure(directory)
    app = FastAPI()
    app.add_middleware(DatabaseRequestContext, observer=observer)

    @app.get("/probe/{video_id}")
    def probe(video_id: int):
        with engine.connect():
            # 真实占用超过一个10秒周期，验证独立监控线程而非手动调用快照。
            time.sleep(10.5)
        return {"ok": True}

    messages = []
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": "/probe/17", "query_string": b"token=PRIVATE_PROBE_MARKER",
             "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
             "headers": [(b"authorization", b"Bearer PRIVATE_PROBE_MARKER")]}
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    async def send(message):
        messages.append(message)
    observer.start()
    try:
        print("DB_LOG_PROBE_BEGIN isolated_sqlite=1 timeout_seconds=25", flush=True)
        await asyncio.wait_for(app(scope, receive, send), timeout=25)
    finally:
        observer.stop()
        engine.dispose()
    assert next(m for m in messages if m["type"] == "http.response.start")["status"] == 200
    text = (directory / "logs/db-connections.jsonl").read_text()
    assert "PRIVATE_PROBE_MARKER" not in text
    rows = [json.loads(line) for line in text.splitlines()]
    borrowed = next(row for row in rows if row["event"] == "db_checkout")
    returned = next(row for row in rows if row["event"] == "db_checkin"
                    and row["lease_id"] == borrowed["lease_id"])
    snapshots = [row for row in rows if row["event"] == "db_connections_snapshot"
                 and any(item["lease_id"] == borrowed["lease_id"] for item in row["connections"])]
    assert snapshots and borrowed["video_id"] == 17 and borrowed["route"] == "/probe/{video_id}"
    assert returned["held_ms"] >= 10000
    ended = next(row for row in rows if row["event"] == "request_end")
    assert ended["request_id"] == borrowed["request_id"] == returned["request_id"]
    result = dict(status="complete", scope="isolated candidate SQLite/ASGI only",
                  production_database_access=False, periodic_held_snapshot=True,
                  request_connection_correlation=True, held_ms=returned["held_ms"],
                  private_inputs_absent=True, event_count=len(rows))
    (work / "candidate-verification.json").write_text(json.dumps(result, indent=2) + "\n")
    print("DB_LOG_PROBE_COMPLETE", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    args = parser.parse_args()
    asyncio.run(check(args.work.resolve()))
