from __future__ import annotations

import contextlib
import copy
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import httpx2
from flamoris_update_core.admission import guarded
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from .auth import ExternalIdentity
from .config import Catalog, CatalogAnnotations, UpstreamConfig
from .download_contract import tool_download_transport
from .file_params import tool_file_params
from .provenance import ProvenanceSigner
from .reverse import ReverseConnection

logger = logging.getLogger(__name__)


def _tool_annotations(tool: Any) -> dict[str, Any]:
    annotations = getattr(tool, "annotations", None)
    raw = annotations.model_dump(by_alias=True, exclude_none=True) if annotations else {}
    # Apply the same conservative omitted-hint defaults used by static catalogs.
    return CatalogAnnotations.model_validate(raw).model_dump(by_alias=True, exclude_none=True)


def _http_client(*, headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        headers=headers,
        timeout=httpx2.Timeout(30.0, read=300.0),
        trust_env=False,
    )


async def _close_stack(stack: contextlib.AsyncExitStack, owner_scope: anyio.CancelScope) -> None:
    # A broken transport may also fail during cleanup. Do not let its cleanup
    # exception terminate the task group and take the entire Hub down.
    # This scope was entered before the SDK's transport/session scopes. Entering
    # a new shield here would violate AnyIO's LIFO scope ordering during aclose.
    previous_shield = owner_scope.shield
    owner_scope.shield = True
    try:
        await stack.aclose()
    except Exception as exc:
        logger.warning("Upstream cleanup failed (%s)", type(exc).__name__)
    finally:
        owner_scope.shield = previous_shield


@dataclass
class _Request:
    name: str
    arguments: dict[str, Any]
    identity: ExternalIdentity | None = None
    reply: anyio.Event = field(default_factory=anyio.Event)
    result: CallToolResult | None = None
    error: Exception | None = None
    cancelled: bool = False


class LazyConnection:
    """One owner task enters and exits all long-lived upstream contexts."""

    def __init__(self, config: UpstreamConfig) -> None:
        self.config = config
        self.connected = False
        self.last_error: str | None = None
        self.catalog_mismatch: str | None = None
        self.processing = False
        self._send, self._receive = anyio.create_memory_object_stream[_Request](16)
        self._started = False
        self._closing = False
        self._start_lock = anyio.Lock()
        self._signer = (
            ProvenanceSigner(config.external_provenance_secret_env)
            if config.external_provenance_secret_env is not None
            else None
        )

    async def call_tool(
        self,
        task_group: anyio.abc.TaskGroup,
        name: str,
        arguments: dict[str, Any],
        identity: ExternalIdentity | None = None,
    ) -> CallToolResult:
        async with self._start_lock:
            if self._closing:
                raise RuntimeError("upstream connection is shutting down")
            if not self._started:
                task_group.start_soon(self._owner)
                self._started = True
        request = _Request(name, copy.deepcopy(arguments), identity)
        try:
            await self._send.send(request)
            await request.reply.wait()
        except anyio.get_cancelled_exc_class():
            # The owner checks this immediately before dispatch, without an await
            # between the check and sending the real tools/call request.
            request.cancelled = True
            raise
        except anyio.ClosedResourceError as exc:
            raise RuntimeError("upstream connection is shutting down") from exc
        if request.error is not None:
            raise request.error
        assert request.result is not None
        return request.result

    async def close(self) -> None:
        self._closing = True
        await self._send.aclose()

    def _check_catalog(self, listed: Any) -> None:
        try:
            if getattr(listed, "next_cursor", None) is not None:
                raise ValueError("partial catalog")
            upstream = {tool.name: tool for tool in listed.tools}
            if len(upstream) != len(listed.tools):
                raise ValueError("duplicate tool names")
        except (AttributeError, TypeError, ValueError) as exc:
            raise LookupError(
                f"catalog mismatch: {self.config.id} returned invalid tools/list"
            ) from exc
        for configured in self.config.tools:
            actual = upstream.get(configured.name)
            if actual is None:
                raise LookupError(
                    f"catalog mismatch: {self.config.id}.{configured.name} is missing"
                )
            if configured.input_schema != actual.input_schema:
                raise LookupError(
                    f"catalog mismatch: {self.config.id}.{configured.name} input schema changed"
                )
            try:
                annotations = _tool_annotations(actual)
            except (AttributeError, TypeError, ValueError) as exc:
                raise LookupError(
                    f"catalog mismatch: {self.config.id}.{configured.name} invalid annotations"
                ) from exc
            if configured.annotations.model_dump(by_alias=True, exclude_none=True) != annotations:
                raise LookupError(
                    f"catalog mismatch: {self.config.id}.{configured.name} annotations changed"
                )
            try:
                file_params = tool_file_params(actual)
            except (TypeError, ValueError):
                raise LookupError(
                    f"catalog mismatch: {self.config.id}.{configured.name} invalid file metadata"
                ) from None
            try:
                download_transport = tool_download_transport(actual)
            except ValueError:
                raise LookupError("invalid upstream download metadata") from None
            if configured.download_transport != download_transport:
                raise LookupError("upstream download metadata changed")
            if configured.file_params != file_params:
                raise LookupError(
                    f"catalog mismatch: {self.config.id}.{configured.name} file metadata changed"
                )
        self.catalog_mismatch = None

    async def _owner(self) -> None:
        from .catalog_check import _private_discovery_logs

        privacy = (
            _private_discovery_logs("File transfer diagnostic redacted")
            if any(
                tool.file_params is not None or tool.download_transport is not None
                for tool in self.config.tools
            )
            else contextlib.nullcontext()
        )
        with privacy, anyio.CancelScope() as owner_scope:
            await self._run_owner(owner_scope)

    async def _run_owner(self, owner_scope: anyio.CancelScope) -> None:
        # Every context in this stack is entered and closed in this one task.
        stack = contextlib.AsyncExitStack()
        session: ClientSession | None = None
        try:
            async with self._receive:
                async for request in self._receive:
                    self.processing = True
                    try:
                        if self._closing:
                            raise RuntimeError("upstream connection is shutting down")
                        if request.cancelled:
                            continue
                        if session is not None:
                            try:
                                listed = await session.list_tools()
                            except Exception:
                                self.connected = False
                                await _close_stack(stack, owner_scope)
                                stack = contextlib.AsyncExitStack()
                                session = None
                        if session is None:
                            try:
                                client = await stack.enter_async_context(
                                    _http_client(headers=self.config.headers())
                                )
                                streams = await stack.enter_async_context(
                                    streamable_http_client(str(self.config.url), http_client=client)
                                )
                                session = await stack.enter_async_context(ClientSession(*streams))
                                await session.initialize()
                                listed = await session.list_tools()
                                self.connected = True
                                logger.info("Connected upstream %s", self.config.id)
                            except Exception:
                                self.connected = False
                                await _close_stack(stack, owner_scope)
                                stack = contextlib.AsyncExitStack()
                                session = None
                                raise ConnectionError(
                                    f"upstream {self.config.id!r} is unavailable"
                                ) from None
                        try:
                            self._check_catalog(listed)
                        except LookupError as exc:
                            self.catalog_mismatch = str(exc)
                            raise
                        if self._closing:
                            raise RuntimeError("upstream connection is shutting down")
                        if request.cancelled:
                            continue
                        # Never replay a call whose outcome may be ambiguous.
                        try:
                            if self._signer is not None and request.identity is not None:
                                meta = self._signer.metadata(
                                    request.identity, request.name, request.arguments
                                )
                                request.result = await session.call_tool(
                                    request.name, request.arguments, meta=meta
                                )
                            else:
                                request.result = await session.call_tool(
                                    request.name, request.arguments
                                )
                            if not isinstance(request.result, CallToolResult):
                                raise TypeError(
                                    "upstream returned an unsupported tools/call result"
                                )
                        except Exception:
                            self.connected = False
                            await _close_stack(stack, owner_scope)
                            stack = contextlib.AsyncExitStack()
                            session = None
                            raise ConnectionError(
                                f"upstream {self.config.id!r} call failed; not retried"
                            ) from None
                        self.last_error = None
                    except (ConnectionError, LookupError, ValueError, RuntimeError) as exc:
                        self.last_error = str(exc)
                        request.error = exc
                    finally:
                        self.processing = False
                        request.reply.set()
        finally:
            self.connected = False
            await _close_stack(stack, owner_scope)


