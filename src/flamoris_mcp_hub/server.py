from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Any

import jsonschema
import uvicorn
from dotenv import load_dotenv
from jsonschema import ValidationError
from mcp.server import Server, ServerRequestContext
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)
from starlette.types import Receive, Scope, Send

from .auth import IDENTITY_SCOPE_KEY, BearerAuth, ExternalIdentity, client_token, configured_clients
from .catalog_update import CatalogUpdateError
from .client_transport import FILES, client_transport_status
from .config import env_file
from .download_contract import KEY as DOWNLOAD_KEY
from .download_policy import MARKER, MARKER_HEADER, download_policy
from .downloads import DownloadRelay, require_download
from .file_params import KEY
from .reverse import DesktopGateway
from .runtime import start_registry
from .upstream import UpstreamRegistry

logger = logging.getLogger(__name__)

# A 10 MiB binary block becomes approximately 13.34 MiB of base64, plus
# the JSON-RPC envelope. Desktop WebSocket limits are independent.
MCP_REQUEST_BYTES = 16 * 1024**2

HUB_STATUS_TOOL = Tool(
    name="hub.upstreams.list",
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, openWorldHint=False, idempotentHint=True
    ),
    description="List configured upstream MCPs and their current lazy connection state.",
    input_schema={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
)


def _catalog_tool(operation: str, description: str, extra: dict | None = None) -> Tool:
    fields = {
        "upstream_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$"},
        **(extra or {}),
    }
    return Tool(
        name="hub.catalog." + operation,
        description=description,
        annotations=ToolAnnotations(
            readOnlyHint=operation == "check",
            destructiveHint=operation != "check",
            openWorldHint=False,
            idempotentHint=False,
        ),
        input_schema={
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        },
    )


CATALOG_TOOLS = [
    _catalog_tool(
        "check",
        "Discover one configured MCP's catalog and preview a five-minute candidate. "
        "No upstream tool calls or automatic acceptance. Review schemas before applying.",
    ),
    _catalog_tool(
        "apply",
        "Explicitly approve a checked catalog, persist its backup and activate it. "
        "May add/remove public tools; external client discovery must be refreshed.",
        {"candidate_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"}},
    ),
    _catalog_tool(
        "rollback",
        "Restore the previous tool catalog at the expected revision. "
        "Desktop connectors must reconnect; upstream applications are unchanged.",
        {"revision": {"type": "string", "pattern": "^[a-f0-9]{64}$"}},
    ),
]
CATALOG_TOOL_MAP = {tool.name: tool for tool in CATALOG_TOOLS}


@asynccontextmanager
async def lifespan(_server):
    _catalog, registry = start_registry()
    async with registry.run():
        yield registry


async def on_list_tools(
    ctx: ServerRequestContext[UpstreamRegistry],
    _params: PaginatedRequestParams | None,
) -> ListToolsResult:
    registry = ctx.lifespan_context
    configured = [
        Tool(
            name=public_name,
            description=tool.description,
            input_schema=tool.input_schema,
            annotations=tool.annotations.to_mcp(),
            meta=(
                {
                    **({KEY: tool.file_params} if tool.file_params is not None else {}),
                    **(
                        {DOWNLOAD_KEY: tool.download_transport}
                        if tool.download_transport is not None
                        else {}
                    ),
                }
                or None
            ),
        )
        for public_name, (_config, tool) in sorted(registry.catalog.tools.items())
    ]
    management = CATALOG_TOOLS if registry.catalog_manager is not None else []
    return ListToolsResult(tools=[HUB_STATUS_TOOL, *management, *configured])


def error_result(message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        is_error=True,
    )


