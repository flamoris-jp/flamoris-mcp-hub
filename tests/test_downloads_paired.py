"""Optional local integration with the independently installed Files v1 SDK.

CI's independent producer fixture and Files' own real container tests are mandatory;
this test requires a local source checkout with its own environment, never credentials.
"""

import asyncio
import hashlib
import os
import socket
from pathlib import Path

import anyio
import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from test_provenance_http import ANONYMOUS, running

from flamoris_mcp_hub.auth import CLIENTS_FILE_ENV, TOKEN_ENV
from flamoris_mcp_hub.client_transport import FILES
from flamoris_mcp_hub.config import Catalog, ToolConfig, UpstreamConfig
from flamoris_mcp_hub.download_contract import MODE
from flamoris_mcp_hub.server import create_app
from flamoris_mcp_hub.upstream import UpstreamRegistry

SOURCE = """import os
import uvicorn
from pathlib import Path
from flamoris_files.models import Root
from flamoris_files.store import Store
from flamoris_files.server import create_app
base=Path(os.environ['FILES_TEST_BASE'])
store=Store([Root(root_id='assets',directory=str(base/'assets'))],base/'state')
app=create_app(store,os.environ['FILES_TEST_TOKEN'])
uvicorn.run(app,fd=int(os.environ['FILES_TEST_FD']),log_level='error',access_log=False)
"""


@pytest.mark.parametrize("size", [50, 250])
async def test_actual_files_v1_to_hub_v2_to_program_with_whole_hash(tmp_path, monkeypatch, size):
    root_value = os.getenv("FILES_TEST_SOURCE_ROOT")
    if not root_value:
        pytest.skip("Requires separately installed Files checkout")
    checkout = Path(root_value)
    python = checkout / ".venv/bin/python"
    assert python.is_file()
    assets = tmp_path / "assets"
    assets.mkdir()
    block = bytes(range(256)) * 4096
    expected = hashlib.sha256()
    with (assets / "synthetic.bin").open("wb") as output:
        for _ in range(size):
            output.write(block)
            expected.update(block)
    (assets / "synthetic.bin").chmod(0o600)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    token = "independent-files-service-token-" + "x" * 43
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(checkout / "src"),
        "FILES_TEST_BASE": str(tmp_path),
        "FILES_TEST_TOKEN": token,
        "FILES_TEST_FD": str(sock.fileno()),
    }
    child = await asyncio.create_subprocess_exec(
        str(python),
        "-c",
        SOURCE,
        env=env,
        pass_fds=(sock.fileno(),),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    sock.close()
    base = f"http://127.0.0.1:{port}"
    try:
        async with httpx2.AsyncClient(
            headers={"Authorization": "Bearer " + token}, trust_env=False
        ) as source_http:
            with anyio.fail_after(15):
                while True:
                    try:
                        if (await source_http.get(base + "/healthz")).status_code == 200:
                            break
                    except httpx2.HTTPError:
                        pass
                    assert child.returncode is None
                    await anyio.sleep(0.05)
            listed = await source_http.post(
                base + "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            descriptor = next(
                t for t in listed.json()["result"]["tools"] if t["name"] == "files_download_prepare"
            )
            source = (
                await source_http.post(
                    base + "/api/v1/tools/files_stat",
                    json={"root_id": "assets", "path": "synthetic.bin"},
                )
            ).json()
        monkeypatch.setenv(TOKEN_ENV, ANONYMOUS)
        monkeypatch.delenv(CLIENTS_FILE_ENV, raising=False)
        monkeypatch.setenv("FLAMORIS_MCP_HUB_ENV_FILE", str(tmp_path / "absent"))
        monkeypatch.setenv("FILES_TEST_PRODUCER_TOKEN", token)
        config = UpstreamConfig(
            id="files",
            namespace="files",
            url=base + "/mcp",
            api_key_env="FILES_TEST_PRODUCER_TOKEN",
            tools=[
                ToolConfig(
                    name=descriptor["name"],
                    description=descriptor["description"],
                    input_schema=descriptor["inputSchema"],
                    annotations=descriptor["annotations"],
                    download_transport=MODE,
                )
            ],
        )
        catalog = Catalog([config])
        registry = UpstreamRegistry(catalog)
        monkeypatch.setattr("flamoris_mcp_hub.server.start_registry", lambda: (catalog, registry))
        monkeypatch.setattr("flamoris_mcp_hub.server.download_policy", lambda: "")
        async with running(create_app()) as hub_url:
            async with (
                httpx2.AsyncClient(
                    headers={"Authorization": "Bearer " + ANONYMOUS}, trust_env=False
                ) as http,
                streamable_http_client(hub_url, http_client=http) as streams,
                ClientSession(*streams, extensions={FILES: {"download": {}}}) as client,
            ):
                await client.discover()
                result = await client.call_tool("files.files_download_prepare", source)
                assert not result.is_error
                target = result.meta[FILES]["downloads"][0]
                count = 0
                received = hashlib.sha256()
                async with http.stream(
                    "GET", hub_url + target["path"], headers=target["headers"]
                ) as response:
                    assert response.status_code == 200
                    async for chunk in response.aiter_bytes():
                        count += len(chunk)
                        received.update(chunk)
                assert count == size * 1024**2
                assert received.hexdigest() == expected.hexdigest() == source["sha256"][7:]
    finally:
        if child.returncode is None:
            child.terminate()
        with anyio.fail_after(5):
            await child.wait()
