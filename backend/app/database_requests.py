"""HTTP数据库准入与响应边界：排队不占工作线程，传输不持有会话。"""
from anyio import CancelScope, to_thread


# 现有池最多15个连接，HTTP最多10个会话，为既有后台worker保留余量。
DATABASE_REQUEST_LIMIT = 10
DATABASE_QUEUE_TIMEOUT = 10


class DatabaseLease:
    def __init__(self, session, limiter, borrower):
        self.session, self.limiter, self.borrower = session, limiter, borrower
        self.released = False

    async def release(self, *, rollback=False):
        if self.released:
            return
        self.released = True
        def close():
            try:
                if rollback:
                    self.session.rollback()
            finally:
                self.session.close()
        with CancelScope(shield=True):
            try:
                await to_thread.run_sync(close)
            finally:
                self.limiter.release_on_behalf_of(self.borrower)


class DatabaseResponseBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        async def released_send(message):
            if message["type"] == "http.response.start":
                lease = scope.get("state", {}).get("database_lease")
                if lease is not None:
                    await lease.release()
            await send(message)
        try:
            await self.app(scope, receive, released_send)
        finally:
            lease = scope.get("state", {}).get("database_lease")
            if lease is not None:
                await lease.release()
