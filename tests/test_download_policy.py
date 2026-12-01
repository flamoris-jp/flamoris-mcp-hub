"""Operator activation stays private, fails closed, and revokes issued grants."""

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from flamoris_mcp_hub.download_policy import POLICY_NAME, STATE_ENV, download_policy, public_mcp_url
from flamoris_mcp_hub.downloads import DownloadRelay


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/mcp",
        "https://user:pass@example.com/mcp",
        "https://example.com/mcp?q=x",
        "https://example.com/mcp#x",
        "https://example.com/a/../mcp",
        "https://example.com//mcp",
        "https://example.com:0/mcp",
        "https://example.com./mcp",
        "https://example.com/mcp\n",
    ],
)
def test_invalid_public_url(url):
    with pytest.raises(ValueError):
        public_mcp_url(url)


def test_private_policy_and_revocation(tmp_path, monkeypatch):
    monkeypatch.delenv(STATE_ENV, raising=False)
    assert download_policy() is None
    tmp_path.chmod(0o700)
    monkeypatch.setenv(STATE_ENV, str(tmp_path))
    assert download_policy() is None
    path = tmp_path / POLICY_NAME
    path.write_text(json.dumps({"enabled": True, "public_mcp_url": "https://example.com/hub/mcp/"}))
    path.chmod(0o600)
    assert download_policy() == "https://example.com/hub/mcp"
    relay = DownloadRelay("/mcp", None, policy=download_policy)
    relay.refresh()
    assert relay.enabled and relay.public_url == "https://example.com/hub/mcp"
    lease = {"deadline": 12345}
    relay.leases["private"] = lease
    relay.refresh()
    assert relay.leases
    path.chmod(0o644)
    relay.refresh()
    assert not relay.enabled and relay.policy_invalid and not relay.leases
    assert lease["deadline"] == 0
    path.unlink()
    path.symlink_to(tmp_path / "absent")
    relay.refresh()
    assert not relay.enabled and relay.policy_invalid
    path.unlink()
    path.write_text('{"enabled":false,"public_mcp_url":null}')
    path.chmod(0o600)
    assert download_policy() is None
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        download_policy()


def test_policy_rejects_aliases_and_unknown_shapes(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv(STATE_ENV, str(tmp_path))
    path = tmp_path / POLICY_NAME
    for value in [
        {"enabled": 1, "public_mcp_url": "https://example.com/mcp"},
        {"enabled": False, "public_mcp_url": "https://example.com/mcp"},
        {"enabled": True, "public_mcp_url": None},
        {},
        {"extra": 1},
    ]:
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        with pytest.raises((ValueError, TypeError)):
            download_policy()
    os.link(path, tmp_path / "alias")
    with pytest.raises(ValueError):
        download_policy()


def helper():
    spec = importlib.util.spec_from_file_location(
        "activation_helper", Path(__file__).parents[1] / "scripts/configure_downloads.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_helper_requires_existing_persistent_installation(tmp_path):
    module = helper()
    mounts = [
        {
            "Destination": "/app/config/mcps",
            "Source": str(tmp_path / "mcps"),
            "RW": False,
            "Type": "bind",
        }
    ]
    observed = {"state": "/app/catalog-state"}
    with pytest.raises(ValueError, match="persistent"):
        module.mounted_state(tmp_path, mounts, observed)
    mounts.append(
        {
            "Destination": "/app/catalog-state",
            "Source": str(tmp_path / "state"),
            "RW": True,
            "Type": "volume",
        }
    )
    assert module.mounted_state(tmp_path, mounts, observed) == tmp_path / "state"
    mounts[0]["RW"] = True
    with pytest.raises(ValueError, match="installation"):
        module.mounted_state(tmp_path, mounts, observed)
    assert not module.private_directory(SimpleNamespace(st_mode=0o40755, st_uid=10001))
    assert (
        module.NoRedirect().redirect_request(None, None, 302, None, None, "https://other.invalid")
        is None
    )


def test_helper_policy_write_refuses_symlink(tmp_path):
    module = helper()
    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (tmp_path / POLICY_NAME).symlink_to(tmp_path / "outside")
        with pytest.raises(ValueError, match="Unsafe"):
            module.write_policy(directory, {"enabled": False, "public_mcp_url": None})
        assert not (tmp_path / "outside").exists()
    finally:
        os.close(directory)
