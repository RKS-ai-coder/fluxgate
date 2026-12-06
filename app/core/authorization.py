from fastapi import HTTPException, Request

# Trusted server-side permission assignments for API-key clients.
CLIENT_PERMISSIONS: dict[str, set[str]] = {
    "client_123": {
        "auth:read",
        "billing:read",
        "products:read",
    },
    "client_456": {
        "billing:read",
    },
}


def authorize_route(
    request: Request,
    client_id: str,
    required_permissions: list[str],
) -> None:
    if not required_permissions:
        return

    if request.state.auth_method == "jwt":
        granted_permissions = set(request.state.permissions)
    else:
        granted_permissions = CLIENT_PERMISSIONS.get(client_id, set())

    missing_permissions = (
        set(required_permissions) - granted_permissions
    )

    if missing_permissions:
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions to access this route",
        )
