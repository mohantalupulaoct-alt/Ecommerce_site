from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import models  # noqa: F401  (registers all tables on Base.metadata)
from app.database import Base, engine
from app.routers import auth, cart, checkout, products, support, webhooks

# Register new routers here as steps are added
ROUTERS = [
    auth.router,
    products.router,
    cart.router,
    checkout.router,
    webhooks.router,
    support.router,
]


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)  # replace with Alembic migrations later
    yield


app = FastAPI(title="Idempotent E-Commerce Backend", lifespan=lifespan)

for router in ROUTERS:
    app.include_router(router)


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


# Frontend (plain HTML/JS in ./frontend), served from the same address so no CORS setup is needed.
@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/ui/")


app.mount("/ui", StaticFiles(directory=Path(__file__).resolve().parent.parent / "frontend", html=True), name="ui")
