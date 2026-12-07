"""请求/后台任务与真实连接借还的关联日志；不改变连接或事务策略。"""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from itertools import count
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import threading
import time
import traceback
from uuid import uuid4

from sqlalchemy import event


_owner: ContextVar[dict | None] = ContextVar("database_log_owner", default=None)


def _owner_fields() -> dict:
    context = _owner.get()
    if context is None:
        return {"owner_kind": "system", "thread": threading.current_thread().name}
    if context["owner_kind"] == "job":
        return dict(context, thread=threading.current_thread().name)
    scope = context["scope"]
    route = getattr(scope.get("route"), "path", None)
    fields = {"owner_kind": "request", "request_id": context["request_id"],
              "method": scope["method"], "route": route or "unmatched"}
    # 只记录匹配路由的整数身份，不记录原始URL、查询参数、头或请求正文。
    for key in ("project_id", "video_id", "batch_id", "clip_id"):
        value = scope.get("path_params", {}).get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            fields[key] = value
        elif isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
            fields[key] = int(value)
    return fields


def logged_db_job(kind):
    """复用现有worker入口，避免工作线程复用时串入前一个任务的身份。"""
    def decorate(function):
        @wraps(function)
        def wrapped(self, *args, **kwargs):
            job_id = kwargs.get("job_id", args[0] if args else None)
            if type(job_id) is not int:
                job_id = None
            token = _owner.set({"owner_kind": "job", "job_type": kind, "job_id": job_id})
            try:
                return function(self, *args, **kwargs)
            finally:
                _owner.reset(token)
        return wrapped
    return decorate


def set_db_job_id(job_id: int) -> None:
    """cleanup创建持久任务后补齐身份；只影响当前任务上下文。"""
    context = _owner.get()
    if context is not None and context.get("owner_kind") == "job":
        _owner.set(dict(context, job_id=job_id))


class ConnectionObserver:
    def __init__(self, engine):
        self.pool_id = uuid4().hex[:12]
        self._sequence = count(1)
        self._active: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._closed = False
        self.logger = logging.getLogger("app.db_connections." + self.pool_id)
        self.logger.propagate = False
        event.listen(engine, "checkout", self._checkout)
        event.listen(engine, "checkin", self._checkin)

    def configure(self, data_dir: Path) -> None:
        directory = data_dir / "logs"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        handler = RotatingFileHandler(directory / "db-connections.jsonl", encoding="utf-8",
                                      maxBytes=20 * 1024 * 1024, backupCount=4)
        handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger.disabled = False
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        self.logger.addHandler(handler)

    def emit(self, name: str, **fields) -> None:
        if self._closed:
            return
        try:
            payload = {"event": name, "at": datetime.now(timezone.utc).isoformat(),
                       "pid": os.getpid(), "pool_id": self.pool_id, **fields}
            self.logger.info(json.dumps(payload, ensure_ascii=True, separators=(",", ":")))
        except Exception:
            # 观测失败不改变连接池事件、请求或事务的既有结果。
            pass

    def _checkout(self, _connection, record, _proxy) -> None:
        try:
            owner = _owner_fields()
            frames = traceback.extract_stack(limit=32)
            caller = [f"{Path(frame.filename).name}:{frame.name}:{frame.lineno}"
                      for frame in frames if "/app/" in frame.filename.replace("\\", "/")
                      and Path(frame.filename).name != "database_observability.py"][-4:]
            with self._lock:
                connection_id = record.info.get("db_log_connection_id")
                if connection_id is None:
                    connection_id = f"{os.getpid()}:{self.pool_id}:{next(self._sequence)}"
                    record.info["db_log_connection_id"] = connection_id
                entry = {**owner, "connection_id": connection_id,
                         "lease_id": uuid4().hex, "borrowed_at": datetime.now(timezone.utc).isoformat(),
                         "started": time.monotonic(), "caller": caller}
                self._active[id(record)] = entry
                active_count = len(self._active)
            self.emit("db_checkout", **{k: v for k, v in entry.items() if k != "started"},
                      active_count=active_count)
        except Exception:
            pass

    def _checkin(self, _connection, record) -> None:
        try:
            with self._lock:
                entry = self._active.pop(id(record), None)
                active_count = len(self._active)
            if entry is not None:
                self.emit("db_checkin", **{k: v for k, v in entry.items() if k != "started"},
                          held_ms=round((time.monotonic() - entry["started"]) * 1000, 3),
                          active_count=active_count)
        except Exception:
            pass

    def snapshot(self) -> None:
        now = time.monotonic()
        with self._lock:
            rows = [{**{k: v for k, v in entry.items() if k != "started"},
                     "held_ms": round((now - entry["started"]) * 1000, 3)}
                    for entry in self._active.values()]
        self.emit("db_connections_snapshot", active_count=len(rows), connections=rows)

    def start(self) -> None:
        if self._thread is not None:
            return
        self.emit("db_observer_started", snapshot_interval_seconds=10)
        def run():
            while not self._stop.wait(10):
                self.snapshot()
        self._thread = threading.Thread(target=run, name="db-connection-observer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2)
        self.snapshot()
        self.emit("db_observer_stopped")
        self._closed = True
        for handler in self.logger.handlers[:]:
            self.logger.removeHandler(handler)
            handler.close()


class DatabaseRequestContext:
    """纯ASGI上下文覆盖请求及响应全程，不读取或消费请求正文。"""
    def __init__(self, app, observer: ConnectionObserver):
        self.app, self.observer = app, observer

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token = _owner.set({"owner_kind": "request", "request_id": uuid4().hex, "scope": scope})
        started = time.monotonic()
        status, error_type = 500, None
        self.observer.emit("request_start", **_owner_fields())
        async def observed_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
        try:
            await self.app(scope, receive, observed_send)
        except BaseException as error:
            error_type = type(error).__name__
            raise
        finally:
            self.observer.emit("request_end", **_owner_fields(), status=status,
                               elapsed_ms=round((time.monotonic() - started) * 1000, 3),
                               error_type=error_type)
            _owner.reset(token)
