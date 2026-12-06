import hashlib
import hmac
import secrets
from dataclasses import dataclass

import jwt
from fastapi import HTTPException, Request

from app.core.jwt import verify_access_token


@dataclass
class ApiKeyRecord:
    client_id: str
    active: bool = True


API_KEYS: dict[str, ApiKeyRecord] = {}


def _hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def create_api_key(client_id: str) -> str:
    if not client_id or not client_id.strip():
        raise ValueError("Client ID cannot be empty")

    api_key = secrets.token_urlsafe(32)

    API_KEYS[_hash_api_key(api_key)] = ApiKeyRecord(
        client_id=client_id.strip()
    )

    return api_key


def revoke_api_key(api_key: str) -> bool:
    key_hash = _hash_api_key(api_key)
    record = API_KEYS.get(key_hash)

    if record is None:
        return False

    record.active = False
    return True


def _authenticate_api_key(api_key: str) -> str:
    if not api_key or api_key != api_key.strip():
        raise HTTPException(
            status_code=401,
            detail="API key missing or invalid",
        )

    candidate_hash = _hash_api_key(api_key)

    for stored_hash, record in API_KEYS.items():
        if hmac.compare_digest(candidate_hash, stored_hash):
            if record.active:
                return record.client_id
            break

    raise HTTPException(
        status_code=401,
        detail="API key missing or invalid",
    )


def get_client(request: Request) -> str:
    api_key = request.headers.get("X-API-Key")
    authorization = request.headers.get("Authorization")

    # Never allow two authentication methods in one request.
    if api_key is not None and authorization is not None:
        raise HTTPException(
            status_code=401,
            detail="Provide only one authentication method",
        )

    if api_key is not None:
        request.state.auth_method = "api_key"
        return _authenticate_api_key(api_key)

    if authorization is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication credentials missing",
        )

    parts = authorization.split()

    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization header",
        )

    token = parts[1]
    config = request.app.state.jwt_config

    if config is None:
        raise HTTPException(
            status_code=401,
            detail="JWT authentication is not configured",
        )

    try:
        claims = verify_access_token(token, config)
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired access token",
        ) from None

    permissions = claims.get("permissions", [])

    if (
        not isinstance(permissions, list)
        or any(
            not isinstance(permission, str)
            or not permission
            or permission != permission.strip()
            for permission in permissions
        )
        or len(permissions) != len(set(permissions))
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid access token claims",
        )

    request.state.auth_method = "jwt"
    request.state.subject = claims["sub"]
    request.state.permissions = permissions

    return claims["client_id"]
