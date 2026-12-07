import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import auth, events, premium, seats, sources, watches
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

for r in (auth.router, watches.router, events.router, sources.router, seats.router, premium.router):
    app.include_router(r, prefix="/api")


@app.get("/api/health")
def health():
    return {"ok": True, "scheduler_running": poller.scheduler.running}


# Serve the built React app (npm run build) from the same process, if present.
_dist = ROOT_DIR / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
