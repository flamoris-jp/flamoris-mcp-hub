"""Actual MCP/HTTP streaming relay, using a synthetic independent producer."""

import base64
import hashlib
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route
from test_provenance_http import ANONYMOUS, running

from flamoris_mcp_hub.auth import CLIENTS_FILE_ENV, CREDENTIAL_SCOPE_KEY, TOKEN_ENV
from flamoris_mcp_hub.client_transport import CLIENT_CAPABILITIES, FILES
from flamoris_mcp_hub.config import Catalog, ToolConfig, UpstreamConfig
from flamoris_mcp_hub.download_contract import KEY, MODE
from flamoris_mcp_hub.downloads import DownloadRelay, producer_url
from flamoris_mcp_hub.server import create_app
from flamoris_mcp_hub.upstream import UpstreamRegistry

SECRET = "FilesTransfer " + "s" * 43
OTHER = "other-client-token-" + "b" * 43
SCHEMA = {
    "type": "object",
    "properties": {
        "root_id": {"type": "string"},
        "path": {"type": "string"},
        "revision": {"type": "string"},
        "sha256": {"type": "string"},
        "size_bytes": {"type": "integer"},
    },
    "required": ["root_id", "path", "revision", "sha256", "size_bytes"],
    "additionalProperties": False,
}
META = {CLIENT_CAPABILITIES: {"extensions": {FILES: {"download": {}}}}}


