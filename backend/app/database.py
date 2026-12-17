"""SQLAlchemy 引擎与会话管理（SQLite / 可切换其它方言）。"""
from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from anyio import CapacityLimiter, fail_after
from fastapi import HTTPException, Request

from .database_observability import ConnectionObserver
from .database_requests import DatabaseLease, DATABASE_REQUEST_LIMIT, DATABASE_QUEUE_TIMEOUT


class Base(DeclarativeBase):
    pass


engine: Engine | None = None
SessionLocal: sessionmaker | None = None
connection_observer: ConnectionObserver | None = None


def configure_engine(database_url: str) -> Engine:
    """配置全局引擎与 Session 工厂，必须在首次请求前调用。"""
    global engine, SessionLocal, connection_observer

    kwargs: dict = {}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if database_url == "sqlite:///:memory:":
            from sqlalchemy.pool import StaticPool

            kwargs["poolclass"] = StaticPool

    engine = create_engine(database_url, **kwargs)
    connection_observer = ConnectionObserver(engine)

    if database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _enable_sqlite_fk(dbapi_conn, _record):  # noqa: ANN001
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            # WAL removes reader/writer contention; busy_timeout turns "database is
            # locked" into a bounded retry instead of an immediate OperationalError.
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.close()

    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    return engine


def ensure_schema(database_url: str) -> None:
    """配置引擎后执行幂等 schema 迁移（供 create_app / seed_demo 启动共用）。

    - 文件/网络库：走 Alembic——全新空库建立完整 schema；未版本化 P1 旧库先标记
      baseline 再升级；已版本化直接升级到 head。不删除已有数据，重复执行无副作用。
    - `sqlite:///:memory:`：内存库每次全新，直接 create_all（无迁移版本可循）。
    """
    if database_url == "sqlite:///:memory:":
        Base.metadata.create_all(bind=engine)
        from .assignee_triggers import install_sqlite_assignee_triggers
        from .authority_triggers import install_sqlite_authority_triggers
        with engine.begin() as connection:
            install_sqlite_authority_triggers(connection)
            install_sqlite_assignee_triggers(connection)
        return
    from .migration import run_migrations

    run_migrations(database_url)


async def get_db(request: Request):
    """HTTP会话：异步准入，响应构造完成或异常/取消时统一归还。"""
    if SessionLocal is None:
        raise RuntimeError("Database not configured; call configure_engine first")
    if not hasattr(request.app.state, "database_request_limiter"):
        request.app.state.database_request_limiter = CapacityLimiter(DATABASE_REQUEST_LIMIT)
    limiter = request.app.state.database_request_limiter
    borrower = object()
    acquired = False
    try:
        with fail_after(DATABASE_QUEUE_TIMEOUT):
            await limiter.acquire_on_behalf_of(borrower)
            acquired = True
    except TimeoutError:
        if acquired:
            limiter.release_on_behalf_of(borrower)
        raise HTTPException(503, detail={"code": "database_busy", "message": "服务器繁忙，请稍后重试"}) from None
    try:
        db = SessionLocal()
    except BaseException:
        limiter.release_on_behalf_of(borrower)
        raise
    lease = DatabaseLease(db, limiter, borrower)
    request.state.database_lease = lease
    try:
        yield db
    except BaseException:
        await lease.release(rollback=True)
        raise
    finally:
        await lease.release()
