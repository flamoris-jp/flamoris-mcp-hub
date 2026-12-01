"""Private, operator-owned download activation and public endpoint binding."""

import json
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

POLICY_NAME = ".file-downloads-policy.json"
STATE_ENV = "FLAMORIS_MCP_HUB_CATALOG_STATE_DIR"
MARKER_HEADER = "X-Flamoris-File-Download-Endpoint"
MARKER = "header-lease-v1"


def public_mcp_url(value):
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or any(ord(c) <= 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("Use the registered public HTTPS MCP URL")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.hostname.isascii()
        or len(parsed.hostname) > 253
        or parsed.hostname.endswith(".")
        or parsed.port == 0
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"/[A-Za-z0-9/_.~-]*", parsed.path or "/")
        or any(p in {".", ".."} for p in parsed.path.split("/"))
        or "//" in parsed.path
    ):
        raise ValueError("Use the registered public HTTPS MCP URL without credentials/query")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def download_policy():
    root = os.environ.get(STATE_ENV, "")
    if not root:
        return None
    if not Path(root).is_absolute():
        raise ValueError("Download policy requires absolute state directory")
    try:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("Unsafe download policy directory")
        try:
            fd = os.open(POLICY_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) not in {0o400, 0o600}
            or info.st_size > 4096
        ):
            raise ValueError("Unsafe download policy")
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            raise ValueError("Oversized download policy")
        value = json.loads(raw)
        if (
            not isinstance(value, dict)
            or set(value) != {"enabled", "public_mcp_url"}
            or type(value["enabled"]) is not bool
        ):
            raise ValueError("Invalid download policy")
        if not value["enabled"]:
            if value["public_mcp_url"] is not None:
                raise ValueError("Invalid disabled policy")
            return None
        return public_mcp_url(value["public_mcp_url"])
    finally:
        os.close(fd)
