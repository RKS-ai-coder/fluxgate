import os
from dataclasses import dataclass
from pathlib import Path

import jwt


@dataclass(frozen=True)
class JWTConfig:
    public_key: str
    issuer: str
    audience: str


def load_jwt_config() -> JWTConfig | None:
    key_path = os.getenv("FLUXGATE_JWT_PUBLIC_KEY_PATH")

    # JWT authentication remains disabled if no public key is configured.
    if not key_path:
        return None

    try:
        public_key = Path(key_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            "Unable to load FluxGate JWT public key"
        ) from exc

    return JWTConfig(
        public_key=public_key,
        issuer=os.getenv("FLUXGATE_JWT_ISSUER", "authcore"),
        audience=os.getenv("FLUXGATE_JWT_AUDIENCE", "fluxgate"),
    )


def verify_access_token(token: str, config: JWTConfig) -> dict:
    claims = jwt.decode(
        token,
        config.public_key,
        algorithms=["RS256"],
        issuer=config.issuer,
        audience=config.audience,
        options={
            "require": [
                "exp",
                "iat",
                "iss",
                "aud",
                "sub",
                "client_id",
            ],
        },
    )

    subject = claims.get("sub")
    client_id = claims.get("client_id")

    if (
        not isinstance(subject, str)
        or not subject.strip()
        or not isinstance(client_id, str)
        or not client_id.strip()
    ):
        raise jwt.InvalidTokenError("Invalid identity claims")

    return claims
    