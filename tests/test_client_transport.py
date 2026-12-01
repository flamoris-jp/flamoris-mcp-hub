"""Request capability observation is bounded, private and not an adapter claim."""

import json
from types import SimpleNamespace

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from test_provenance_http import ANONYMOUS, running

from flamoris_mcp_hub.auth import CLIENTS_FILE_ENV, TOKEN_ENV
from flamoris_mcp_hub.client_transport import CLIENT_CAPABILITIES, FILES, client_transport_status
from flamoris_mcp_hub.config import Catalog
from flamoris_mcp_hub.server import create_app
from flamoris_mcp_hub.upstream import UpstreamRegistry

MARKER = "SYNTHETIC_PRIVATE_METADATA"


@pytest.mark.parametrize(
    "files,present,declared",
    [
        (None, False, False),
        ({}, True, False),
        ({"download": {}}, True, True),
        ({"download": True}, True, False),
        ({"download": None}, True, False),
        ({"download": {"unused": MARKER}, "revision": MARKER}, True, True),
        ([MARKER], False, False),
        (MARKER, False, False),
    ],
)
def test_observation_never_echoes_metadata_or_claims_transfer(files, present, declared):
    ctx = SimpleNamespace(
        protocol_version="2026-07-28",
        meta={CLIENT_CAPABILITIES: {"extensions": {FILES: files}}, "private": MARKER},
    )
    result = client_transport_status(ctx)
    assert result["client_files_extension_present"] is present
    assert result["client_file_download_declared"] is declared
    assert result["hub_file_download_available"] is False
    assert result["download_state"] == "adapter_not_implemented"
    assert MARKER not in json.dumps(result)
    assert len(json.dumps(result)) < 512


@pytest.mark.parametrize(
    "meta",
    [
        None,
        "invalid",
        [],
        {CLIENT_CAPABILITIES: "invalid"},
        {CLIENT_CAPABILITIES: {"extensions": "invalid"}},
    ],
)
def test_missing_and_malformed_capabilities_are_not_an_unsupported_host_claim(meta):
    result = client_transport_status(SimpleNamespace(protocol_version=MARKER, meta=meta))
    assert result["protocol_version"] == "unknown"
    assert not result["client_file_download_declared"]
    assert MARKER not in json.dumps(result)


async def test_authenticated_real_http_reports_each_calls_metadata_without_sticky_state(
    tmp_path, monkeypatch
):
    catalog = Catalog([])
    registry = UpstreamRegistry(catalog)
    monkeypatch.setattr("flamoris_mcp_hub.server.start_registry", lambda: (catalog, registry))
    monkeypatch.setenv(TOKEN_ENV, ANONYMOUS)
    monkeypatch.delenv(CLIENTS_FILE_ENV, raising=False)
    monkeypatch.setenv("FLAMORIS_MCP_HUB_ENV_FILE", str(tmp_path / "absent"))
    async with running(create_app()) as url:
        async with (
            httpx2.AsyncClient(
                headers={"Authorization": "Bearer " + ANONYMOUS}, trust_env=False
            ) as http,
            streamable_http_client(url, http_client=http) as streams,
            ClientSession(*streams) as client,
        ):
            await client.initialize()
            for declared in [True, False, True]:
                meta = (
                    {
                        CLIENT_CAPABILITIES: {"extensions": {FILES: {"download": {}}}},
                        "private": MARKER,
                    }
                    if declared
                    else None
                )
                result = await client.call_tool("hub.upstreams.list", {}, meta=meta)
                body = json.loads(result.content[0].text)
                assert body["upstreams"] == []
                assert body["client_transport"]["client_file_download_declared"] is declared
                assert not body["client_transport"]["hub_file_download_available"]
                assert body["client_transport"]["hub_file_download_implemented"]
                assert MARKER not in result.content[0].text
            assert registry.status() == []
