import hashlib
import hmac
import secrets
from dataclasses import dataclass

from fastapi import HTTPException, Request


@dataclass
class ApiKeyRecord:
    client_id: str
    active: bool = True


# Maps API-key hashes to their associated client records.
API_KEYS: dict[str, ApiKeyRecord] = {}


def _hash_api_key(api_key: str) -> str:
    return hashlib.sha256(
        api_key.encode("utf-8")
    ).hexdigest()


def create_api_key(client_id: str) -> str:
    if not client_id or not client_id.strip():
        raise ValueError("Client ID cannot be empty")

    # Generate a cryptographically secure random API key.
    api_key = secrets.token_urlsafe(32)

    # Store only its hash, never the plaintext key.
    API_KEYS[_hash_api_key(api_key)] = ApiKeyRecord(
        client_id=client_id.strip()
    )

    # Return the raw key once to the caller.
    return api_key


def revoke_api_key(api_key: str) -> bool:
    key_hash = _hash_api_key(api_key)
    record = API_KEYS.get(key_hash)

    if record is None:
        return False

    record.active = False
    return True


def get_client(request: Request) -> str:
    api_key = request.headers.get("X-API-Key")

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