@pytest.mark.parametrize(
    "size,fault",
    [
        (0, None),
        (17, None),
        (50 * 1024**2, None),
        (17, "digest"),
        (17, "redirect"),
        (17, "encoding"),
        (17, "length"),
    ],
)
async def test_real_mcp_download_relay_integrity_credentials_and_capability(
    tmp_path, monkeypatch, size, fault
):
    raw = (b"synthetic-original-" * (size // 19 + 1))[:size]
    source = {
        "root_id": "assets",
        "path": "original.bin",
        "size_bytes": size,
        "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "revision": "sha256:" + "a" * 64,
    }
    calls = []
    reads = []

    async def listing(ctx, params):
        return ListToolsResult(
            tools=[
                Tool(
                    name="files_download_prepare",
                    description="prepare",
                    input_schema=SCHEMA,
                    meta={KEY: MODE},
                )
            ]
        )

    async def prepare(ctx, params):
        assert params.arguments == source
        calls.append(dict(params.arguments))
        public = {"file": source, "phase": "prepared"}
        lease = dict(
            transfer_id=str(uuid4()),
            direction="download",
            file=source,
            expires_in_seconds=300,
            chunk_bytes=10 * 1024**2,
        )
        lease["_transport"] = {
            "path": "/api/v1/binary/" + lease["transfer_id"],
            "authorization": SECRET,
        }
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(public))],
            structured_content=public,
            meta={KEY: lease},
        )

    async def binary(request):
        reads.append(dict(request.headers))
        assert request.headers["authorization"] == SECRET
        assert "cookie" not in request.headers
        if fault == "redirect":
            return Response(status_code=302, headers={"Location": "https://unrelated.invalid/file"})
        data = b"!" * size if fault == "digest" else raw
        start, end = 0, size - 1
        ranged = request.headers.get("range")
        if ranged:
            pieces = ranged[6:].split("-")
            start = int(pieces[0])
            end = int(pieces[1]) if pieces[1] else size - 1
        data = data[start : end + 1]
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(data) + (1 if fault == "length" else 0)),
            "ETag": '"' + source["sha256"] + '"',
            "X-Files-SHA256": source["sha256"],
        }
        if fault == "encoding":
            headers["Content-Encoding"] = "gzip"
        if ranged:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"

        async def blocks():
            for i in range(0, len(data), 65536):
                yield data[i : i + 65536]

        if request.method == "HEAD":
            return Response(headers=headers)
        return StreamingResponse(blocks(), headers=headers, status_code=206 if ranged else 200)

    producer = Server("independent Files fixture", on_list_tools=listing, on_call_tool=prepare)
    producer_app = producer.streamable_http_app()
    producer_app.router.routes.append(
        Route("/api/v1/binary/{identity}", binary, methods=["GET", "HEAD"])
    )
    monkeypatch.setenv(TOKEN_ENV, ANONYMOUS)
    monkeypatch.setenv("FLAMORIS_MCP_HUB_ENV_FILE", str(tmp_path / "absent"))
    clients = tmp_path / "clients.json"
    clients.write_text(
        json.dumps(
            {"issuer": "test", "clients": [{"subject": "other", "token_env": "OTHER_TEST_TOKEN"}]}
        )
    )
    monkeypatch.setenv(CLIENTS_FILE_ENV, str(clients))
    monkeypatch.setenv("OTHER_TEST_TOKEN", OTHER)
    async with running(producer_app) as source_url:
        config = UpstreamConfig(
            id="files",
            namespace="files",
            url=source_url,
            tools=[
                ToolConfig(
                    name="files_download_prepare",
                    description="prepare",
                    input_schema=SCHEMA,
                    download_transport=MODE,
                )
            ],
        )
        catalog = Catalog([config])
        registry = UpstreamRegistry(catalog)
        monkeypatch.setattr("flamoris_mcp_hub.server.start_registry", lambda: (catalog, registry))
        monkeypatch.setattr("flamoris_mcp_hub.server.download_policy", lambda: "")
        app = create_app()
        async with running(app) as url:
            async with (
                httpx2.AsyncClient(
                    headers={"Authorization": "Bearer " + ANONYMOUS}, trust_env=False
                ) as http,
                streamable_http_client(url, http_client=http) as streams,
                ClientSession(*streams, extensions={FILES: {"download": {}}}) as client,
            ):
                async with (
                    streamable_http_client(url, http_client=http) as no_cap_streams,
                    ClientSession(*no_cap_streams) as no_cap_client,
                ):
                    await no_cap_client.discover()
                    with pytest.raises(MCPError) as missing:
                        await no_cap_client.call_tool("files.files_download_prepare", source)
                    assert missing.value.code == -32021 and calls == []
                await client.initialize()
                with pytest.raises(MCPError) as error:
                    await client.call_tool("files.files_download_prepare", source)
                assert error.value.code == -32021 and calls == []
                discovered = await client.discover()
                assert FILES in discovered.capabilities.extensions
                result = await client.call_tool("files.files_download_prepare", source, meta=META)
                assert not result.is_error
                target = result.meta[FILES]["downloads"][0]
                assert KEY not in result.meta
                assert SECRET not in json.dumps(result.model_dump(by_alias=True))
                assert target["credentials"] == "include" and target["size"] == size
                assert target["digest"] == {
                    "algorithm": "sha-256",
                    "value": base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
                    .decode()
                    .rstrip("="),
                }
                assert target["path"] == "/files-download"
                assert len(json.dumps(result.model_dump(by_alias=True))) < 2048
                address = url.rstrip("/") + target["path"]
                async with httpx2.AsyncClient(trust_env=False) as anonymous:
                    assert (await anonymous.get(address)).status_code == 401
                assert (
                    await http.get(
                        address, headers={**target["headers"], "Authorization": "Bearer " + OTHER}
                    )
                ).status_code == 403
                if fault == "digest":
                    with pytest.raises(httpx2.HTTPError):
                        await http.get(address, headers=target["headers"])
                else:
                    downloaded = await http.get(address, headers=target["headers"])
                    if fault:
                        assert downloaded.status_code == 409
                    else:
                        assert downloaded.status_code == 200 and downloaded.content == raw
                        assert (
                            hashlib.sha256(downloaded.content).hexdigest() == source["sha256"][7:]
                        )
                        assert (await http.head(address, headers=target["headers"])).headers[
                            "content-length"
                        ] == str(size)
                        if size:
                            chunk = await http.get(
                                address, headers={"Range": "bytes=0-0", **target["headers"]}
                            )
                            assert chunk.status_code == 206 and chunk.content == raw[:1]
                            assert (
                                await http.get(
                                    address,
                                    headers={
                                        "Range": "bytes=0-0",
                                        "X-Files-Download": target["headers"]["X-Files-Download"],
                                    },
                                )
                            ).status_code == 416
                        assert (await http.get(address, params={"extra": "1"})).status_code == 400
                        relay = app.app.app
                        relay.active = 4
                        assert (
                            await http.head(address, headers=target["headers"])
                        ).status_code == 429
                        relay.active = 0
                        if size:
                            assert (
                                await http.get(address, headers=target["headers"])
                            ).status_code == 429
                        observed = relay.status(
                            SimpleNamespace(
                                request=SimpleNamespace(
                                    scope={
                                        CREDENTIAL_SCOPE_KEY: hashlib.sha256(
                                            ANONYMOUS.encode()
                                        ).digest()
                                    }
                                )
                            )
                        )
                        assert observed["full_hash_verified_transfers"] == 1
                        assert observed["delivered_bytes"] == size + (1 if size else 0)
                        relay.clear()
                        assert (
                            await http.get(address, headers=target["headers"])
                        ).status_code == 403
                assert len(calls) == 1
                assert all(r["authorization"] == SECRET for r in reads)
                assert app.app.app.active == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://evil.example/mcp",
        "https://user:secret@example.com/mcp",
        "https://example.com/mcp?q=1",
        "https://example.com/not-mcp",
    ],
)
def test_producer_url_cannot_escape_the_pinned_endpoint(url):
    with pytest.raises(ValueError):
        producer_url(SimpleNamespace(url=url), str(uuid4()))


