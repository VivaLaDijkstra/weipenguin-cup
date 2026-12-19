"""FastAPI entrypoint for the tournament API."""

import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Response
from sqlalchemy import text

from app import config, db
from app.routers import fish, pages


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not os.getenv("DATABASE_URL") and not os.getenv("VERCEL"):
        db.init_db()
    yield


app = FastAPI(
    title=config.cfg("tournament", "name", default="微企鹅杯"),
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


api_dependencies = [Depends(private_response)]
app.include_router(pages.router, dependencies=api_dependencies)
app.include_router(fish.router, dependencies=api_dependencies)


@app.get("/health", dependencies=api_dependencies)
@app.get("/api/health", dependencies=api_dependencies)
def health():
    with db.engine().connect() as conn:
        conn.execute(text("SELECT 1 FROM player_sessions LIMIT 1"))
    return {"ok": True}


# The Vite dev server runs separately; Vercel builds this directory before serving requests.
app.frontend("/", directory="frontend/dist", fallback="index.html", check_dir=False)
