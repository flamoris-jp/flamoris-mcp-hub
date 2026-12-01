import json
import logging
from types import SimpleNamespace

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from test_provenance_http import ANONYMOUS, running

from flamoris_mcp_hub.auth import CLIENTS_FILE_ENV, TOKEN_ENV
from flamoris_mcp_hub.catalog_check import _contract
from flamoris_mcp_hub.catalog_update import CatalogManager, difference, tool_data
from flamoris_mcp_hub.config import Catalog, ToolConfig, UpstreamConfig
from flamoris_mcp_hub.server import create_app
from flamoris_mcp_hub.upstream import LazyConnection, UpstreamRegistry

KEY = "openai/fileParams"
FILE = {
    "type": "object",
    "properties": {
        name: {"type": "string"} for name in ("download_url", "file_id", "mime_type", "file_name")
    },
    "required": ["download_url", "file_id"],
}
SCHEMA = {
    "type": "object",
    "properties": {"file": FILE},
    "required": ["file"],
    "additionalProperties": False,
}


def config(**changes):
    return UpstreamConfig(
        id="files",
        namespace="files_test",
        url="https://files.example/mcp",
        tools=[ToolConfig(name="save", input_schema=SCHEMA, **changes)],
    )


def test_metadata_is_pinned_and_legacy_serialization_is_unchanged():
    old = config()
    new = config(file_params=["file"])
    assert "file_params" not in old.model_dump(mode="json")["tools"][0]
    assert "file_params" not in tool_data(old.tools)[0]
    assert difference(old.tools, new.tools)["changed"] == {"save": ["file_params"]}
    connection = LazyConnection(new)
    actual = Tool(name="save", input_schema=SCHEMA)
    with pytest.raises(LookupError, match="file metadata changed"):
        connection._check_catalog(SimpleNamespace(tools=[actual]))
    actual.meta = {KEY: ["file"]}
    connection._check_catalog(SimpleNamespace(tools=[actual]))
    result = _contract(SimpleNamespace(tools=[actual]))
    assert result["save"]["file_params"] == ["file"]


@pytest.mark.parametrize(
    "change", ["missing_name", "missing_property", "optional_required", "recursive", "duplicates"]
)
def test_invalid_host_file_metadata_fails_closed(change):
    schema = json.loads(json.dumps(SCHEMA))
    names = ["file"]
    if change == "missing_name":
        names = ["missing"]
    elif change == "missing_property":
        del schema["properties"]["file"]["properties"]["mime_type"]
    elif change == "optional_required":
        schema["properties"]["file"]["required"].append("file_name")
    elif change == "recursive":
        schema["$defs"] = {"File": {"$ref": "#/$defs/File"}}
        schema["properties"]["file"] = {"$ref": "#/$defs/File"}
    else:
        names = ["file", "file"]
    with pytest.raises(ValueError):
        ToolConfig(name="save", input_schema=schema, file_params=names)


async def test_real_mcp_http_discovery_forwarding_and_private_validation(
    tmp_path, monkeypatch, caplog
):
    calls = []

    async def list_tools(ctx, params):
        return ListToolsResult(tools=[Tool(name="save", input_schema=SCHEMA, meta={KEY: ["file"]})])

    async def call_tool(ctx, params):
        calls.append(params.arguments)
        return CallToolResult(
            content=[TextContent(type="text", text="stored")],
            structured_content={"phase": "committed"},
        )

    producer = Server("attachment producer", on_list_tools=list_tools, on_call_tool=call_tool)
    monkeypatch.setenv(TOKEN_ENV, ANONYMOUS)
    monkeypatch.delenv(CLIENTS_FILE_ENV, raising=False)
    monkeypatch.setenv("FLAMORIS_MCP_HUB_ENV_FILE", str(tmp_path / "absent"))
    async with running(producer.streamable_http_app()) as source_url:
        route = config(file_params=["file"])
        route.url = source_url
        catalog = Catalog([route])
        registry = UpstreamRegistry(catalog)
        monkeypatch.setattr("flamoris_mcp_hub.server.start_registry", lambda: (catalog, registry))
        with caplog.at_level(logging.DEBUG):
            async with running(create_app()) as url:
                async with (
                    httpx2.AsyncClient(
                        headers={"Authorization": "Bearer " + ANONYMOUS}, trust_env=False
                    ) as client,
                    streamable_http_client(url, http_client=client) as streams,
                    ClientSession(*streams) as session,
                ):
                    await session.initialize()
                    listed = await session.list_tools()
                    tool = next(t for t in listed.tools if t.name == "files_test.save")
                    assert tool.meta == {KEY: ["file"]}
                    payload = {
                        "file": {
                            "download_url": "https://files.example/signed?token=SYNTHETIC_PRIVATE_URL",
                            "file_id": "file-synthetic",
                        }
                    }
                    result = await session.call_tool(tool.name, payload)
                    assert result.structured_content == {"phase": "committed"}
                    # Invalid arguments must not echo the credential-bearing object.
                    bad = await session.call_tool(
                        tool.name, {**payload, "extra": "SYNTHETIC_PRIVATE_URL"}
                    )
                    assert bad.is_error and "SYNTHETIC_PRIVATE_URL" not in bad.content[0].text
                    assert calls == [payload]
        # An external client's own DEBUG output is not under Hub authority; only
        # Hub/SDK diagnostics created inside its scoped private boundary are sanitized.
        sanitized = [
            r for r in caplog.records if r.getMessage().startswith("File transport diagnostic")
        ]
        assert sanitized


async def test_managed_metadata_only_update_persists_and_rolls_back(tmp_path, monkeypatch):
    import flamoris_mcp_hub.catalog_check as checker

    old = config()
    catalog = Catalog([old])
    registry = UpstreamRegistry(catalog, catalog_state_dir=tmp_path / "catalogs")
    manager: CatalogManager = registry.catalog_manager

    async def discover(*args):
        return ListToolsResult(tools=[Tool(name="save", input_schema=SCHEMA, meta={KEY: ["file"]})])

    monkeypatch.setattr(checker, "_list_tools", discover)
    try:
        candidate = await manager.check(registry, "files")
        assert candidate["diff"]["changed"] == {"save": ["file_params"]}
        applied = await manager.apply(registry, "files", candidate["candidate_id"])
        assert registry.catalog.configs["files"].tools[0].file_params == ["file"]
        assert b'"file_params":["file"]' in (tmp_path / "catalogs/files.json").read_bytes()
        await manager.rollback(registry, "files", applied["revision"])
        assert registry.catalog.configs["files"].tools[0].file_params is None
    finally:
        manager.close()
