"""Scoped, credential-bound streaming relay for a pinned Files producer.

No file store or application receipts: Files remains the read/revision authority.
"""

import base64
import hashlib
import hmac
import re
import secrets
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import anyio
import httpx2
from mcp.server.transport_security import TransportSecurityMiddleware
from mcp.shared.exceptions import MCPError
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse

from .auth import CREDENTIAL_SCOPE_KEY
from .catalog_check import _private_discovery_logs
from .client_transport import CLIENT_CAPABILITIES, FILES
from .download_contract import KEY

BLOCK = 1024**2
MAX_SIZE = 1024**3
MAX_LEASES = 128
MAX_REQUESTS = 2048
SPEC_BLOB = "0fcf799d51419ff284a8eacaf411d9cca0122243"


def supports_download(ctx):
    meta = getattr(ctx, "meta", None)
    if not isinstance(meta, dict) or getattr(ctx, "protocol_version", None) != "2026-07-28":
        return False
    caps = meta.get(CLIENT_CAPABILITIES)
    extensions = caps.get("extensions") if isinstance(caps, dict) else None
    settings = extensions.get(FILES) if isinstance(extensions, dict) else None
    return (
        isinstance(settings, dict)
        and "revision" not in settings
        and isinstance(settings.get("download"), dict)
    )


def require_download(ctx):
    if not supports_download(ctx):
        raise MCPError(
            -32021,
            "File download capability required",
            {"requiredCapabilities": {"extensions": {FILES: {"download": {}}}}},
        )


