# FLAMORIS MCP Hub 1.0.8

Align the managed MP4 upload catalog with Generation 1.5.0. Existing 25 Generation tools and routing authority remain unchanged. Retained deployed catalog requires explicit refresh.

# FLAMORIS MCP Hub 1.0.7

Native download activation defaults off; the operator helper verifies the existing public route and private persistent state without restarting Hub. Work needs no public listener.

Add the scoped download-only MCP file adapter, paired with Files 0.4.9. Pins the
producer hint and fresh contracts; replaces internal leases with hidden native
fixed-path/header targets bound to the real ingress credential. No bytes/target
secrets enter public tool content. No caller bearer reaches the producer.

Includes bounded, hash/size checked streaming, range/expiry/quota/credential checks,
last-block integrity holdback, private diagnostics and scoped delivery observations.
No Work inbound listener, port/proxy changes, arbitrary URL relay, file store or
large-inline fallback. The existing HTTPS MCP subpath must be reachable and the
client must negotiate the experimental extension. Actual host acceptance remains
a separate gate. See docs/NATIVE_DOWNLOADS.md and Issue #71.

Compatible from 1.0.3/1.0.4/1.0.5/1.0.6. Apply the new producer catalog only after
matched installation; roll that catalog back before downgrading Hub.

# FLAMORIS MCP Hub 1.0.6

Add request-scoped `client_transport` observations to the existing status result.
Only bounded flags/protocol date are exposed; raw metadata and transport secrets
are never returned. No descriptor/input change, fetching, download adapter or
file-extension advertisement. Files-to-Work acceptance remains pending.

Updater compatible from 1.0.3/1.0.4/1.0.5; retained settings and catalogs stay under
the existing update authority. See docs/DOWNLOAD_BOUNDARY.md.

# FLAMORIS MCP Hub 1.0.5

Preserve/pin host file-parameter metadata through static discovery, lazy contract
checks and explicit catalog update/rollback. Validate the complete file-object
schema, sanitize private validation/transport diagnostics and keep legacy catalog
serialization stable. No file fetching, upload state, credential forwarding or
new Hub tool is introduced. Matched producer/tool scan and live Work acceptance
are separate. Updater compatibility covers 1.0.3 and 1.0.4 with retained profiles.

## Previous: 1.0.4

# FLAMORIS MCP Hub 1.0.4

Adds opt-in catalog check, reviewable diff, live apply and one-generation rollback
for configured HTTP and desktop MCP routes. Source YAML connection settings stay
read-only. Discovery logs redact response payloads/tracebacks, and unchanged
applies preserve rollback history, revision and live connections.

Catalog administration remains disabled until a private persistent state directory
is explicitly configured. Existing Updater deployments preserve their current
mount/network/port/environment bindings and therefore need separate operator
provisioning for this additional writable state mount. Updating the binary alone
does not enable catalog administration or refresh ChatGPT's client-side discovery.

Updater compatibility is declared from 1.0.3 and exercised against the published
predecessor on both architectures. Existing configuration, catalogs, credentials
and unrelated application data are retained. Previous immutable releases are not
replaced. Source validation and release publication do not certify live rollout.

## Previous release notes

# FLAMORIS MCP Hub 1.0.3

Accept 16 MiB MCP request envelopes and use standard JSON responses for tool
calls, enabling existing Files methods to carry 10 MiB binary blocks without a
small SSE event limit. Preserve opaque result forwarding, authentication,
Host/Origin checks, lazy connections, no replay after uncertain mutations and
independent desktop WebSocket bounds. No MCP tool is added or removed.

Deploy alongside Files 0.4.3, its exact refreshed binary schemas and sufficient
proxy request/response limits. Live Work/plugin acceptance is a separate pending
roundtrip, not implied by this release.

Updater compatibility is declared only from 1.0.2. CI performs an actual upgrade
from the published predecessor and checks retained runtime environment, catalog
directory and runtime bindings.

## Previous release notes

# flamoris-mcp-hub v1.0.2

このリポジトリ自身のUpdater配布物とカタログを公開するパッチ版です。amd64/arm64向け配布物はカタログから個別取得できます。初回設定、GPU/モデル動作、実機への導入は別の作業です。既存の集中配布は上書きしません。詳しくはdocs/UPDATER.mdを参照してください。

Docker images now declare the application/version labels required by the Updater installer. Fresh-install recipes remain owned by this repository.
