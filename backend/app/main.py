import asyncio
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.auth import router as auth_router
from app.config import settings
from app.db import init_db
from app.email_poller import poll_loop
from app.routers import (
    analytics,
    audit_log,
    batches,
    compliance,
    complaints,
    dashboard,
    dispatch,
    dispositions,
    email,
    memos,
    pos,
    reports,
    scans,
    worklist,
)

os.makedirs("uploads", exist_ok=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # Poller is OFF unless explicitly enabled - dev/tests must never hang or
    # attempt a real IMAP connection with no env vars set (Phase 11).
    poll_task = asyncio.create_task(poll_loop()) if settings.EMAIL_POLL_ENABLED else None
    yield
    if poll_task is not None:
        poll_task.cancel()
        with suppress(asyncio.CancelledError):
            await poll_task


app = FastAPI(title="SafeShelf AI", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_ORIGIN],
    # Also allow the Vite dev server when reached from another device on the
    # same LAN (e.g. a phone hitting http://192.168.x.x:5173) for on-device testing.
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+):5173",
    allow_methods=["*"],
    allow_headers=["*"],
)

# Phase 22: no blanket unauthenticated /uploads static mount. Evidence
# images, rejection memos, and everything else in uploads/ now serve only
# through authed endpoints (GET /api/scans/{id}/image, /rejection-memo.pdf).
app.include_router(auth_router)
app.include_router(scans.router)
app.include_router(pos.router)
app.include_router(worklist.router)
app.include_router(complaints.router)
app.include_router(email.router)
app.include_router(reports.router)
app.include_router(memos.router)
app.include_router(dashboard.router)
app.include_router(analytics.router)
app.include_router(dispositions.router)
app.include_router(dispatch.router)
app.include_router(batches.router)
app.include_router(compliance.router)
app.include_router(audit_log.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}