def producer_url(config, identity):
    parsed = urlsplit(str(config.url))
    if (
        parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.scheme not in {"https", "http"}
        or (parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"})
        or not parsed.path.rstrip("/").endswith("/mcp")
    ):
        raise ValueError("Unsupported producer endpoint")
    path = parsed.path.rstrip("/")[:-4] + "/api/v1/binary/" + identity
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


class DownloadRelay:
    def __init__(self, mcp_path, security, *, clock=time.monotonic, policy=None):
        self.path = mcp_path.rstrip("/") + "/files-download"
        self.security = security
        self.clock = clock
        self.leases = {}
        self.issued = []
        self.active = 0
        self.app = None
        self.policy = policy
        self.enabled = policy is None
        self.public_url = None
        self.policy_invalid = False

    def refresh(self):
        if self.policy is None:
            return
        try:
            value = self.policy()
            invalid = False
        except (OSError, ValueError, TypeError):
            value, invalid = None, True
        if value != self.public_url or (value is not None) != self.enabled:
            self.clear()
        self.public_url = value
        self.enabled = value is not None
        self.policy_invalid = invalid

    def clear(self):
        for lease in self.leases.values():
            lease["deadline"] = 0
        self.leases.clear()
        self.issued.clear()

    def status(self, ctx):
        owner = (
            ctx.request.scope.get(CREDENTIAL_SCOPE_KEY)
            if getattr(ctx, "request", None) is not None
            else None
        )
        leases = [
            lease
            for lease in self.leases.values()
            if isinstance(owner, bytes)
            and hmac.compare_digest(owner, lease["owner"])
            and lease["deadline"] > self.clock()
        ]
        return {
            "live_leases": len(leases),
            "active_transfers": sum(lease["active"] for lease in leases),
            "completed_transfers": sum(lease["completed"] for lease in leases),
            "delivered_bytes": sum(lease["delivered_bytes"] for lease in leases),
            "full_hash_verified_transfers": sum(lease["verified"] for lease in leases),
        }

    def wrap(self, app):
        self.app = app
        return self

    def issue(self, ctx, config, result, started, wall_started):
        """Consume ONLY the configured producer's reviewed internal lease shape."""
        self.refresh()
        if not self.enabled:
            raise ValueError("Native downloads disabled")
        require_download(ctx)
        owner = ctx.request.scope.get(CREDENTIAL_SCOPE_KEY) if ctx.request is not None else None
        if not isinstance(owner, bytes) or len(owner) != 32:
            raise ValueError("Authenticated ingress required")
        meta = result.meta
        lease = meta.get(KEY) if isinstance(meta, dict) else None
        if (
            not isinstance(lease, dict)
            or set(lease)
            != {
                "transfer_id",
                "direction",
                "file",
                "expires_in_seconds",
                "chunk_bytes",
                "_transport",
            }
            or lease["direction"] != "download"
            or type(lease["chunk_bytes"]) is not int
            or not 1 <= lease["chunk_bytes"] <= MAX_SIZE
        ):
            raise ValueError("Invalid producer lease")
        identity = lease["transfer_id"]
        if not isinstance(identity, str) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", identity
        ):
            raise ValueError("Invalid producer lease")
        transport = lease["_transport"]
        if (
            not isinstance(transport, dict)
            or set(transport) != {"path", "authorization"}
            or transport["path"] != "/api/v1/binary/" + identity
        ):
            raise ValueError("Invalid producer transport")
        authorization = transport["authorization"]
        if not isinstance(authorization, str) or not re.fullmatch(
            r"FilesTransfer [A-Za-z0-9_-]{43}", authorization
        ):
            raise ValueError("Invalid producer transport")
        source = lease["file"]
        if not isinstance(source, dict) or set(source) != {
            "root_id",
            "path",
            "size_bytes",
            "sha256",
            "revision",
        }:
            raise ValueError("Invalid source binding")
        count = source["size_bytes"]
        if type(count) is not int or not 0 <= count <= MAX_SIZE:
            raise ValueError("Invalid source size")
        if any(
            not isinstance(source[k], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", source[k])
            for k in ["sha256", "revision"]
        ):
            raise ValueError("Invalid source digest")
        if not isinstance(source["root_id"], str) or not re.fullmatch(
            r"[a-z][a-z0-9_-]{0,47}", source["root_id"]
        ):
            raise ValueError("Invalid source root")
        if not isinstance(source["path"], str) or not 1 <= len(source["path"]) <= 1024:
            raise ValueError("Invalid source path")
        if result.structured_content != {"file": source, "phase": "prepared"}:
            raise ValueError("Producer result does not match lease")
        ttl = lease["expires_in_seconds"]
        now = self.clock()
        if type(ttl) is not int or not 1 <= ttl <= 300 or now >= started + ttl:
            raise ValueError("Expired producer lease")
        self.leases = {k: v for k, v in self.leases.items() if v["deadline"] > now}
        self.issued = [t for t in self.issued if t > now - 60]
        if len(self.leases) >= MAX_LEASES or len(self.issued) >= MAX_LEASES:
            raise ValueError("Download capacity exhausted")
        url = producer_url(config, identity)
        opaque = secrets.token_hex(24)
        self.leases[opaque] = dict(
            owner=owner,
            url=url,
            authorization=authorization,
            source=dict(source),
            deadline=started + ttl,
            requests=0,
            reserved_bytes=0,
            active=0,
            completed=0,
            delivered_bytes=0,
            verified=0,
        )
        self.issued.append(now)
        name = (
            re.sub(r"[^A-Za-z0-9._-]", "_", source["path"].rsplit("/", 1)[-1]).lstrip(".")[:240]
            or "download.bin"
        )
        target = dict(
            name=name,
            mimeType="application/octet-stream",
            size=count,
            digest={
                "algorithm": "sha-256",
                "value": base64.urlsafe_b64encode(bytes.fromhex(source["sha256"][7:]))
                .decode()
                .rstrip("="),
            },
            **(
                {"url": self.public_url + "/files-download"}
                if self.public_url
                else {"path": "/files-download"}
            ),
            credentials="include",
            headers={"If-Match": '"' + source["sha256"] + '"', "X-Files-Download": opaque},
            expiresAt=datetime.fromtimestamp(wall_started + ttl, UTC)
            .isoformat()
            .replace("+00:00", "Z"),
        )
        return result.model_copy(update={"meta": {FILES: {"downloads": [target]}}})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "") != self.path:
            return await self.app(scope, receive, send)
        with _private_discovery_logs("File download diagnostic redacted"):
            return await self.serve(scope, receive, send)

    async def serve(self, scope, receive, send):
        async def reject(status):
            await JSONResponse(
                {"error": "download_unavailable"},
                status_code=status,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)

        self.refresh()
        if not self.enabled:
            return await reject(409)
        request = Request(scope)
        rejected = await TransportSecurityMiddleware(self.security).validate_request(
            request, is_post=False
        )
        if rejected is not None:
            return await rejected(scope, receive, send)
        values = [
            value for name, value in scope.get("headers", []) if name.lower() == b"x-files-download"
        ]
        opaque = values[0].decode("ascii", errors="replace") if len(values) == 1 else ""
        if (
            scope["method"] not in {"GET", "HEAD"}
            or scope.get("query_string")
            or request.headers.get("transfer-encoding")
            or request.headers.get("content-length", "0") != "0"
        ):
            return await reject(400)
        if not re.fullmatch(r"[0-9a-f]{48}", opaque):
            return await reject(404)
        lease = self.leases.get(opaque)
        owner = scope.get(CREDENTIAL_SCOPE_KEY)
        if (
            lease is None
            or lease["deadline"] <= self.clock()
            or not isinstance(owner, bytes)
            or not hmac.compare_digest(owner, lease["owner"])
        ):
            return await reject(403)
        source = lease["source"]
        tag = '"' + source["sha256"] + '"'
        size = source["size_bytes"]
        start, end = 0, size - 1
        ranged = request.headers.get("range")
        if request.headers.get("if-match") not in {None, tag} or request.headers.get("if-range"):
            return await reject(409)
        if ranged:
            match = re.fullmatch(r"bytes=([0-9]{1,10})-([0-9]{1,10})?", ranged)
            if not match or request.headers.get("if-match") != tag:
                return await reject(416)
            start, end = int(match[1]), int(match[2]) if match[2] else size - 1
            if not 0 <= start <= end < size:
                return await reject(416)
        length = max(0, end - start + 1)
        reserved = 0 if scope["method"] == "HEAD" else length
        if (
            self.active >= 4
            or lease["requests"] >= MAX_REQUESTS
            or lease["reserved_bytes"] + reserved > 2 * max(size, 1)
        ):
            return await reject(429)
        lease["requests"] += 1
        lease["reserved_bytes"] += reserved
        self.active += 1
        lease["active"] += 1
        client = httpx2.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=httpx2.Timeout(30.0, read=30.0)
        )
        response = None
        try:
            headers = {
                "Authorization": lease["authorization"],
                "Accept-Encoding": "identity",
                "If-Match": tag,
            }
            if ranged:
                headers["Range"] = ranged
            response = await client.send(
                client.build_request(scope["method"], lease["url"], headers=headers), stream=True
            )
            if (
                response.status_code != (206 if ranged else 200)
                or response.headers.get("content-length") != str(length)
                or response.headers.get("content-encoding", "identity").lower() != "identity"
                or response.headers.get("content-type") != "application/octet-stream"
                or "transfer-encoding" in response.headers
                or response.headers.get("etag") != tag
                or response.headers.get("x-files-sha256") != source["sha256"]
                or (
                    ranged
                    and response.headers.get("content-range") != f"bytes {start}-{end}/{size}"
                )
            ):
                return await reject(409)
            outgoing = {
                "Content-Length": str(length),
                "Content-Type": "application/octet-stream",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="download.bin"',
                "Accept-Ranges": "bytes",
                "ETag": tag,
            }
            if ranged:
                outgoing["Content-Range"] = f"bytes {start}-{end}/{size}"
            if scope["method"] == "HEAD":
                from starlette.responses import Response

                return await Response(headers=outgoing, status_code=206 if ranged else 200)(
                    scope, receive, send
                )

            activity = {"complete": False}

            async def chunks():
                total = 0
                hasher = hashlib.sha256()
                pending = None
                try:
                    async for block in response.aiter_raw(BLOCK):
                        self.refresh()
                        if lease["deadline"] <= self.clock():
                            raise ValueError()
                        total += len(block)
                        if total > length:
                            raise ValueError()
                        hasher.update(block)
                        if pending is not None:
                            yield pending
                        pending = block
                    if total != length or lease["deadline"] <= self.clock():
                        raise ValueError()
                    if not ranged and "sha256:" + hasher.hexdigest() != source["sha256"]:
                        raise ValueError()
                    # Hold the last block until size/hash/EOF checks pass, so an
                    # invalid transfer cannot complete its advertised length.
                    if pending is not None:
                        yield pending
                    activity["complete"] = True
                except Exception:
                    raise RuntimeError("download_stream_failed") from None

            await StreamingResponse(chunks(), headers=outgoing, status_code=206 if ranged else 200)(
                scope, receive, send
            )
            if activity["complete"]:
                lease["completed"] += 1
                lease["delivered_bytes"] += length
                if not ranged:
                    lease["verified"] += 1
        except httpx2.HTTPError:
            return await reject(409)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    if response is not None:
                        await response.aclose()
                finally:
                    try:
                        await client.aclose()
                    finally:
                        self.active -= 1
                        lease["active"] -= 1
