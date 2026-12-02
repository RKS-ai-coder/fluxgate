# FluxGate

**A Distributed API Gateway and Rate Limiter**

FluxGate is a distributed API gateway designed to enforce rate limits across multiple gateway instances while forwarding permitted HTTP requests to upstream services.

The project focuses on backend engineering, distributed systems, concurrency, and infrastructure.

## Tech Stack

- **Language:** Python
- **Framework:** FastAPI
- **HTTP Client:** HTTPX
- **Shared State:** Redis
- **Rate Limiting:** Sliding Window Log
- **Atomic Operations:** Redis Lua Scripts
- **Server:** Uvicorn
- **Testing:** Pytest
- **Deployment:** Docker & Docker Compose
- **Monitoring:** Prometheus

## Planned Features

- Client identification and policy resolution
- Distributed rate limiting
- Atomic rate-limit enforcement using Redis
- HTTP request proxying to upstream services
- HTTP 429 responses and rate-limit headers
- Health and readiness endpoints
- Metrics and observability
- Docker-based deployment
- Automated testing and CI/CD

## Project Status

<text>🚧 Under active development</text>

Currently implemented:
- Initial FastAPI application skeleton
- Health and readiness endpoints
- Basic automated endpoint tests

## Running Locally

```bash
# Clone the repository
git clone <repository-url>
cd fluxgate

# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -e ".[dev]"

# Start the development server
uvicorn app.main:app --reload
```

API documentation: `http://127.0.0.1:8000/docs`

## Running Tests

```bash
pytest -v
```

## License

To be decided.