"""Operator catalog updates never invoke upstream application operations."""

import asyncio
import copy
import json
import os
from types import SimpleNamespace

import anyio
import pytest
from mcp.types import CallToolRequestParams, CallToolResult, ListToolsResult, Tool
from test_reverse import Socket, attach, registration
from test_reverse import config as desktop_config
from test_upstream import fake_transport as fake_transport

from flamoris_mcp_hub import catalog_check, catalog_update
from flamoris_mcp_hub.catalog_update import CatalogUpdateError, validate_tools
from flamoris_mcp_hub.config import Catalog, ToolConfig, UpstreamConfig
from flamoris_mcp_hub.server import on_call_tool, on_list_tools
from flamoris_mcp_hub.upstream import UpstreamRegistry


def http_config():
    return UpstreamConfig(
        id="generation",
        namespace="generation",
        url="https://private.invalid/mcp",
        api_key_env="PRIVATE_UPSTREAM_TOKEN",
        tools=[ToolConfig(name="old")],
    )


def discovered():
    return ListToolsResult(
        tools=[
            Tool(name="new", description="New operation", input_schema={"type": "object"}),
        ]
    )


@pytest.fixture
def discover(monkeypatch):
    calls = []
    result = discovered()
    monkeypatch.setenv("PRIVATE_UPSTREAM_TOKEN", "secret-not-for-results")

    async def listing(url, headers):
        calls.append((url, headers))
        return copy.deepcopy(result)

    monkeypatch.setattr(catalog_check, "_list_tools", listing)
    return result, calls


async def invoke(registry, operation, **arguments):
    return await on_call_tool(
        SimpleNamespace(lifespan_context=registry),
        CallToolRequestParams(name="hub.catalog." + operation, arguments=arguments),
    )


async def test_opt_in_discovery_apply_rollback_and_restart(tmp_path, discover):
    source = http_config()
    other = UpstreamConfig(id="other", namespace="other", url="https://other.invalid/mcp")
    registry = UpstreamRegistry(Catalog([source, other]), catalog_state_dir=tmp_path)
    async with registry.run():
        assert not discover[1]  # startup stays offline
        other_connection = registry._connections["other"]
        check = await invoke(registry, "check", upstream_id="generation")
        assert not check.is_error
        proposal = check.structured_content
        assert proposal["diff"] == {"added": ["new"], "removed": ["old"], "changed": {}}
        assert proposal["tools"][0]["annotations"]["destructiveHint"] is True
        assert "private.invalid" not in json.dumps(proposal)
        assert "secret-not-for-results" not in json.dumps(proposal)
        assert len(discover[1]) == 1
        assert discover[1][0][1] == {"Authorization": "Bearer secret-not-for-results"}
        assert "generation.old" in registry.catalog.tools
        apply = await invoke(
            registry, "apply", upstream_id="generation", candidate_id=proposal["candidate_id"]
        )
        assert apply.structured_content["status"] == "applied"
        assert "generation.new" in registry.catalog.tools
        assert registry.catalog.configs["generation"].headers() == source.headers()
        assert registry.catalog.configs["generation"].url == source.url
        assert registry._connections["other"] is other_connection
        assert not registry._connections["generation"]._started
        listed = await on_list_tools(SimpleNamespace(lifespan_context=registry), None)
        assert "generation.new" in {tool.name for tool in listed.tools}
        assert (tmp_path / "generation.json").stat().st_mode & 0o777 == 0o600
        assert "private.invalid" not in (tmp_path / "generation.json").read_text()
        assert "secret-not-for-results" not in (tmp_path / "generation.json").read_text()
        revision = apply.structured_content["revision"]
    restarted = UpstreamRegistry(Catalog([source, other]), catalog_state_dir=tmp_path)
    async with restarted.run():
        assert "generation.new" in restarted.catalog.tools
        stale = await invoke(restarted, "rollback", upstream_id="generation", revision="a" * 64)
        assert stale.is_error and stale.content[0].text == "stale_revision"
        rollback = await invoke(restarted, "rollback", upstream_id="generation", revision=revision)
        assert rollback.structured_content["status"] == "rolled_back"
        assert "generation.old" in restarted.catalog.tools
        assert len(discover[1]) == 1  # apply/rollback make no upstream requests
    restored = UpstreamRegistry(Catalog([source, other]), catalog_state_dir=tmp_path)
    async with restored.run():
        assert "generation.old" in restored.catalog.tools