class UpstreamRegistry:
    def __init__(self, catalog: Catalog, *, catalog_state_dir: Path | None = None) -> None:
        from .catalog_update import CatalogManager

        self.catalog_manager = (
            CatalogManager(catalog, catalog_state_dir) if catalog_state_dir is not None else None
        )
        self.catalog = catalog
        self._active_calls = dict.fromkeys(catalog.configs, 0)
        self._refreshing: set[str] = set()
        self._connections = {
            c.id: (
                ReverseConnection(c, capture_catalog=self.catalog_manager is not None)
                if c.transport == "reverse-websocket"
                else LazyConnection(c)
            )
            for c in catalog.configs.values()
        }
        self._group: anyio.abc.TaskGroup | None = None

    @contextlib.asynccontextmanager
    async def run(self):
        try:
            async with anyio.create_task_group() as group:
                self._group = group
                try:
                    yield self
                finally:
                    for connection in self._connections.values():
                        await connection.close()
                    self._group = None
        finally:
            if self.catalog_manager is not None:
                self.catalog_manager.close()

    def status(self) -> list[dict[str, object]]:
        return [
            {
                "id": c.config.id,
                "namespace": c.config.namespace,
                "url": str(c.config.url) if c.config.url is not None else None,
                "transport": c.config.transport,
                "configured_tools": len(c.config.tools),
                "connected": c.connected,
                "last_error": c.last_error,
                "catalog_mismatch": c.catalog_mismatch,
                **(
                    {
                        "catalog_revision": self.catalog_manager.revision(c.config),
                        "catalog_rollback_available": c.config.id in self.catalog_manager.records,
                    }
                    if self.catalog_manager is not None
                    else {}
                ),
            }
            for c in self._connections.values()
        ]

    @guarded(ConnectionError)
    async def call_public_tool(
        self,
        public_name: str,
        arguments: dict[str, Any],
        *,
        identity: ExternalIdentity | None = None,
    ) -> CallToolResult:
        if self._group is None:
            raise RuntimeError("Hub registry is not running")
        config, tool = self.catalog.tools[public_name]
        connection = self._connections[config.id]
        if config.id in self._refreshing:
            raise ConnectionError("upstream catalog is being refreshed")
        self._active_calls[config.id] += 1
        try:
            if config.external_provenance_secret_env is not None:
                return await connection.call_tool(self._group, tool.name, arguments, identity)
            return await connection.call_tool(self._group, tool.name, arguments)
        finally:
            self._active_calls[config.id] -= 1
