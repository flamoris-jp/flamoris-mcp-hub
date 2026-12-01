# Host file-parameter metadata — Hub 1.0.5 source

The Hub previously discarded the `openai/fileParams` tool descriptor hint. A
ChatGPT host could therefore see a file-object schema without knowing to inject
the authorized attachment. This change preserves that contract through namespacing,
static catalogs, fresh discovery, exact pre-dispatch comparison and managed
check/apply/persist/rollback. Files remain owned by the upstream application.

See the [official file-input contract](https://developers.openai.com/plugins/reference#define-file-inputs).
The static tool entry adds optional `file_params: [file]`. Each named top-level
property must resolve to one file object or one array of file objects. The object
declares all four string properties `download_url`, `file_id`, `mime_type`,
`file_name`; exactly the first two are required. Only bounded local `$defs` refs
are resolved. Unknown/recursive/nested-array/incomplete shapes fail closed.
This source restricts file parameters to HTTP producers with explicit metadata;
Reverse v1 cannot attest that hint. It adds no arbitrary descriptor passthrough.

Namespacing changes only the tool name, not its file-property name/schema. The
public descriptor emits `_meta["openai/fileParams"]`. A change to that metadata is
a contract change: lazy pre-dispatch comparison refuses it, and catalog check
shows a reviewable `file_params` diff. Tool-only snapshot persistence and rollback
retain the hint. Legacy tool serialization omits the new field entirely, preserving
existing source/snapshot digests and conservative annotation defaults.

File objects are forwarded opaquely once. The Hub does not fetch their signed
URLs, copy bytes, issue file identities, store credentials, own upload receipts or
authorize an account. Invalid file-tool arguments get a fixed error rather than
a validator message that could echo the URL. SDK diagnostics for file-capable
HTTP sessions are scoped/sanitized, including session lifetime and cleanup.
Existing bearer/Host/Origin, provenance, offline startup, lazy discovery,
queue/cancellation and unknown-outcome/no-replay behavior are preserved.

Install the matched producer and this Hub before reviewing/applying its optional
file-capable catalog. Refresh the ChatGPT plugin scan separately. Metadata support
does not certify host injection, attachment permissions, maximum host sizes,
Web Work execution-environment delivery or iPad behavior. The experimental
`io.modelcontextprotocol/files` extension remains a separate protocol path; this
change does not advertise it or relay its targets.

Local validation: **234 tests passed**, including official MCP client → actual
HTTP Hub → producer metadata/argument forwarding, schema mismatch, legacy digest
shape and metadata-only managed update/rollback. CI separately verifies packaging
and actual Updater fresh/retained-release installation on both architectures.
Live production activation and Web Work transfer acceptance are separate gates.
