import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from dataclasses import dataclass

import jwt
from fastapi import HTTPException, Request

from app.core.jwt import verify_access_token


@dataclass
class ApiKeyRecord:
    client_id: str
    active: bool = True


API_KEYS: dict[str, ApiKeyRecord] = {}
_API_KEYS_LOCK = threading.Lock()

_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


def _parse_json_object_no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}

    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate API key hash in FLUXGATE_API_KEYS")
        result[key] = value

    return result


def load_api_keys_from_env() -> int:
    raw_config = os.getenv("FLUXGATE_API_KEYS")

    if not raw_config:
        return 0

    try:
        data = json.loads(
            raw_config,
            object_pairs_hook=_parse_json_object_no_duplicates,
        )
    except json.JSONDecodeError:
        raise RuntimeError(
            "Invalid FLUXGATE_API_KEYS configuration"
        ) from None
    except ValueError:
        raise RuntimeError(
            "Duplicate API key hash in FLUXGATE_API_KEYS"
        ) from None

    if not isinstance(data, dict):
        raise TypeError(
            "Invalid FLUXGATE_API_KEYS configuration: expected a JSON object"
        )

    loaded: dict[str, ApiKeyRecord] = {}

    for key_hash, client_id in data.items():
        if not isinstance(key_hash, str) or not _SHA256_HEX_PATTERN.fullmatch(key_hash):
            raise RuntimeError(
                "Invalid FLUXGATE_API_KEYS configuration: keys must be SHA-256 hex digests"
            )

        normalized_hash = key_hash.lower()

        if normalized_hash in loaded:
            raise RuntimeError(
                "Duplicate API key hash in FLUXGATE_API_KEYS"
            )

        if (
            not isinstance(client_id, str)
            or not client_id
            or client_id != client_id.strip()
        ):
            raise RuntimeError(
                "Invalid FLUXGATE_API_KEYS configuration: client IDs must be non-empty strings"
            )

        loaded[normalized_hash] = ApiKeyRecord(client_id=client_id)

    with _API_KEYS_LOCK:
        API_KEYS.clear()
        API_KEYS.update(loaded)

    return len(loaded)


def _hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def create_api_key(client_id: str) -> str:
    if not client_id or not client_id.strip():
        raise ValueError("Client ID cannot be empty")

    api_key = secrets.token_urlsafe(32)

    key_hash = _hash_api_key(api_key)

    with _API_KEYS_LOCK:
        API_KEYS[key_hash] = ApiKeyRecord(
            client_id=client_id.strip()
        )

    return api_key


def revoke_api_key(api_key: str) -> bool:
    key_hash = _hash_api_key(api_key)

    with _API_KEYS_LOCK:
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

    with _API_KEYS_LOCK:
        snapshot = [
            (stored_hash, record.client_id, record.active)
            for stored_hash, record in API_KEYS.items()
        ]

    for stored_hash, client_id, active in snapshot:
        if hmac.compare_digest(candidate_hash, stored_hash):
            if active:
                return client_id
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