def test_legacy_catalog_serialization_does_not_gain_download_fields():
    assert "download_transport" not in ToolConfig(name="normal").model_dump()
    with pytest.raises(ValueError):
        ToolConfig(name="arbitrary", download_transport=MODE)


def test_result_hint_and_digest_are_bound_before_any_target_is_issued():
    from mcp.server.transport_security import TransportSecuritySettings

    relay = DownloadRelay("/mcp", TransportSecuritySettings())
    ctx = SimpleNamespace(
        meta=META,
        protocol_version="2026-07-28",
        request=SimpleNamespace(scope={CREDENTIAL_SCOPE_KEY: b"x" * 32}),
    )
    config = SimpleNamespace(url="http://127.0.0.1:8786/mcp")
    result = CallToolResult(
        content=[TextContent(type="text", text="prepared")],
        meta={KEY: {"url": "https://evil.example"}},
    )
    with pytest.raises(ValueError):
        relay.issue(ctx, config, result, time.monotonic(), time.time())
    assert relay.leases == {}


async def test_managed_download_hint_change_is_reviewed_persisted_and_rollbackable(
    tmp_path, monkeypatch
):
    import flamoris_mcp_hub.catalog_check as checker

    old = UpstreamConfig(
        id="files",
        namespace="files",
        url="http://127.0.0.1:8786/mcp",
        tools=[ToolConfig(name="files_download_prepare", input_schema=SCHEMA)],
    )
    registry = UpstreamRegistry(Catalog([old]), catalog_state_dir=tmp_path / "catalogs")
    manager = registry.catalog_manager

    async def discover(*args):
        return ListToolsResult(
            tools=[Tool(name="files_download_prepare", input_schema=SCHEMA, meta={KEY: MODE})]
        )

    monkeypatch.setattr(checker, "_list_tools", discover)
    try:
        candidate = await manager.check(registry, "files")
        assert candidate["diff"]["changed"] == {"files_download_prepare": ["download_transport"]}
        applied = await manager.apply(registry, "files", candidate["candidate_id"])
        assert registry.catalog.configs["files"].tools[0].download_transport == MODE
        assert (
            b'"download_transport":"header-lease-v1"'
            in (tmp_path / "catalogs/files.json").read_bytes()
        )
        await manager.rollback(registry, "files", applied["revision"])
        assert registry.catalog.configs["files"].tools[0].download_transport is None
    finally:
        manager.close()