async def test_disabled_management_is_hidden_and_rejected(discover):
    registry = UpstreamRegistry(Catalog([http_config()]))
    async with registry.run():
        listed = await on_list_tools(SimpleNamespace(lifespan_context=registry), None)
        assert not any(t.name.startswith("hub.catalog.") for t in listed.tools)
        result = await invoke(registry, "check", upstream_id="generation")
        assert result.is_error and result.content[0].text == "catalog_management_disabled"
        assert not discover[1]


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"upstream_id": "../private"},
        {"upstream_id": "generation", "url": "https://evil"},
        {"upstream_id": "generation", "token": "secret"},
    ],
)
async def test_no_caller_endpoints_paths_or_credentials(tmp_path, discover, arguments):
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        result = await invoke(registry, "check", **arguments)
        assert result.is_error and result.content[0].text == "invalid_catalog_arguments"
        assert not discover[1]


@pytest.mark.parametrize("fault", ["duplicate", "partial", "empty", "invalid_schema", "oversize"])
async def test_bad_discovery_cannot_change_catalog(tmp_path, discover, fault):
    listed = discover[0]
    if fault == "duplicate":
        listed.tools *= 2
    elif fault == "partial":
        listed.next_cursor = "next"
    elif fault == "empty":
        listed.tools = []
    elif fault == "invalid_schema":
        listed.tools[0].input_schema = {"type": "object", "properties": {"x": {"type": "bad"}}}
    else:
        listed.tools[0].description = "x" * catalog_update.MAX_BYTES
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        result = await invoke(registry, "check", upstream_id="generation")
        assert result.is_error
        assert registry.catalog_manager.candidates == {}
        assert "generation.old" in registry.catalog.tools
        assert not (tmp_path / "generation.json").exists()


async def test_offline_error_is_secret_free(tmp_path, monkeypatch):
    async def fail(*args):
        raise ValueError("private endpoint and super-secret payload")

    monkeypatch.setattr(catalog_check, "_list_tools", fail)
    monkeypatch.setenv("PRIVATE_UPSTREAM_TOKEN", "secret")
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        result = await invoke(registry, "check", upstream_id="generation")
        assert result.is_error and result.content[0].text == "catalog_discovery_failed"


async def test_stale_expired_and_superseded_candidates(tmp_path, discover, monkeypatch):
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        manager = registry.catalog_manager
        first = await manager.check(registry, "generation")
        second = await manager.check(registry, "generation")
        with pytest.raises(CatalogUpdateError, match="superseded"):
            await manager.apply(registry, "generation", first["candidate_id"])
        candidate = manager.candidates["generation"]
        candidate.expires = 0
        with pytest.raises(CatalogUpdateError, match="stale_candidate"):
            await manager.apply(registry, "generation", second["candidate_id"])
        third = await manager.check(registry, "generation")
        registry.catalog.configs["generation"].tools[0].description = "changed by operator"
        with pytest.raises(CatalogUpdateError, match="stale_candidate"):
            await manager.apply(registry, "generation", third["candidate_id"])


async def test_busy_target_refuses_apply_but_other_routes_continue(tmp_path, discover):
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        entered, release = asyncio.Event(), asyncio.Event()

        async def waiting(*args):
            entered.set()
            await release.wait()
            return CallToolResult(content=[])

        registry._connections["generation"].call_tool = waiting
        request = asyncio.create_task(registry.call_public_tool("generation.old", {}))
        await entered.wait()
        manager = registry.catalog_manager
        proposal = await manager.check(registry, "generation")
        with pytest.raises(CatalogUpdateError, match="busy"):
            await manager.apply(registry, "generation", proposal["candidate_id"])
        assert "generation.old" in registry.catalog.tools
        release.set()
        await request
        assert registry._active_calls["generation"] == 0
        await manager.apply(registry, "generation", proposal["candidate_id"])


