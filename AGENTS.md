# FluxGate Agent Guidelines

## Engineering Standards

- Inspect existing code before making changes.
- Follow existing naming, typing, formatting, and architectural conventions (Python 3.12, FastAPI, HTTPX, async Redis + Lua scripts, Pydantic v2, Ruff).
- Prefer straightforward Python over unnecessary abstractions.
- Avoid redundant comments and generic boilerplate.
- Do not introduce dependencies without a clear reason.
- Preserve backwards compatibility unless a change is explicitly required.
- Keep the existing authentication, routing, authorization, Redis rate limiting, circuit breaker, and observability architecture intact.

## Security Rules

- Never silently weaken security controls (auth, authorization, rate limiting, circuit breakers, header filtering).
- Never trust client-supplied identity or permission headers.
- Strip incoming `Authorization` headers before forwarding requests to upstreams by default.
- Never hardcode secrets, API keys, or private keys; store only hashed API keys and never log or expose secrets.

## Verification and Git

- Add tests for new behavior and regression tests for fixes.
- Run `.venv/bin/ruff check .` and relevant `.venv/bin/pytest` suites before finishing changes.
- Report actual verification results honestly (including skipped checks or environment limits).
- Do not commit or push without explicit approval.
