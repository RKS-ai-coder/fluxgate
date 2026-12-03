from fastapi import Request, HTTPException


def get_client(request: Request) -> str:
    client_id = request.headers.get("X-Client-ID")

    if not client_id or not client_id.strip():
        raise HTTPException(
            status_code=401,
            detail="Client identity missing or invalid"
        )

    return client_id.strip()

