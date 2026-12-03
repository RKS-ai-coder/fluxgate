from fastapi import APIRouter, Request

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

    return {
        "message": "Gateway received request",
        "client_id": client_id,
        "policy": {
            "requests_limit": policy.requests_limit,
            "window_seconds": policy.window_seconds,
        },
        "method": request.method,
        "path": path,
        "query_params": dict(request.query_params),
    }
