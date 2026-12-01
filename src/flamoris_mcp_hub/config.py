from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from mcp.types import ToolAnnotations
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StrictBool,
    StrictStr,
    model_serializer,
    model_validator,
)

from .file_params import validate_file_params


class CatalogAnnotations(BaseModel):
    """Reviewed hints; omitted legacy metadata retains MCP's conservative defaults."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    read_only_hint: StrictBool = Field(default=False, alias="readOnlyHint")
    destructive_hint: StrictBool = Field(default=True, alias="destructiveHint")
    open_world_hint: StrictBool = Field(default=True, alias="openWorldHint")
    idempotent_hint: StrictBool | None = Field(default=None, alias="idempotentHint")
    title: str | None = None

    def to_mcp(self) -> ToolAnnotations:
        return ToolAnnotations.model_validate(self.model_dump(by_alias=True, exclude_none=True))


class ToolConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    description: str = ""
    annotations: CatalogAnnotations = Field(default_factory=CatalogAnnotations)
    file_params: list[StrictStr] | None = None
    download_transport: Literal["header-lease-v1"] | None = None
    input_schema: dict[str, Any] = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }
    )

    @model_validator(mode="after")
    def validate_schema(self) -> ToolConfig:
        try:
            Draft202012Validator.check_schema(self.input_schema)
        except SchemaError as exc:
            raise ValueError(f"invalid input_schema for {self.name}: {exc.message}") from exc
        if self.input_schema.get("type") != "object":
            raise ValueError(f"input_schema for {self.name} must describe an object")
        if self.file_params == []:
            self.file_params = None
        validate_file_params(self.file_params, self.input_schema)
        if self.download_transport is not None and (
            self.name != "files_download_prepare" or self.file_params is not None
        ):
            raise ValueError("invalid download tool contract")
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if self.file_params is None:
            value.pop("file_params", None)
        if self.download_transport is None:
            value.pop("download_transport", None)
        return value


class UpstreamConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    namespace: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    enabled: bool = True
    transport: Literal["streamable-http", "reverse-websocket"] = "streamable-http"
    url: HttpUrl | None = None
    product_id: str | None = None
    connector_token_env: str | None = None
    api_key_env: str | None = None
    api_key_header: str = "Authorization"
    api_key_prefix: str = "Bearer "
    external_provenance_secret_env: str | None = None
    tools: list[ToolConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_config(self) -> UpstreamConfig:
        if self.external_provenance_secret_env is not None:
            import re

            if (
                self.namespace != "generation"
                or self.transport != "streamable-http"
                or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", self.external_provenance_secret_env)
            ):
                raise ValueError("external provenance is restricted to the Generation HTTP route")
        if self.api_key_env is not None and not self.api_key_env.strip():
            raise ValueError("api_key_env must be a non-empty environment variable name")

        if self.transport == "streamable-http" and self.url is None:
            raise ValueError("streamable-http requires url")
        if self.transport == "reverse-websocket":
            if any(
                tool.file_params is not None or tool.download_transport is not None
                for tool in self.tools
            ):
                raise ValueError("file_params requires an HTTP producer with explicit metadata")
            if self.url is not None or not self.product_id or not self.connector_token_env:
                raise ValueError(
                    "reverse-websocket requires product_id and connector_token_env, no url"
                )
            if not self.connector_token_env.strip() or not any(
                t.name == "mcp.context" for t in self.tools
            ):
                raise ValueError(
                    "reverse-websocket requires credential reference and pinned mcp.context"
                )

        seen: set[str] = set()
        for tool in self.tools:
            if tool.name in seen:
                raise ValueError(f"duplicate tool name in {self.id}: {tool.name}")
            seen.add(tool.name)
        return self

    def headers(self) -> dict[str, str]:
        if self.api_key_env is None:
            return {}

        value = os.environ.get(self.api_key_env)
        if not value:
            raise ValueError(
                f"required environment variable {self.api_key_env!r} is not set "
                f"for upstream {self.id!r}"
            )
        return {self.api_key_header: f"{self.api_key_prefix}{value}"}


class Catalog:
    def __init__(self, configs: list[UpstreamConfig]) -> None:
        self.configs = {config.id: config for config in configs}
        self.tools: dict[str, tuple[UpstreamConfig, ToolConfig]] = {}

        for config in configs:
            for tool in config.tools:
                public_name = f"{config.namespace}.{tool.name}"
                if public_name in self.tools:
                    raise ValueError(f"duplicate public tool name: {public_name}")
                if public_name == "hub.upstreams.list" or public_name.startswith("hub.catalog."):
                    raise ValueError(f"reserved public tool name: {public_name}")
                self.tools[public_name] = (config, tool)


def load_upstreams(config_dir: Path) -> list[UpstreamConfig]:
    if not config_dir.exists():
        raise FileNotFoundError(f"config directory does not exist: {config_dir}")

    configs: list[UpstreamConfig] = []
    ids: set[str] = set()
    namespaces: set[str] = set()

    for path in sorted(config_dir.glob("*.yaml")):
        if path.name.startswith("_"):
            continue

        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if raw is None:
            continue

        config = UpstreamConfig.model_validate(raw)
        if not config.enabled:
            continue

        if config.id in ids:
            raise ValueError(f"duplicate upstream id: {config.id}")
        if config.namespace in namespaces:
            raise ValueError(f"duplicate upstream namespace: {config.namespace}")

        ids.add(config.id)
        namespaces.add(config.namespace)
        configs.append(config)

    return configs


def config_dir() -> Path:
    return Path(os.environ.get("FLAMORIS_MCP_HUB_CONFIG_DIR", "config/mcps"))


def env_file() -> Path:
    return Path(os.environ.get("FLAMORIS_MCP_HUB_ENV_FILE", ".env"))


def load_catalog() -> Catalog:
    # Read secrets at process startup so a normal container restart picks up
    # changes from the read-only mounted .env file.
    load_dotenv(env_file(), override=False)
    return Catalog(load_upstreams(config_dir()))
