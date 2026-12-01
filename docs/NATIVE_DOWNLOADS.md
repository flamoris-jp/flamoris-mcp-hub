# Scoped native downloads — Hub 1.0.7

This implements the download-only slice of
[the MCP file extension](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/main/specification/draft/file-uploads.md),
pinned at blob `0fcf799d51419ff284a8eacaf411d9cca0122243`. It remains experimental.
Native downloads are off by default. After operator activation, runtime HTTP
server discovery advertises the implemented extension with no inline or upload support. A download call must use protocol 2026-07-28 and explicitly
include initial-revision `download: {}` in its per-request client capabilities.
Missing/unknown capability is rejected with -32021 before calling the producer.
A missing declaration is not proof that the host can never support the feature.

## Ownership

Files 0.4.9 owns roots, permissions, source revision/SHA-256, read leases and byte
streaming. `files_download_prepare` has a pinned `header-lease-v1` producer hint.
Hub stores that optional contract as `download_transport`, reviews metadata-only
diffs, compares fresh discovery, and persists/rolls back the hint with the tool.
Legacy serialization omits it entirely, preserving legacy catalog digests.
Reverse WebSocket producers cannot declare this transport. No caller-selected
URL, arbitrary resource fetch, new file store or job authority is introduced.

The producer returns public source metadata/phase and an internal hidden lease.
Hub validates the exact binding, lease shape, UUID and fixed binary path, then
replaces all internal metadata with a native hidden download target. The client
must opt in; internal File credentials never become model or host targets.
The standard target uses `credentials: include`, an operator-verified absolute
`url=<registered-public-MCP-URL>/files-download`,
and a short-lived `X-Files-Download` header. There is no nonce, token, filename or
file ID in the URL. Local fixtures use the equivalent relative path. The normal Hub credential is attached by the host, never put
in target headers and never forwarded upstream. The grant is bound to its actual
authenticated ingress credential digest, including legacy shared credentials;
public arguments/_meta never define a principal. No stronger per-user isolation
is claimed for a shared token. HTTPS/loopback Host/Origin checks are retained.

## Byte path and bounds

Work/client pulls `MCP-address/files-download`; Work needs no public server or
inbound port. An existing proxy must pass this protected GET/HEAD subpath to Hub.
No port, proxy or firewall is automatically changed. MCP addresses with query
strings are not supported by this slice. Stdio is not advertised/supported.

Hub fetches only the configured HTTP Files producer's fixed relative binary path,
using the scoped lease. The producer MCP URL must end in `/mcp`, be HTTPS or
actual loopback HTTP, and contain no userinfo/query/fragment. Environment proxies,
redirects, client cookies/credentials and forwarding headers are not used.
Exact status/size/content encoding/type/ETag/source hash headers are checked before
client response headers. Whole responses are SHA-256 checked. The last block is
held until EOF/size/hash checks pass, so a failed transfer cannot complete its
advertised byte count. Ranges require the bound If-Match and one explicit range;
clients still verify their reconstructed whole-file hash. Content is octet-stream,
no-store/nosniff, with a fixed safe HTTP filename; native names remain untrusted.

Bounds: 1 GiB/file, 1 MiB blocks, four concurrent reads, 128 live grants and grant
preparations/minute, 300 seconds maximum lifetime (conservatively earlier than the
producer deadline), 2x size byte reservation and 2048 requests/grant. Reservations
remain spent after failed/uncertain reads. Cancellation closes upstream resources
under a shield and releases admission. Clear/restart revokes grants. No transfer
or tool call is replayed automatically. There is no large inline fallback.

Diagnostics/logging redact private transport operations; CLI access logging is
disabled. Proxies must not log credentials/private headers. The fixed target URL
contains no per-transfer secret. `hub.upstreams.list` reports only the caller's
live-grant delivery counts/bytes and full-hash-verified response counts; this is
short-lived transport observation, not a durable file/job completion authority.
It does not prove that ChatGPT saved a usable Work artifact.

## Rollout and evidence

Install Hub 1.0.7 first, then Files 0.4.9. Native downloads stay disabled until
an operator runs `scripts/configure_downloads.py --app-root <canonical-Hub-root>`
with sudo on the Hub host. It prompts for the exact registered public HTTPS MCP
URL, or accepts `--public-mcp-url`. Never provide a service token. It verifies
version 1.0.7, the install's read-only mcps mount, and an existing private UID10001
persistent writable catalog-state mount. It does not change mounts/environment,
proxy rules, ports, firewall, or credentials, and does not restart Hub.

Before enabling, a credential-free TLS-verified request (no proxy/redirect) must
reach the fixed protected endpoint and return 401 with the app marker. The
operator must own/review the public route: the public marker is routing evidence,
not authentication or proof of a trusted remote identity. Targets with
`credentials: include` must stay on this same MCP application, never another
application behind a shared proxy. If nginx only forwards the exact MCP path,
configure its GET/HEAD subpath separately before rerunning the helper. Work is
never exposed. The helper fails if the existing persistent state is unavailable.

The helper atomically writes `.file-downloads-policy.json` (UID10001, mode0600)
inside `FLAMORIS_MCP_HUB_CATALOG_STATE_DIR`, then checks the loaded enabled marker.
Hub checks ownership, private directory, no-follow regular single-link file,
size/shape and URL. Missing/unsafe policy disables only native downloads and its
advertisement. Policy changes/revocation invalidate active grants; chunks recheck
it. `--disable` writes a disabled policy without requiring a public URL. The
catalog manager ignores this reserved hidden filename. No automatic activation
is inferred from a client capability or model argument.

Review/apply the single new producer tool and hint, and refresh ChatGPT discovery. Verify the client opts in, requests the
subpath and receives an actual file reference/Work artifact before claiming host
success. Then verify original/50MiB/250MiB hashes and a user-download/iPad flow.
If the host does not opt in or the public subpath fails, report that boundary.
Do not fake capabilities or turn a remote path into a host-owned file ID.

Mandatory tests use an independent official-SDK producer and actual authenticated
MCP/HTTP relay: 50MiB bytes, hashes, ranges, other-credential refusal, corruption,
redirects/encoding/length, quotas/revocation, no-capability/no-upstream-call,
contract persistence/rollback and secret-free public results. Optional local
`FILES_TEST_SOURCE_ROOT` integration uses a separately installed real Files
checkout in a subprocess; 50MiB and 250MiB complete hashes matched. These tests
are not real ChatGPT native-download or public-proxy acceptance.

Rollback restores the previous Hub catalog before downgrading producer/Hub;
old Hub rejects the new hint. Existing files/ingress policies/settings stay under
their existing owners. Native grants are ephemeral and die on restart.

## Retained Docker bridge: inspect before activation

The retained DECOPON producer is HTTP host-loopback behind Docker bridge. Files
correctly refuses that binary hop: NAT does not preserve an actual loopback peer.
Keep native downloads disabled until this producer route and the public Hub
subpath are reviewed. Do not relax secure transport or automatically trust
forwarded headers. A reviewed HTTPS producer route/trusted scheme-forwarding
configuration, or a genuine loopback deployment, is needed.

`scripts/diagnose_download_routes.py` runs read-only Docker/nginx inspection as
root on the host. It emits only network/publication/trusted-peer fields and
relevant static MCP/Files proxy routes; unrelated environment, tokens, custom
authorization values, URL credentials/query/fragments and certificate keys are
omitted. It changes no configuration and does not restart services. Use this
evidence to prepare the exact deployment change before running activation.
