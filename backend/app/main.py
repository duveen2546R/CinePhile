import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import auth, events, phone_alarm, premium, seats, sources, watches
from .config import ROOT_DIR, settings
from .db import init_db
from .scheduler import poller
from .sources import adapters, close_all

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    adapters()
    poller.start()
    yield
    poller.shutdown()
    await close_all()


app = FastAPI(title="Cinephile", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

for r in (auth.router, watches.router, events.router, sources.router, seats.router, premium.router,
          phone_alarm.router):
    app.include_router(r, prefix="/api")


@app.get("/api/health")
def health():
    """Also says when this server started: after a quiet spell, a fresh started_at means the
    host (e.g. a free Render instance) had gone to sleep and checks had stopped meanwhile."""
    from .timeutil import now_ist
    up = int((now_ist() - poller.started_at).total_seconds())
    return {"ok": True, "scheduler_running": poller.scheduler.running,
            "started_at": poller.started_at.isoformat(timespec="seconds"),
            "up_minutes": up // 60,
            "last_check_at": poller.last_check_at.isoformat(timespec="seconds") if poller.last_check_at else None,
            "keepalive_url": settings.keepalive_target or None,
            "last_keepalive": poller.last_keepalive}


# Serve the built React app (npm run build) from the same process, if present.
_dist = ROOT_DIR / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