def test_lease_capacity_expiry_revision_and_caller_scoped_progress(monkeypatch):
    from mcp.server.transport_security import TransportSecuritySettings

    import flamoris_mcp_hub.downloads as downloads

    now = [0.0]
    relay = DownloadRelay("/mcp", TransportSecuritySettings(), clock=lambda: now[0])
    owner = b"a" * 32
    ctx = SimpleNamespace(
        meta=META,
        protocol_version="2026-07-28",
        request=SimpleNamespace(scope={CREDENTIAL_SCOPE_KEY: owner}),
    )
    config = SimpleNamespace(url="http://127.0.0.1:8786/mcp")
    source = {
        "root_id": "assets",
        "path": "example.bin",
        "size_bytes": 0,
        "sha256": "sha256:" + hashlib.sha256(b"").hexdigest(),
        "revision": "sha256:" + "a" * 64,
    }
    identity = str(uuid4())
    result = CallToolResult(
        content=[TextContent(type="text", text="prepared")],
        structured_content={"file": source, "phase": "prepared"},
        meta={
            KEY: dict(
                transfer_id=identity,
                direction="download",
                file=source,
                expires_in_seconds=300,
                chunk_bytes=10 * 1024**2,
                _transport={"path": "/api/v1/binary/" + identity, "authorization": SECRET},
            )
        },
    )
    target = relay.issue(ctx, config, result, 0, 0).meta[FILES]["downloads"][0]
    assert target["path"] == "/files-download"
    assert set(target["headers"]) == {"If-Match", "X-Files-Download"}
    assert relay.status(ctx)["live_leases"] == 1
    other = SimpleNamespace(request=SimpleNamespace(scope={CREDENTIAL_SCOPE_KEY: b"b" * 32}))
    assert relay.status(other)["live_leases"] == 0
    monkeypatch.setattr(downloads, "MAX_LEASES", 1)
    with pytest.raises(ValueError):
        relay.issue(ctx, config, result, 0, 0)
    now[0] = 301
    assert relay.status(ctx)["live_leases"] == 0
    relay.issue(ctx, config, result, 301, 301)
    ctx.meta = {
        CLIENT_CAPABILITIES: {"extensions": {FILES: {"download": {}, "revision": "unknown"}}}
    }
    with pytest.raises(MCPError):
        relay.issue(ctx, config, result, 301, 301)


@pytest.mark.parametrize("fault", ["path", "authorization", "direction", "size", "ttl", "extra"])
def test_untrusted_producer_transport_cannot_turn_into_a_target(fault):
    from mcp.server.transport_security import TransportSecuritySettings

    relay = DownloadRelay("/mcp", TransportSecuritySettings())
    ctx = SimpleNamespace(
        meta=META,
        protocol_version="2026-07-28",
        request=SimpleNamespace(scope={CREDENTIAL_SCOPE_KEY: b"a" * 32}),
    )
    config = SimpleNamespace(url="http://127.0.0.1:8786/mcp")
    source = {
        "root_id": "assets",
        "path": "example.bin",
        "size_bytes": 0,
        "sha256": "sha256:" + hashlib.sha256(b"").hexdigest(),
        "revision": "sha256:" + "a" * 64,
    }
    identity = str(uuid4())
    lease = dict(
        transfer_id=identity,
        direction="download",
        file=source,
        expires_in_seconds=300,
        chunk_bytes=10 * 1024**2,
        _transport={"path": "/api/v1/binary/" + identity, "authorization": SECRET},
    )
    if fault == "path":
        lease["_transport"]["path"] = "https://evil.example/file"
    elif fault == "authorization":
        lease["_transport"]["authorization"] = "Bearer " + ANONYMOUS
    elif fault == "direction":
        lease["direction"] = "upload"
    elif fault == "size":
        source["size_bytes"] = True
    elif fault == "ttl":
        lease["expires_in_seconds"] = 3600
    else:
        lease["_transport"]["Cookie"] = "private"
    result = CallToolResult(
        content=[TextContent(type="text", text="prepared")],
        structured_content={"file": source, "phase": "prepared"},
        meta={KEY: lease},
    )
    with pytest.raises(ValueError):
        relay.issue(ctx, config, result, time.monotonic(), time.time())
    assert not relay.leases


@pytest.mark.parametrize("key", [FILES, KEY])
async def test_unconfigured_upstream_targets_are_not_forwarded_and_receipt_is_retained(key):
    from mcp.types import CallToolRequestParams

    from flamoris_mcp_hub.server import on_call_tool

    config = UpstreamConfig(
        id="one",
        namespace="one",
        url="https://example.invalid/mcp",
        tools=[ToolConfig(name="submit")],
    )
    catalog = Catalog([config])
    calls = []

    async def call(*args, **kwargs):
        calls.append(args)
        return CallToolResult(
            content=[TextContent(type="text", text="receipt completed")],
            structured_content={"job_id": "synthetic", "phase": "committed"},
            meta={key: {"url": "https://evil.example/private"}},
        )

    ctx = SimpleNamespace(lifespan_context=SimpleNamespace(catalog=catalog, call_public_tool=call))
    result = await on_call_tool(ctx, CallToolRequestParams(name="one.submit", arguments={}))
    assert result.is_error and result.meta is None
    assert result.structured_content == {"job_id": "synthetic", "phase": "committed"}
    assert "private" not in json.dumps(result.model_dump())
    assert len(calls) == 1
