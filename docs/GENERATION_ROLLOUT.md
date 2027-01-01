# Generation / Hub paired rollout acceptance

The Generation 2.12.0 catalog has 30 tools. `assets.exchange_dropbox` is an
opt-in, signed, pinned-asset handoff to the owning Files service. Hub forwards
metadata once; it never streams original bytes for this tool, starts its own
exchange, stores credentials or acknowledges receipt. Verify the upstream
configuration and existing Files job after a lost reply; resume only with the
same UUID and digest. [Generation exchange contract](https://github.com/flamoris-jp/flamoris-generation-mcp/blob/main/docs/FILES_EXCHANGE.md).

Generation 2.7.0 introduced the 29-tool profile. Update the upstream first and
refresh the static catalog in the same window. The new inputs.import_files
requires signed provenance plus explicit upstream Files grants. Only metadata
and input IDs cross the Hub. Keep Files service credentials on Generation.
For interrupted imports, check the result before explicitly resuming with
the original private batch ID and ordered manifest. Do not submit a partial set.
See [direct Files import](https://github.com/flamoris-jp/flamoris-generation-mcp/blob/main/docs/LORA_TRAINING.md#direct-files-import-270).

The existing loras.list and loras.register tools retain their own grants.
Use signed provenance and separate Controller grants for these operations.
Keep automatic retries disabled. After an uncertain publication check the
receipt and catalog before retrying the same name and digest.
Old `workflows.register/verify`, custom qualification
and every Image v3 tool remain retired. Built-in/native recipes, jobs, assets
and bounded inputs remain. See [COMFY_REGISTRATION.md](COMFY_REGISTRATION.md). Updating the tracked underscore template does not update the
deployment-local `generation.yaml` or the running Hub process.

`inputs.upload.begin/write/finish` retain exact private UUID, PNG/JPEG/WebP MIME,
8 MiB declaration, 256 KiB chunk and SHA-256 schemas. Generation owns uploads,
decoding, expiry, storage and provider leases. Hub forwards opaque external
arguments/results once and keeps no upload or product-user ownership state.
Signed calls retain the 256 KiB canonical-envelope bound; a 128 KiB raw chunk fits
with base64 and signed context. Studio uses non-MCP contracts for Intelligence and Agent. Its Generation gateway
uses authenticated Controller HTTP and independently authorizes its
users; external client provenance is not Studio authorization.

Controller now owns generation jobs, inputs and assets. Generation MCP hosts
one shared Controller for external MCP and internal HTTP callers. The new tools
use the existing generation namespace; Hub keeps no generation authority.
Live activation has not been performed. Reference execution requires the existing
shared `COMFYUI_INPUT_ROOT` and a matched schema-7-capable pair. Provider availability and actual inference
acceptance remain separate from catalog parity.

## Record the pair before changing it

Use the deployment's private operations records to capture the actually deployed
Generation and Hub revisions and the mounted runtime
catalog. Save the current `config/mcps/generation.yaml` outside the checkout in the
deployment's private backup directory. Retain the existing JobStore and asset
volumes. A rollback target must include JobStore uncertain-submit hardening;
rolling back to code that releases an ambiguous submission's reservation is not a
safe recovery plan.

Use `_generation.example.yaml` from the same 30-tool contract as the deployed
Generation revision. An older 23-tool runtime catalog fails whole-catalog parity
against this export; do not bypass that refusal. Remove the retired tools from the deployment-local catalog
rather than retaining the old v3 profile. Update the two services in one maintenance
window and admit no new generation work while the pair is being changed.

## Refresh the runtime catalog without replacing deployment settings

From the Hub checkout, after backing up the runtime file, replace only its tool
definitions. This preserves the URL, credential environment references, namespace,
enabled flag and any external provenance configuration:

```sh
python - <<'PY'
from pathlib import Path
import yaml

runtime_path = Path("config/mcps/generation.yaml")
template_path = Path("config/mcps/_generation.example.yaml")
runtime = yaml.safe_load(runtime_path.read_text())
template = yaml.safe_load(template_path.read_text())
if runtime["id"] != template["id"] or runtime["namespace"] != template["namespace"]:
    raise SystemExit("Review the deployment route identity before updating")
runtime["tools"] = template["tools"]
runtime_path.write_text(yaml.safe_dump(runtime, sort_keys=False))
PY
```

Deploy the reviewed Generation revision and Hub revision using their existing
deployment procedures. Restart the Hub after refreshing its mounted YAML. For
the supplied Compose deployment, that command is `docker compose restart
mcp-hub`. Changes to Compose environment values or the container image require
the documented recreation/build procedure instead. Hub startup remains offline;
it never constructs ComfyWorkFlow JSON, activates a runtime or runs inference.

HTTP forwarding now compares the reviewed tool annotations as well
as input schemas before dispatch. Missing annotation hints use the same MCP
conservative defaults as legacy catalogs; changed/invalid annotations block calls
until the reviewed catalog matches again. Refresh other deployment-local HTTP
catalogs from the matching upstream export when upgrading this Hub revision. The
GPU Node Manager template now includes its exported `idempotentHint` on activate
and stop. For read-only observations, its omitted `destructiveHint` conservatively
defaults to true; MCP ignores that hint when `readOnlyHint` is true.

## Obtain a fresh pair receipt

Run this explicit read-only check from the deployed Hub image. Set the endpoint
variable to the deployment's Hub MCP endpoint before running it. The mounted
`.env` supplies the existing Hub token and any referenced upstream credentials;
the checker does not print them:

```sh
docker compose exec -T mcp-hub python -m flamoris_mcp_hub.catalog_check \
  /app/config/mcps/generation.yaml \
  --env-file /app/.env \
  --hub-url "$FLAMORIS_HUB_MCP_URL" > generation-hub-catalog-receipt.json
```

The check opens a new MCP session to Generation and a separate new session to
Hub, initializes them, and requests `tools/list` once from each. It makes no
`tools/call`, verification, submission, runtime activation or readiness mutation.
It compares every tool name, input schema and annotation against the runtime
YAML. The Hub comparison includes the selected namespace only, so unrelated
upstreams may remain configured. The direct upstream comparison requires the whole selected 30-tool profile. Missing or
additional retired tools are a mismatch in this explicit whole-catalog check.

Success exits zero with `status: matched` and matching contract digests for the
configured, direct and Hub catalogs. Mismatch/error exits one. Pagination,
duplicate names, invalid metadata, oversized catalogs and deadlines fail closed.
The total deadline defaults to 30 seconds (`--timeout` accepts 1-300); catalog and
contract and response sizes are limited to 1 MiB and discovery to 512 tools.
The HTTP checker requests identity encoding and rejects compressed responses
before decompression; its SSE event limit is also 1 MiB. SDK logging is suppressed
only during this standalone command to keep malformed payloads off stderr.
Receipts contain
digests, counts and changed tool names, without endpoints, filesystem paths,
credentials, schema bodies or provider payloads. Store receipts in the deployment
private operations records alongside the deployed revision evidence.

Catalog parity proves compatibility at the time of these fresh sessions. It does
not certify provider availability, real ComfyWorkFlow execution, successful
inference, user authorization or production completion. Complete retained
provider acceptance separately after the pair receipt succeeds; never replay
an ambiguous call automatically.

## Roll back and verify the rollback

Before rollback to a pre-schema-7 pair, drain/reconcile registered jobs and
protected provider copies. Preserve immutable definitions and recipe/input data;
an older matched catalog alone does not establish state-format compatibility.

If acceptance fails, stop admitting new work, inspect live JobStore state through
Generation, and retain any unresolved submission's reservation. Restore the
saved deployment-local runtime YAML and the recorded compatible service pair
using the normal deployment procedures. Keep their durable data volumes. Do not
cancel or resubmit uncertain jobs merely to make acceptance pass.

Restart/recreate the restored Hub as required, then run the same checker into a
separate `generation-hub-rollback-receipt.json`. A rollback receipt must also exit
zero for the restored selected profile. Attach the recorded restored revisions
and both receipts to the private operations record. Report failed compatibility
or unavailable runtime evidence explicitly; do not mark #26's live pair and
rollback gates complete solely because source tests or a catalog receipt pass.

## Reference speech upload enum

Controller #21 / Controller #22 and Generation #86 add `audio/wav` to the existing
`inputs.upload.begin` MIME enum. The other 28-tool schemas, chunk bounds,
signed-context behavior and routing implementation remain unchanged. Upgrade the
matched producer and copy the additive enum into the existing generation catalog;
do not replace desktop catalogs or remove concurrent Kachinco upload entries.
The example remains inactive. Reference parameters pass through the existing
`workflows.build.parameters` object as `reference_audio` with a managed input ID.
Input validation, voice upload, inference and cleanup remain Controller-owned.