async def test_write_failure_keeps_memory_disk_and_candidate(tmp_path, discover, monkeypatch):
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        manager = registry.catalog_manager
        proposal = await manager.check(registry, "generation")

        def fail(*args):
            raise OSError("private path")

        monkeypatch.setattr(catalog_update.os, "replace", fail)
        with pytest.raises(CatalogUpdateError, match="persistence_failed"):
            await manager.apply(registry, "generation", proposal["candidate_id"])
        assert "generation.old" in registry.catalog.tools
        assert "generation" in manager.candidates
        assert not registry._refreshing
        assert not (tmp_path / "generation.json").exists()
        assert not list(tmp_path.glob("_*.tmp"))


async def test_post_rename_fsync_failure_does_not_diverge_memory_from_disk(
    tmp_path,
    discover,
    monkeypatch,
):
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        manager = registry.catalog_manager
        proposal = await manager.check(registry, "generation")
        fsync = os.fsync
        calls = []

        def fail_directory(fd):
            calls.append(fd)
            if len(calls) == 2:
                raise OSError("directory sync failed")
            return fsync(fd)

        monkeypatch.setattr(catalog_update.os, "fsync", fail_directory)
        result = await manager.apply(registry, "generation", proposal["candidate_id"])
        assert result["status"] == "durability_unconfirmed" and not result["durable"]
        assert "generation.new" in registry.catalog.tools
        assert json.loads((tmp_path / "generation.json").read_text())["current"][0]["name"] == "new"


