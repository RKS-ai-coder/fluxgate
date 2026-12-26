import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class RouteConfig(BaseModel):
    prefix: str = Field(min_length=1)
    upstream: str = Field(min_length=1)
    required_permissions: list[str] = Field(default_factory=list)

    @field_validator("prefix")
    @classmethod
    def validate_prefix(cls, value: str) -> str:
        if (
            not value.startswith("/")
            or value == "/"
            or value.endswith("/")
            or "//" in value
            or "\\" in value
            or "?" in value
            or "#" in value
            or any(part in {".", ".."} for part in value.split("/"))
        ):
            raise ValueError("Invalid route prefix")

        return value

    @field_validator("upstream")
    @classmethod
    def validate_upstream(cls, value: str) -> str:
        parsed = urlsplit(value)

        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("Invalid upstream URL")

        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Invalid upstream port") from exc

        if port == 0:
            raise ValueError("Invalid upstream port")

        return value.rstrip("/")

    @field_validator("required_permissions")
    @classmethod
    def validate_required_permissions(cls, value: list[str]) -> list[str]:
        if any(not permission or permission != permission.strip() for permission in value):
            raise ValueError("Invalid required permission")

        if len(value) != len(set(value)):
            raise ValueError("Duplicate required permissions")

        return value

    @model_validator(mode="after")
    def validate_route(self):
        return self


class RoutingConfig(BaseModel):
    routes: list[RouteConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_prefixes(self):
        prefixes = [route.prefix for route in self.routes]

        if len(prefixes) != len(set(prefixes)):
            raise ValueError("Duplicate route prefixes are not allowed")

        return self


class RouteRegistry:
    def __init__(self, routes: list[RouteConfig]):
        self.routes = sorted(
            routes,
            key=lambda route: len(route.prefix),
            reverse=True,
        )

    @classmethod
    def from_yaml(cls, config_path: Path) -> "RouteRegistry":
        with config_path.open("r", encoding="utf-8") as file:
            data = yaml.safe_load(file)

        if not isinstance(data, dict):
            raise TypeError("Routing configuration must be a YAML mapping")

        config = RoutingConfig.model_validate(data)
        return cls(config.routes)

    def match(self, path: str) -> RouteConfig | None:
        for route in self.routes:
            if path == route.prefix or path.startswith(route.prefix + "/"):
                return route

        return None

    def resolve(self, path: str, query: str = "") -> str | None:
        route = self.match(path)

        if route is None:
            return None

        suffix = path[len(route.prefix):]
        target_path = suffix or "/"
        target = route.upstream + target_path

        if query:
            target += "?" + query

        return target


def load_route_registry() -> RouteRegistry:
    config_env = os.getenv("ROUTES_CONFIG_PATH")

    if config_env:
        config_path = Path(config_env)
    else:
        project_root = Path(__file__).resolve().parents[2]
        config_path = project_root / "config" / "routes.yaml"

    return RouteRegistry.from_yaml(config_path)
