from fastapi import APIRouter, Request, HTTPException

from app.core.identity import get_client
from app.core.policy import get_policy

router = APIRouter(tags=["Gateway"])


@router.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
)
async def gateway(request: Request, path: str):
    client_id = get_client(request)
    policy = get_policy(client_id)

    registry = request.app.state.route_registry

    upstream_url = registry.resolve(
        path=request.url.path,
        query=request.url.query,
    )

    if upstream_url is None:
        raise HTTPException(
            status_code=404,
            detail="No upstream route configured",
        )

    return {
        "message": "Route resolved successfully",
        "client_id": client_id,
        "policy": {
            "requests_limit": policy.requests_limit,
            "window_seconds": policy.window_seconds,
        },
        "method": request.method,
        "public_path": request.url.path,
        "upstream_url": upstream_url,
    }