async def test_desktop_mismatch_is_reviewable_then_reconnects(tmp_path):
    registry = UpstreamRegistry(Catalog([desktop_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        connection = registry._connections["cutwork"]
        hello = registration()
        hello["tools"][1]["inputSchema"] = {
            "type": "object",
            "properties": {"new": {"type": "string"}},
        }
        hello["tools"].append({"name": "fresh", "inputSchema": {"type": "object"}})
        rejected = Socket()
        await rejected.incoming.put(hello)
        await connection.serve(rejected)
        assert rejected.closed and connection.catalog_mismatch
        proposal = await registry.catalog_manager.check(registry, "cutwork")
        assert proposal["metadata_source"] == "desktop_schemas_only"
        assert proposal["diff"] == {
            "added": ["fresh"],
            "removed": [],
            "changed": {"edit": ["input_schema"]},
        }
        result = await registry.catalog_manager.apply(registry, "cutwork", proposal["candidate_id"])
        assert result["desktop_reconnect_required"]
        socket = Socket()
        await socket.incoming.put(hello)
        task = asyncio.create_task(connection.serve(socket))
        assert await asyncio.wait_for(socket.outgoing.get(), 1) == {"type": "ready", "version": 1}
        await socket.close(1000)
        await task


async def test_readonly_registration_never_deletes_edit_tools_or_keeps_old_candidate(tmp_path):
    registry = UpstreamRegistry(Catalog([desktop_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        connection = registry._connections["cutwork"]
        socket, task = await attach(connection)
        proposal = await registry.catalog_manager.check(registry, "cutwork")
        await socket.close(1000)
        await task
        socket, task = await attach(connection, "readOnly")
        with pytest.raises(CatalogUpdateError, match="stale_desktop"):
            await registry.catalog_manager.apply(registry, "cutwork", proposal["candidate_id"])
        with pytest.raises(CatalogUpdateError, match="full_edit"):
            await registry.catalog_manager.check(registry, "cutwork")
        assert "cutwork.edit" in registry.catalog.tools
        await socket.close(1000)
        await task


async def test_unchanged_apply_keeps_idle_desktop_and_reviewed_metadata(tmp_path):
    config = desktop_config()
    config.tools[1].description = "Reviewed editor operation"
    config.tools[1].annotations.destructive_hint = False
    registry = UpstreamRegistry(Catalog([config]), catalog_state_dir=tmp_path)
    async with registry.run():
        socket, task = await attach(registry._connections["cutwork"])
        proposal = await registry.catalog_manager.check(registry, "cutwork")
        assert proposal["status"] == "matched"
        assert proposal["tools"][0]["description"] == "Reviewed editor operation"
        revision = proposal["revision"]
        result = await registry.catalog_manager.apply(registry, "cutwork", proposal["candidate_id"])
        assert result["status"] == "unchanged"
        assert result["revision"] == revision
        assert not result["desktop_reconnect_required"] and not result["client_refresh_required"]
        assert not socket.closed and registry._connections["cutwork"].connected
        assert not (tmp_path / "cutwork.json").exists()
        await socket.close(1000)
        await task


async def test_unchanged_apply_preserves_previous_generation_across_restart(tmp_path, discover):
    source = http_config()
    registry = UpstreamRegistry(Catalog([source]), catalog_state_dir=tmp_path)
    async with registry.run():
        manager = registry.catalog_manager
        proposal = await manager.check(registry, "generation")
        applied = await manager.apply(registry, "generation", proposal["candidate_id"])
        revision = applied["revision"]
        saved = (tmp_path / "generation.json").read_bytes()
        repeated = await manager.check(registry, "generation")
        assert repeated["status"] == "matched"
        result = await invoke(
            registry, "apply", upstream_id="generation", candidate_id=repeated["candidate_id"]
        )
        assert result.structured_content["status"] == "unchanged"
        assert result.structured_content["revision"] == revision
        assert (tmp_path / "generation.json").read_bytes() == saved
        assert manager.records["generation"]["previous"][0]["name"] == "old"
        assert "generation" not in manager.candidates
    restarted = UpstreamRegistry(Catalog([source]), catalog_state_dir=tmp_path)
    async with restarted.run():
        restored = await restarted.catalog_manager.rollback(restarted, "generation", revision)
        assert restored["status"] == "rolled_back"
        assert "generation.old" in restarted.catalog.tools


async def test_state_lock_and_changed_deployment_fail_closed(tmp_path, discover):
    source = http_config()
    registry = UpstreamRegistry(Catalog([source]), catalog_state_dir=tmp_path)
    async with registry.run():
        with pytest.raises(CatalogUpdateError, match="state_unavailable"):
            UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
        proposal = await registry.catalog_manager.check(registry, "generation")
        await registry.catalog_manager.apply(registry, "generation", proposal["candidate_id"])
    source = UpstreamConfig.model_validate(
        {**source.model_dump(), "url": "https://different.invalid/mcp"}
    )
    with pytest.raises(CatalogUpdateError, match="incompatible"):
        UpstreamRegistry(Catalog([source]), catalog_state_dir=tmp_path)
    # Failed construction releases the state lock.
    recovered = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with recovered.run():
        assert "generation.new" in recovered.catalog.tools


@pytest.mark.parametrize(
    "raw",
    [
        [{"name": "a", "annotations": {"readOnlyHint": "true"}}],
        [{"name": "bad/name"}],
        [{"name": "x" * 129}],
        [{"name": "a"}] * 513,
    ],
)
def test_strict_catalog_validation(raw):
    with pytest.raises(CatalogUpdateError):
        validate_tools(raw)


def test_management_namespace_is_reserved():
    with pytest.raises(ValueError, match="reserved"):
        Catalog(
            [
                UpstreamConfig(
                    id="bad",
                    namespace="hub",
                    url="https://example.invalid/mcp",
                    tools=[ToolConfig(name="catalog.apply")],
                )
            ]
        )


async def test_empty_original_catalog_can_be_restored_and_restarted(tmp_path, discover):
    source = http_config()
    source.tools = []
    registry = UpstreamRegistry(Catalog([source]), catalog_state_dir=tmp_path)
    async with registry.run():
        manager = registry.catalog_manager
        proposal = await manager.check(registry, "generation")
        result = await manager.apply(registry, "generation", proposal["candidate_id"])
        await manager.rollback(registry, "generation", result["revision"])
        assert not registry.catalog.tools
    restored = UpstreamRegistry(Catalog([source]), catalog_state_dir=tmp_path)
    async with restored.run():
        assert not restored.catalog.tools


async def test_concurrent_check_is_bounded_and_cancel_releases_slot(tmp_path, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait(*args):
        entered.set()
        await release.wait()
        return discovered()

    monkeypatch.setattr(catalog_check, "_list_tools", wait)
    monkeypatch.setenv("PRIVATE_UPSTREAM_TOKEN", "secret")
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():
        manager = registry.catalog_manager
        request = asyncio.create_task(manager.check(registry, "generation"))
        await entered.wait()
        with pytest.raises(CatalogUpdateError, match="check_busy"):
            await manager.check(registry, "generation")
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not manager._checking
        release.set()
        assert (await manager.check(registry, "generation"))["status"] == "changes"


async def test_registry_cancellation_unpins_active_call(tmp_path):
    entered = asyncio.Event()
    registry = UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)
    async with registry.run():

        async def wait(*args):
            entered.set()
            await asyncio.Event().wait()

        registry._connections["generation"].call_tool = wait
        request = asyncio.create_task(registry.call_public_tool("generation.old", {}))
        await entered.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert registry._active_calls["generation"] == 0


async def test_default_desktop_discovery_has_no_new_validation_or_retention():
    registry = UpstreamRegistry(Catalog([desktop_config()]))
    async with registry.run():
        connection = registry._connections["cutwork"]
        hello = registration()
        hello["tools"].append({"name": "ignored-extra", "inputSchema": {"type": "invalid"}})
        socket = Socket()
        await socket.incoming.put(hello)
        task = asyncio.create_task(connection.serve(socket))
        assert await asyncio.wait_for(socket.outgoing.get(), 1) == {"type": "ready", "version": 1}
        assert connection.catalog_observation is None
        await socket.close(1000)
        await task


@pytest.mark.parametrize("fault", ["corrupt", "symlink"])
def test_untrusted_state_files_fail_closed(tmp_path, fault):
    path = tmp_path / "generation.json"
    if fault == "corrupt":
        path.write_text("not-json")
    else:
        target = tmp_path / "elsewhere"
        target.write_text("private data")
        path.symlink_to(target)
    with pytest.raises(CatalogUpdateError, match="state_unavailable"):
        UpstreamRegistry(Catalog([http_config()]), catalog_state_dir=tmp_path)


async def test_cancelled_http_waiter_still_fences_pending_upstream_call(
    tmp_path,
    discover,
    fake_transport,
):
    config = http_config()
    fake_transport["tools"] = [
        SimpleNamespace(name="old", input_schema=config.tools[0].input_schema)
    ]
    fake_transport.update(block_calls=True, entered=asyncio.Event(), release=asyncio.Event())
    registry = UpstreamRegistry(Catalog([config]), catalog_state_dir=tmp_path)
    async with registry.run():
        request = asyncio.create_task(registry.call_public_tool("generation.old", {}))
        await fake_transport["entered"].wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert registry._active_calls["generation"] == 0
        assert registry._connections["generation"].processing
        proposal = await registry.catalog_manager.check(registry, "generation")
        with pytest.raises(CatalogUpdateError, match="busy"):
            await registry.catalog_manager.apply(registry, "generation", proposal["candidate_id"])
        fake_transport["release"].set()
        with anyio.fail_after(1):
            while registry._connections["generation"].processing:
                await anyio.sleep(0)
        await registry.catalog_manager.apply(registry, "generation", proposal["candidate_id"])
        assert fake_transport["calls"] == 1
