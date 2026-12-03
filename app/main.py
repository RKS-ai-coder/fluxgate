from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.gateway import router as gateway_router
from app.core.routing import load_route_registry


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.route_registry = load_route_registry()
    yield


app = FastAPI(
    title="FluxGate",
    description="A distributed API gateway and rate limiter",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(health_router)
app.include_router(gateway_router)
