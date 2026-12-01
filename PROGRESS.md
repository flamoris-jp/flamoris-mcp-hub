# Host file-parameter forwarding — 2026-12-01 (1.0.5 source)

Preserve and pin optional `openai/fileParams` using explicit typed catalog metadata.
Validate complete host file schemas, review metadata-only changes, preserve old
catalog digests and retain managed apply/rollback. URL-bearing arguments/results
stay opaque; private validation/SDK diagnostics are sanitized. No binary relay,
file state or experimental file-extension negotiation is added.

Local validation: 234 tests passed plus Ruff formatting/lint. Includes actual MCP
HTTP discovery/forwarding, mismatch and managed metadata persistence/rollback.
CI adds retained 1.0.4 alongside 1.0.3 Updater installation checks on both
architectures. Actual ChatGPT file injection and production activation remain
separate from this source/transport acceptance. See docs/FILE_PARAMETERS.md.

# Explicit tool catalog management — 2026-12-01 (Hub #66)

Review follow-up: redact SDK/HTTP discovery records (including parse tracebacks and
cleanup) within the discovery task context, preserving concurrent unrelated logs.
Treat unchanged applies as no-ops, retaining the useful previous generation,
revision, saved bytes and desktop connection. Regression coverage includes real
malformed JSON/SSE responses, overlapping/cancelled logging scopes and rollback
after an unchanged reapply and restart.

Adds opt-in `hub.catalog.check/apply/rollback` with fresh bounded HTTP discovery,
reviewable schema/annotation diffs, authenticated full edit desktop observations,
short-lived fenced candidates, private atomic tool-only snapshots and one previous
generation. Runtime activation preserves deployment settings and unrelated sessions;
busy routes reject updates, desktop changes require reconnect, and external clients
must separately refresh discovery. Startup stays offline and exact forwarding parity,
authorization/provenance, maintenance admission and no-replay remain in force.

Source validation covers persistence/rollback/restart, malformed/offline discovery,
readOnly desktop rejection, superseded candidates, in-flight refusal and write faults.
Local full suite: **225 passed**, including actual authenticated MCP HTTP discovery,
live tool activation and forwarding. Ruff lint/format, diff whitespace checks and
wheel build pass. These results do not certify a live FLAMORIS deployment.
See [operator setup and limits](docs/CATALOG_UPDATES.md). Compose supplies an opt-in
state volume; the published Updater recipe/release is unchanged. Publication, merge,
live deployment and actual ChatGPT discovery acceptance remain separate.

# Reference catalog alignment — 2026-10-13

Adds the IPAdapter model kind and reviewed reference-profile description to the inactive Generation example and schema fixture. Preserves current individual-client configuration and 25-tool routing. Live operator catalog refresh remains separate from source CI.

# Repository-owned distribution preparation — 2026-10-11

The operator explicitly requested preparing this repository for individual Updater installation. Release 1.0.1 adds an app-owned installer definition, per-platform packaging, direct Release URLs and typed/profile validation. No centralized app distribution, live deployment, DB/data/credential change or provider invocation is performed. CI/publication and actual-host acceptance will be reported separately. This is a new-install recipe; no unverified compatibility edge is declared.

---

# Progress

## Updater adoption — 2026-10-08

Entry release target: **1.0.0**. Independent mTLS Owner and durable admission
source are implemented; source review/fixes and CI integration are complete.
PR [#41](https://github.com/flamoris-jp/flamoris-mcp-hub/pull/41) is prepared for human
review. Release publication and real-host adoption remain pending.

## Verification

Local full suite: **160 passed**. All seven application wheel-from-sdist builds and
declared Owner entrypoint/module checks passed. The operator made Updater public,
resolving the initial SDK download 404. That adoption checkpoint used SDK source
pinned to
`d9f010a92ff6e8a1e7a3b7fad8817850bdfb72cd` (Updater PR #6).

[CI run 37766172019](https://github.com/flamoris-jp/flamoris-mcp-hub/actions/runs/37766172019):
160 passed; lint/format succeeded. Owner validation loads the local catalogue without connecting to upstream providers; forwarding uses durable admission.
These results precede this progress-only commit; package/source dependency pins
are unchanged. Cross-repository findings and exact evidence are recorded in
Updater [ADOPTION_REVIEW.md](https://github.com/flamoris-jp/flamoris-updater/blob/feat/application-entry-v1/docs/ADOPTION_REVIEW.md).

## Operational boundary

The entry path preserves already current application schemas and retained data;
unsupported schemas/resources and unknown outcomes remain blocked. No data/schema
initialization, private profile/trust provisioning, release publication, live
provider call, real-host update, enrollment or automatic merge occurred. Native
deployment overlays and matched dependencies remain deployment-owned.
See [Updater contract](docs/UPDATER.md).

## Pre-deployment dependency refresh

The SDK pin now targets merged Updater correction
`797d6f4e7bd4089e7c162fa50c10a0afae68370a`. Review and CI at this exact
revision are pending. No runtime, trust, release, data or host state was changed.

## 1.0.6 download capability observation

Add request-scoped safe client flags to the status result. This is not a file
download adapter or successful Files-to-Work transfer. Actual host observation
and all reverse-transfer acceptance are independent gates.

## 1.0.7 scoped download adapter

Implements the pinned download-only native gateway and fixed authenticated target
path. Synthetic actual HTTP and locally paired real Files/Hub 50MiB/250MiB hashes
passed. Public subpath, ChatGPT opt-in/Work artifact and iPad remain separate gates.
