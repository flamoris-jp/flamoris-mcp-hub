# Download boundary

Hub 1.0.7 now implements the [native relay](NATIVE_DOWNLOADS.md). The diagnostic-only
1.0.6 state below is historical; runtime HTTP status now reports the adapter ready
and caller-scoped delivery observations. Client/Work acceptance is still separate.

## Historical 1.0.6 observation

Hub 1.0.6 adds `client_transport` to the existing status tool result. Inputs and
tool descriptors are unchanged; no ChatGPT tool rescan is required for this
additive result. Fields are a bounded protocol date and fixed booleans/state.
Only the current SDK request context is consulted. Arguments, identity headers,
raw metadata, credentials, file URLs, payloads and revision values are not exposed,
forwarded, persisted or used as authorization. Nothing is cached across callers.

`client_file_download_declared` observes an object-valued `download` member in
`_meta["io.modelcontextprotocol/clientCapabilities"].extensions["io.modelcontextprotocol/files"]`.
An unknown revision can be observed but is not accepted/negotiated. The initial
revision flag is true only for an object without a `revision` member. Absent or
malformed metadata yields false flags, **not proof that the host lacks support**.
Declarations do not prove a real download completes.

`hub_file_download_available` is always false and `download_state` is
`adapter_not_implemented`. No Files tool data, new route, lease, URL, relay,
resource reader, outbound request, model-mediated chunk fallback, credential
storage or experimental capability advertisement is added. Upstreams remain
file authorities. Existing thin routing/lazy discovery/no replay is unchanged.

The [draft MCP file extension](https://github.com/modelcontextprotocol/experimental-ext-file-uploads/blob/main/specification/draft/file-uploads.md)
requires protocol 2026-07-28+, server discovery and per-request client opt-in.
It remains draft. A real adapter must pin and implement the complete gateway
contract before advertising it; an ordinary resource URL is not a native host
attachment. In particular, the existing Files direct client uses private header
leases while draft targets prohibit Authorization/Cookie headers. They cannot be
renamed into compatible targets.

The [MCP Apps download API](https://apps.extensions.modelcontextprotocol.io/api/classes/app.App.html#downloadFile)
is host/UI-mediated user download, which is separate from making bytes available
inside Work. The [OpenAI file bridge](https://developers.openai.com/plugins/reference#file-apis)
can resolve host-authorized file IDs; it cannot mint such an ID for an arbitrary
remote path. Do not treat a familiar `file_uri` string as authorization.

Local and actual HTTP fixture tests prove safe observation only. Production
client observation, Files-to-Work bytes, user download and iPad continuity must
be recorded separately. A missing negotiated boundary must remain unavailable.
