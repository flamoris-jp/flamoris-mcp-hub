"""Explicit operator-owned tool snapshots; deployment configuration stays read-only."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
from flamoris_update_core.admission import guarded

from .config import Catalog, ToolConfig, UpstreamConfig
from .download_contract import tool_download_transport
from .file_params import contract_fields, tool_file_params

if TYPE_CHECKING:
    from .upstream import UpstreamRegistry

MAX_BYTES = 1024 * 1024
MAX_TOOLS = 512
TTL_SECONDS = 300


class CatalogUpdateError(ValueError):
    """Only constant, payload-free messages cross the operator boundary."""


def encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value)).hexdigest()


def tool_data(tools: list[ToolConfig]) -> list[dict]:
    return [
        t.model_dump(by_alias=True, exclude_none=True) for t in sorted(tools, key=lambda t: t.name)
    ]


def validate_tools(raw: Any, *, allow_empty: bool = False) -> list[ToolConfig]:
    try:
        if not isinstance(raw, list) or not int(not allow_empty) <= len(raw) <= MAX_TOOLS:
            raise ValueError
        if len(encoded(raw)) > MAX_BYTES:
            raise ValueError
        tools = [ToolConfig.model_validate(t) for t in raw]
        names = [t.name for t in tools]
        if len(set(names)) != len(names) or any(
            len(t.name) > 128 or len(t.description) > 2048 for t in tools
        ):
            raise ValueError
        if len(encoded(tool_data(tools))) > MAX_BYTES:
            raise ValueError
        return sorted(tools, key=lambda t: t.name)
    except (ValueError, TypeError, RecursionError):
        raise CatalogUpdateError("invalid_or_oversized_catalog") from None


def difference(before: list[ToolConfig], after: list[ToolConfig]) -> dict:
    old = {t.name: t for t in before}
    new = {t.name: t for t in after}
    changed = {}
    for name in sorted(old.keys() & new.keys()):
        fields = [
            field
            for field in (
                "description",
                "input_schema",
                "annotations",
                "file_params",
                "download_transport",
            )
            if getattr(old[name], field) != getattr(new[name], field)
        ]
        if fields:
            changed[name] = fields
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": changed,
    }


@dataclass
class Candidate:
    identifier: str
    baseline: str
    expires: float
    tools: list[ToolConfig]
    source_revision: str | None


class CatalogManager:
    def __init__(self, catalog: Catalog, root: Path):
        self.root = root
        self.candidates: dict[str, Candidate] = {}
        self.records: dict[str, dict] = {}
        self._checking: set[str] = set()
        self.sources = {
            key: digest(c.model_dump(mode="json")) for key, c in catalog.configs.items()
        }
        self._lock_fd: int | None = None
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if root.is_symlink() or not root.is_dir():
                raise ValueError
            self._lock_fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            configs = []
            for key, config in catalog.configs.items():
                path = root / (key + ".json")
                if path.exists() or path.is_symlink():
                    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                        raw = stream.read(2 * MAX_BYTES + 4097)
                    if len(raw) > 2 * MAX_BYTES + 4096:
                        raise ValueError
                    record = json.loads(raw)
                    if (
                        set(record) != {"version", "source", "revision", "current", "previous"}
                        or record["version"] != 1
                        or record["source"] != self.sources[key]
                        or not isinstance(record["revision"], str)
                    ):
                        raise ValueError
                    tools = validate_tools(record["current"], allow_empty=True)
                    previous = validate_tools(record["previous"], allow_empty=True)
                    UpstreamConfig.model_validate({**config.model_dump(), "tools": previous})
                    self.records[key] = record
                    config = UpstreamConfig.model_validate({**config.model_dump(), "tools": tools})
                configs.append(config)
            validated = Catalog(configs)
            catalog.configs, catalog.tools = validated.configs, validated.tools
        except Exception:
            self.close()
            raise CatalogUpdateError("catalog_state_unavailable_or_incompatible") from None

    def close(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None

    def revision(self, config: UpstreamConfig) -> str:
        return digest(
            {
                "config": config.model_dump(mode="json"),
                "revision": self.records.get(config.id, {}).get("revision"),
            }
        )

    @guarded(CatalogUpdateError)
    async def check(self, registry: UpstreamRegistry, upstream_id: str) -> dict:
        if upstream_id in self._checking:
            raise CatalogUpdateError("catalog_check_busy")
        self._checking.add(upstream_id)
        try:
            return await self._check(registry, upstream_id)
        finally:
            self._checking.discard(upstream_id)

    async def _check(self, registry: UpstreamRegistry, upstream_id: str) -> dict:
        # One candidate per route bounds memory; a new check supersedes the old one.
        self.candidates.pop(upstream_id, None)
        config = registry.catalog.configs.get(upstream_id)
        if config is None:
            raise CatalogUpdateError("unknown_upstream")
        baseline = self.revision(config)
        source_revision = None
        try:
            if config.transport == "streamable-http":
                from .catalog_check import _contract, _list_tools
                from .upstream import _tool_annotations

                with anyio.fail_after(30):
                    listed = await _list_tools(str(config.url), config.headers())
                _contract(listed)  # rejects duplicates, pagination, oversized schemas/names
                raw = [
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "input_schema": t.input_schema,
                        "annotations": _tool_annotations(t),
                        **contract_fields(tool_file_params(t), tool_download_transport(t)),
                    }
                    for t in listed.tools
                ]
            else:
                connection = registry._connections[upstream_id]
                observation = connection.catalog_observation
                if observation is None or time.monotonic() - observation[0] > TTL_SECONDS:
                    raise CatalogUpdateError("full_edit_registration_required")
                _, source_revision, schemas = observation
                old = {t.name: t for t in config.tools}
                # Reverse v1 exports schemas only. Existing reviewed metadata is
                # retained; new tools get conservative MCP annotation defaults.
                raw = [
                    {
                        **(old[name].model_dump(by_alias=True) if name in old else {"name": name}),
                        "input_schema": schema,
                    }
                    for name, schema in schemas.items()
                ]
            tools = validate_tools(raw)
            replacement = UpstreamConfig.model_validate({**config.model_dump(), "tools": tools})
            Catalog(
                [
                    replacement if key == upstream_id else c
                    for key, c in registry.catalog.configs.items()
                ]
            )
        except CatalogUpdateError:
            raise
        except Exception:
            raise CatalogUpdateError("catalog_discovery_failed") from None
        if self.revision(registry.catalog.configs[upstream_id]) != baseline:
            raise CatalogUpdateError("catalog_changed_during_check")
        candidate = Candidate(
            uuid.uuid4().hex, baseline, time.monotonic() + TTL_SECONDS, tools, source_revision
        )
        self.candidates[upstream_id] = candidate
        diff = difference(config.tools, tools)
        return {
            "upstream_id": upstream_id,
            "status": "changes" if any(diff.values()) else "matched",
            "candidate_id": candidate.identifier,
            "catalog_digest": digest(tool_data(tools)),
            "expires_in_seconds": TTL_SECONDS,
            "tool_count": len(tools),
            "diff": diff,
            # Schemas/annotations are reviewable, including newly exposed mutations.
            "tools": tool_data(tools),
            "metadata_source": "upstream" if source_revision is None else "desktop_schemas_only",
            "revision": baseline,
        }

    def _write(self, upstream_id: str, record: dict) -> bool:
        path = self.root / (upstream_id + ".json")
        temporary = self.root / ("_" + uuid.uuid4().hex + ".tmp")
        try:
            with os.fdopen(
                os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as f:
                f.write(encoded(record))
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
            try:
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError:
                # Rename already committed. Memory must follow the visible file,
                # while the reply explicitly reports unconfirmed crash durability.
                return False
            return True
        finally:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)

    async def _commit(
        self,
        registry: UpstreamRegistry,
        config: UpstreamConfig,
        tools: list[ToolConfig],
        status: str,
    ) -> dict:
        key = config.id
        if tool_data(config.tools) == tool_data(tools):
            # Accepting an already-current candidate is a no-op, not a new
            # generation. Keep the useful previous snapshot and live connections.
            self.candidates.pop(key, None)
            return {
                "upstream_id": key,
                "status": "unchanged",
                "revision": self.revision(config),
                "tool_count": len(tools),
                "client_refresh_required": False,
                "desktop_reconnect_required": False,
            }
        if registry._active_calls[key] or key in registry._refreshing:
            raise CatalogUpdateError("upstream_busy")
        connection = registry._connections[key]
        if getattr(connection, "processing", False):
            # A cancelled HTTP caller may have detached while the owner still
            # awaits a sent upstream call. Its unknown outcome still fences updates.
            raise CatalogUpdateError("upstream_busy")
        if (
            config.transport == "reverse-websocket"
            and connection._socket is not None
            and not connection.connected
        ):
            raise CatalogUpdateError("upstream_busy")
        validate_tools(tool_data(config.tools), allow_empty=True)
        replacement = UpstreamConfig.model_validate({**config.model_dump(), "tools": tools})
        catalog = Catalog(
            [replacement if name == key else c for name, c in registry.catalog.configs.items()]
        )
        record = {
            "version": 1,
            "source": self.sources[key],
            "revision": uuid.uuid4().hex,
            "current": tool_data(tools),
            "previous": tool_data(config.tools),
        }
        registry._refreshing.add(key)
        try:
            # Disk publication and in-memory publication cannot be interrupted by
            # client cancellation; lost replies never cause replay of app calls.
            with anyio.CancelScope(shield=True):
                try:
                    durable = self._write(key, record)
                except OSError:
                    raise CatalogUpdateError("catalog_persistence_failed") from None
                self.records[key] = record
                self.candidates.pop(key, None)
                registry.catalog = catalog
                connection.config = replacement
                connection.catalog_mismatch = connection.last_error = None
                if replacement.transport == "reverse-websocket":
                    await connection._disconnect()
        finally:
            registry._refreshing.discard(key)
        return {
            "upstream_id": key,
            "status": status if durable else "durability_unconfirmed",
            "revision": self.revision(replacement),
            "durable": durable,
            "tool_count": len(tools),
            "client_refresh_required": True,
            "desktop_reconnect_required": replacement.transport == "reverse-websocket",
        }

    @guarded(CatalogUpdateError)
    async def apply(self, registry: UpstreamRegistry, upstream_id: str, candidate_id: str) -> dict:
        candidate = self.candidates.get(upstream_id)
        config = registry.catalog.configs.get(upstream_id)
        if candidate is None or config is None or candidate.identifier != candidate_id:
            raise CatalogUpdateError("unknown_or_superseded_candidate")
        if time.monotonic() >= candidate.expires or self.revision(config) != candidate.baseline:
            raise CatalogUpdateError("stale_candidate")
        if candidate.source_revision is not None:
            observed = registry._connections[upstream_id].catalog_observation
            if (
                observed is None
                or observed[1] != candidate.source_revision
                or time.monotonic() - observed[0] > TTL_SECONDS
            ):
                raise CatalogUpdateError("stale_desktop_registration")
        return await self._commit(registry, config, candidate.tools, "applied")

    @guarded(CatalogUpdateError)
    async def rollback(self, registry: UpstreamRegistry, upstream_id: str, revision: str) -> dict:
        config = registry.catalog.configs.get(upstream_id)
        if config is None or upstream_id not in self.records:
            raise CatalogUpdateError("no_previous_catalog")
        if self.revision(config) != revision:
            raise CatalogUpdateError("stale_revision")
        previous = self.records[upstream_id]["previous"]
        tools = validate_tools(previous) if previous else []
        return await self._commit(registry, config, tools, "rolled_back")
