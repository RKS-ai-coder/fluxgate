from fastapi import APIRouter, HTTPException, Request
from redis.exceptions import RedisError

router = APIRouter(tags=["Health"])


@router.get("/health")
async def health_check():
    return {"status": "healthy"}


@router.get("/ready")
async def readiness_check(request: Request):
    redis = getattr(request.app.state, "redis", None)

    if redis is None:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "dependencies": {"redis": "unavailable"},
            },
        )

    try:
        await redis.ping()
    except (RedisError, TimeoutError, OSError) as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "dependencies": {"redis": "unavailable"},
            },
        ) from exc

    return {
        "status": "ready",
        "dependencies": {"redis": "healthy"},
    }