async def on_call_tool(
    ctx: ServerRequestContext[UpstreamRegistry],
    params: CallToolRequestParams,
) -> CallToolResult:
    registry = ctx.lifespan_context
    arguments: dict[str, Any] = params.arguments or {}

    if params.name in CATALOG_TOOL_MAP:
        manager = registry.catalog_manager
        if manager is None:
            return error_result("catalog_management_disabled")
        try:
            jsonschema.validate(arguments, CATALOG_TOOL_MAP[params.name].input_schema)
        except ValidationError:
            return error_result("invalid_catalog_arguments")
        try:
            operation = params.name.rsplit(".", 1)[1]
            result = await getattr(manager, operation)(registry, **arguments)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(result))],
                structured_content=result,
            )
        except CatalogUpdateError as exc:
            return error_result(str(exc))

    if params.name == HUB_STATUS_TOOL.name:
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=json.dumps(
                        {
                            "upstreams": registry.status(),
                            **(
                                {"downloads": registry.file_download_adapter.status(ctx)}
                                if getattr(registry, "file_download_adapter", None) is not None
                                else {}
                            ),
                            "client_transport": client_transport_status(
                                ctx,
                                adapter_available=bool(
                                    getattr(registry, "file_download_adapter", None)
                                    and registry.file_download_adapter.enabled
                                ),
                                adapter_implemented=True,
                            ),
                        },
                        ensure_ascii=False,
                    ),
                )
            ]
        )

    entry = registry.catalog.tools.get(params.name)
    if entry is None:
        return error_result(f"Unknown tool: {params.name}")

    _config, tool = entry
    if tool.download_transport is not None:
        relay = getattr(registry, "file_download_adapter", None)
        if relay is None or not relay.enabled:
            return error_result("native_downloads_disabled")
        require_download(ctx)
    try:
        jsonschema.validate(instance=arguments, schema=tool.input_schema)
    except ValidationError as exc:
        if tool.file_params is not None:
            # Validator messages can echo a signed attachment URL.
            return error_result(f"Invalid arguments for {params.name}")
        return error_result(f"Invalid arguments for {params.name}: {exc.message}")

    try:
        request = getattr(ctx, "request", None)
        identity = request.scope.get(IDENTITY_SCOPE_KEY) if request is not None else None
        if not isinstance(identity, ExternalIdentity):
            identity = None
        # Public arguments, headers and caller-supplied _meta are never identity sources.
        if tool.download_transport is not None:
            relay = getattr(registry, "file_download_adapter", None)
            if relay is None:
                return error_result("download_adapter_unavailable")
            started, wall_started = time.monotonic(), time.time()
            result = await registry.call_public_tool(params.name, arguments, identity=identity)
            if result.is_error:
                return result.model_copy(update={"meta": None})
            try:
                return relay.issue(ctx, _config, result, started, wall_started)
            except (ValueError, TypeError, KeyError):
                return error_result("producer_download_unavailable")
        result = await registry.call_public_tool(params.name, arguments, identity=identity)
        if isinstance(result.meta, dict) and any(
            key in result.meta for key in (FILES, DOWNLOAD_KEY)
        ):
            # An upstream action may have completed: retain its public receipt,
            # but never forward unreviewed targets or encourage mutation replay.
            return result.model_copy(
                update={
                    "meta": None,
                    "is_error": True,
                    "content": [
                        *result.content,
                        TextContent(
                            type="text",
                            text=(
                                "Unconfigured file download metadata rejected; "
                                "inspect the upstream receipt before retry"
                            ),
                        ),
                    ],
                }
            )
        return result
    except (ConnectionError, LookupError) as exc:
        logger.info("Tool %s unavailable: %s", params.name, exc)
        return error_result(str(exc))


server = Server(
    "FLAMORIS MCP Hub",
    version="1.0.8",
    lifespan=lifespan,
    on_list_tools=on_list_tools,
    on_call_tool=on_call_tool,
)


def transport_security() -> TransportSecuritySettings:
    # An external reverse proxy Host must be listed explicitly; never allow '*'.
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    hosts.extend(
        x.strip() for x in os.getenv("FLAMORIS_MCP_HUB_ALLOWED_HOSTS", "").split(",") if x.strip()
    )
    origins.extend(
        x.strip() for x in os.getenv("FLAMORIS_MCP_HUB_ALLOWED_ORIGINS", "").split(",") if x.strip()
    )
    if "*" in hosts or "*" in origins:
        raise ValueError("wildcard Host/Origin is not allowed")
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)


