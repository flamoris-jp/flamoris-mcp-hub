"""Root-only, credential-free activation of the installed Hub download route.

Uses only an existing private, persistent catalog-state mount. Does not change
containers, environment, proxy configuration, ports, or authentication.
"""

import argparse
import fcntl
import json
import os
import secrets
import stat
import subprocess
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

NAME = ".file-downloads-policy.json"
MARKER = "header-lease-v1"


def docker(*arguments):
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, check=False, timeout=20
    )
    if result.returncode:
        raise ValueError("Installed Hub inspection failed")
    return result.stdout


def private_directory(info):
    return stat.S_ISDIR(info.st_mode) and info.st_uid == 10001 and not info.st_mode & 0o077


def mounted_state(root, mounts, observed):
    """Verify the declared Hub and actual persistent state refer to this install."""
    config = [m for m in mounts if m["Destination"] == "/app/config/mcps"]
    if len(config) != 1 or config[0]["RW"] or Path(config[0]["Source"]).resolve() != root / "mcps":
        raise ValueError("Container does not belong to the specified Hub installation")
    state = PurePosixPath(observed["state"])
    if not state.is_absolute() or ".." in state.parts:
        raise ValueError("No private catalog state is configured")
    candidates = [
        m
        for m in mounts
        if m["RW"]
        and m["Type"] in {"bind", "volume"}
        and state.is_relative_to(PurePosixPath(m["Destination"]))
    ]
    if not candidates:
        raise ValueError("Hub catalog state must already have a persistent writable mount")
    mount = max(candidates, key=lambda m: len(PurePosixPath(m["Destination"]).parts))
    base = Path(mount["Source"])
    path = base / str(state.relative_to(PurePosixPath(mount["Destination"])))
    if path.resolve() != path.absolute():
        raise ValueError("Symlinked state is not accepted")
    return path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


def probe(url, *, expected=None):
    # No service credential, cookies, environment proxy, or redirect following.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(url + "/files-download", method="GET")
    try:
        response = opener.open(request, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        if (
            response.code != 401
            or response.headers.get("X-Flamoris-File-Download-Endpoint") != MARKER
        ):
            raise ValueError(
                "Public download subpath did not reach the installed authenticated Hub"
            )
        if (
            expected is not None
            and response.headers.get("X-Flamoris-File-Downloads-Enabled") != expected
        ):
            raise ValueError("Hub has not loaded the requested policy; inspect the installed route")


def write_policy(directory, value):
    try:
        previous = os.stat(NAME, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        previous = None
    if previous is not None and (
        not stat.S_ISREG(previous.st_mode)
        or previous.st_nlink != 1
        or previous.st_uid != 10001
        or stat.S_IMODE(previous.st_mode) not in {0o400, 0o600}
    ):
        raise ValueError("Unsafe existing download policy")
    temporary = ".file-downloads-" + secrets.token_hex(16)
    fd = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write((json.dumps(value, sort_keys=True) + "\n").encode())
            stream.flush()
            os.fchown(stream.fileno(), 10001, 10001)
            os.fsync(stream.fileno())
        os.replace(temporary, NAME, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def configure(args):
    if os.geteuid() != 0:
        raise ValueError("Run this installed-Hub configuration helper with sudo")
    root = Path(args.app_root)
    if not root.is_absolute() or root.resolve() != root or not (root / "mcps").is_dir():
        raise ValueError("Use the canonical existing Hub application root")
    url = None if args.disable else args.public_mcp_url
    if not args.disable and not url:
        url = input("Registered public HTTPS Hub MCP URL: ").strip()
    # Run only this application's validator and inspect nonsecret state metadata.
    code = """import json,os,stat
from pathlib import Path
from importlib.metadata import version
from flamoris_mcp_hub.download_policy import public_mcp_url, STATE_ENV
import sys
p=Path(os.environ.get(STATE_ENV, ""))
assert p.is_absolute()
s=p.stat()
assert stat.S_ISDIR(s.st_mode) and s.st_uid==os.geteuid()==10001 and not s.st_mode&0o077
assert version("flamoris-mcp-hub")=="1.0.7"
url=public_mcp_url(sys.argv[1]) if sys.argv[1] else None
print(json.dumps(dict(state=str(p),inode=s.st_ino,device=s.st_dev,url=url)))
"""
    observed = json.loads(docker("exec", args.hub_container, "python", "-c", code, url or ""))
    url = observed["url"]
    mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", args.hub_container))
    path = mounted_state(root, mounts, observed)
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if not private_directory(info) or (info.st_dev, info.st_ino) != (
            observed["device"],
            observed["inode"],
        ):
            raise ValueError("Host state does not match the private installed Hub directory")
        lock = os.open(
            ".file-downloads.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=directory,
        )
        try:
            lock_info = os.fstat(lock)
            if (
                not stat.S_ISREG(lock_info.st_mode)
                or lock_info.st_nlink != 1
                or lock_info.st_uid != 0
                or stat.S_IMODE(lock_info.st_mode) != 0o600
            ):
                raise ValueError("Unsafe activation lock")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if url:
                probe(url)
            write_policy(directory, {"enabled": not args.disable, "public_mcp_url": url})
            if url:
                probe(url, expected="true")
        finally:
            os.close(lock)
    finally:
        os.close(directory)
    return {"file_downloads_enabled": not args.disable, "restart": "not_required"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root", required=True)
    parser.add_argument("--hub-container", default="flamoris-mcp-hub")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--public-mcp-url")
    group.add_argument("--disable", action="store_true")
    args = parser.parse_args()
    try:
        result = configure(args)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired, urllib.error.URLError):
        parser.exit(
            1,
            "Download activation failed; verify the installed private state and public Hub route. "
            "No credential was requested.\n",
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
