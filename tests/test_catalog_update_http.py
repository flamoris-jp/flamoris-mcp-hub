"""Fresh upstream discovery and live activation over actual authenticated MCP HTTP."""

import json
import logging

import httpx2
import pytest
import yaml
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route
from test_provenance_http import ANONYMOUS, SCHEMA, running

from flamoris_mcp_hub.auth import CLIENTS_FILE_ENV, TOKEN_ENV
from flamoris_mcp_hub.catalog_update import CatalogUpdateError
from flamoris_mcp_hub.config import Catalog, ToolConfig, UpstreamConfig
from flamoris_mcp_hub.server import create_app
from flamoris_mcp_hub.upstream import UpstreamRegistry


async def test_authenticated_check_apply_route_and_offline_rollback(tmp_path, monkeypatch):
    listed, called = [], []

    async def list_tools(ctx, params):
        listed.append("list")
        return ListToolsResult(tools=[Tool(name="new", input_schema=SCHEMA)])

    async def call_tool(ctx, params):
        called.append(params.name)
        return CallToolResult(content=[TextContent(type="text", text="upstream-result")])

    downstream = Server("test catalog producer", on_list_tools=list_tools, on_call_tool=call_tool)
    async with running(downstream.streamable_http_app()) as url:
        config_dir = tmp_path / "mcps"
        config_dir.mkdir()
        source = config_dir / "one.yaml"
        source.write_text(
            yaml.safe_dump(
                {
                    "id": "one",
                    "namespace": "one",
                    "url": url,
                    "tools": [{"name": "old", "input_schema": SCHEMA}],
                }
            )
        )
        original = source.read_bytes()
        monkeypatch.setenv(TOKEN_ENV, ANONYMOUS)
        monkeypatch.delenv(CLIENTS_FILE_ENV, raising=False)
        monkeypatch.setenv("FLAMORIS_MCP_HUB_CONFIG_DIR", str(config_dir))
        monkeypatch.setenv("FLAMORIS_MCP_HUB_ENV_FILE", str(tmp_path / "absent"))
        monkeypatch.setenv("FLAMORIS_MCP_HUB_CATALOG_STATE_DIR", str(tmp_path / "state"))
        async with running(create_app()) as hub_url:
            assert not listed and not called  # startup never discovers upstream
            async with httpx2.AsyncClient(trust_env=False) as anonymous:
                response = await anonymous.post(
                    hub_url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "hub.catalog.check",
                            "arguments": {"upstream_id": "one"},
                        },
                    },
                )
                assert response.status_code == 401
                assert not listed
            async with (
                httpx2.AsyncClient(
                    headers={"Authorization": "Bearer " + ANONYMOUS}, trust_env=False
                ) as client,
                streamable_http_client(hub_url, http_client=client) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                before = await session.list_tools()
                assert "one.old" in {tool.name for tool in before.tools}
                preview = await session.call_tool("hub.catalog.check", {"upstream_id": "one"})
                assert not preview.is_error
                candidate = preview.structured_content
                assert candidate["diff"]["added"] == ["new"]
                assert len(listed) == 1 and not called
                apply = await session.call_tool(
                    "hub.catalog.apply",
                    {
                        "upstream_id": "one",
                        "candidate_id": candidate["candidate_id"],
                    },
                )
                assert apply.structured_content["status"] == "applied"
                after = await session.list_tools()
                assert "one.new" in {tool.name for tool in after.tools}
                assert "one.old" not in {tool.name for tool in after.tools}
                assert not (await session.call_tool("one.new", {})).is_error
                assert called == ["new"]
                status = await session.call_tool("hub.upstreams.list", {})
                observed = json.loads(status.content[0].text)["upstreams"][0]
                assert observed["catalog_rollback_available"]
                assert observed["catalog_revision"] == apply.structured_content["revision"]
                list_count = len(listed)
                rollback = await session.call_tool(
                    "hub.catalog.rollback",
                    {
                        "upstream_id": "one",
                        "revision": observed["catalog_revision"],
                    },
                )
                assert rollback.structured_content["status"] == "rolled_back"
                assert len(listed) == list_count and called == ["new"]
        assert source.read_bytes() == original


@pytest.mark.parametrize("wire_format", ["json", "sse"])
async def test_malformed_discovery_redacts_payload_urls_and_tracebacks(
    tmp_path,
    monkeypatch,
    caplog,
    wire_format,
):
    payload_marker = "PRIVATE_DISCOVERY_RESPONSE_MARKER"
    endpoint_marker = "PRIVATE_DISCOVERY_ENDPOINT_MARKER"
    credential_marker = "PRIVATE_DISCOVERY_CREDENTIAL_MARKER"
    invalid_rpc = json.dumps({"jsonrpc": "2.0", "id": {"private": payload_marker}, "result": {}})

    async def endpoint(request):
        if request.method != "POST":
            return Response(status_code=405)
        if wire_format == "sse":
            return Response(
                "event: message\ndata: " + invalid_rpc + "\n\n", media_type="text/event-stream"
            )
        return Response(invalid_rpc, media_type="application/json")

    app = Starlette(routes=[Route("/mcp", endpoint, methods=["POST", "GET", "DELETE"])])
    monkeypatch.setenv("DISCOVERY_SECRET", credential_marker)
    async with running(app) as url:
        config = UpstreamConfig(
            id="one",
            namespace="one",
            url=url + "?private=" + endpoint_marker,
            api_key_env="DISCOVERY_SECRET",
            tools=[ToolConfig(name="old")],
        )
        registry = UpstreamRegistry(Catalog([config]), catalog_state_dir=tmp_path)
        # Exercise the SDK's actual malformed-response parser, including DEBUG
        # transport diagnostics and cleanup, rather than a mocked thrown error.
        with caplog.at_level(logging.DEBUG):
            async with registry.run():
                with pytest.raises(CatalogUpdateError, match="^catalog_discovery_failed$"):
                    await registry.catalog_manager.check(registry, "one")
        assert "Catalog discovery diagnostic redacted" in caplog.text
        for marker in (payload_marker, endpoint_marker, credential_marker):
            assert marker not in caplog.text
        for record in caplog.records:
            if record.getMessage() == "Catalog discovery diagnostic redacted":
                assert record.args == ()
                assert record.exc_info is None and record.exc_text is None
                assert record.stack_info is None