def create_app(*, host: str = "127.0.0.1", mcp_path: str = "/mcp") -> DesktopGateway:
    # Read mounted configuration before constructing either security boundary.
    load_dotenv(env_file(), override=False)
    token = client_token()  # Fail closed before starting a registry or listener.
    clients = configured_clients()
    holder = {}
    downloads = DownloadRelay(mcp_path, transport_security(), policy=download_policy)

    @asynccontextmanager
    async def runtime_lifespan(_server):
        _catalog, registry = start_registry()
        ingress_credentials = [token, *(credential for credential, _ in clients)]
        for config in _catalog.configs.values():
            if config.external_provenance_secret_env is not None:
                signing_secret = os.environ.get(config.external_provenance_secret_env, "")
                if any(
                    hmac.compare_digest(signing_secret, credential)
                    for credential in ingress_credentials
                ):
                    raise ValueError(
                        "provenance signing secret must be independent of client tokens"
                    )
        holder["registry"] = registry
        registry.file_download_adapter = downloads
        try:
            async with registry.run():
                yield registry
        finally:
            downloads.clear()
            holder.pop("registry", None)

    runtime_server = Server(
        "FLAMORIS MCP Hub",
        version="1.0.8",
        lifespan=runtime_lifespan,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )
    security = transport_security()

    class PrivateBearerAuth(BearerAuth):
        async def __call__(self, scope, receive, send):
            from .catalog_check import _private_discovery_logs

            downloads.refresh()
            if downloads.enabled:
                runtime_server.extensions[FILES] = {"maxInlineBytes": 0}
            else:
                runtime_server.extensions.pop(FILES, None)
            if scope.get("path") == downloads.path and scope["type"] == "http":
                from mcp.server.transport_security import TransportSecurityMiddleware
                from starlette.requests import Request

                rejected = await TransportSecurityMiddleware(security).validate_request(
                    Request(scope), is_post=False
                )
                if rejected is not None:
                    return await rejected(scope, receive, send)
                original_send = send

                async def marked_send(message):
                    if message["type"] == "http.response.start":
                        message = dict(message)
                        message["headers"] = [
                            *message.get("headers", []),
                            (MARKER_HEADER.lower().encode(), MARKER.encode()),
                            (
                                b"x-flamoris-file-downloads-enabled",
                                b"true" if downloads.enabled else b"false",
                            ),
                        ]
                    await original_send(message)

                send = marked_send
            registry = holder.get("registry")
            if scope.get("path") == downloads.path or (
                registry is not None
                and any(
                    tool.file_params is not None or tool.download_transport is not None
                    for _config, tool in registry.catalog.tools.values()
                )
            ):
                with _private_discovery_logs("File transport diagnostic redacted"):
                    await super().__call__(scope, receive, send)
            else:
                await super().__call__(scope, receive, send)

    http = PrivateBearerAuth(
        downloads.wrap(
            runtime_server.streamable_http_app(
                streamable_http_path=mcp_path,
                host=host,
                transport_security=security,
                max_request_body_size=MCP_REQUEST_BYTES,
                # Large read results should not depend on a client's SSE event-size
                # default. JSON responses are part of the standard MCP transport;
                # GET/SSE notifications remain available.
                json_response=True,
            )
        ),
        token,
        clients,
    )

    return DesktopGateway(http, holder, security.allowed_hosts)


@lru_cache(maxsize=1)
def _default_app() -> DesktopGateway:
    return create_app()


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    """ASGI entrypoint uses the same mandatory authentication as the CLI."""
    await _default_app()(scope, receive, send)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FLAMORIS MCP Hub")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mcp-path", default="/mcp")
    return parser.parse_args()


def main() -> None:
    from flamoris_update_core.admission import wait_for_admission

    args = parse_args()
    wait_for_admission("flamoris-mcp-hub")
    logging.basicConfig(level=logging.INFO)
    runtime_app = create_app(host=args.host, mcp_path=args.mcp_path)
    uvicorn.run(
        runtime_app,
        host=args.host,
        port=args.port,
        access_log=False,
        ws_max_size=4 * 1024 * 1024,
        ws_max_queue=4,
        ws_ping_interval=15,
        ws_ping_timeout=15,
    )


if __name__ == "__main__":
    main()
