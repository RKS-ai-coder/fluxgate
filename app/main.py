from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.gateway import router as gateway_router

app = FastAPI(
    title="FluxGate",
    description="A distributed API gateway and rate limiter",
    version="0.1.0",
)

app.include_router(health_router)
app.include_router(gateway_router)
