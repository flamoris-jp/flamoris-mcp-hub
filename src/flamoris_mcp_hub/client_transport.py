"""Small, non-authoritative request capability observation; never a transfer grant."""

import re
from collections.abc import Mapping

FILES = "io.modelcontextprotocol/files"
CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"


def client_transport_status(ctx, *, adapter_available=False, adapter_implemented=False):
    """Return only bounded flags, never arbitrary metadata or target credentials.

    Absence is not proof that the host cannot implement a future negotiated
    extension. Declaration is not proof that downloads execute successfully.
    """
    version = getattr(ctx, "protocol_version", None)
    if not isinstance(version, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", version) is None:
        version = "unknown"
    meta = getattr(ctx, "meta", None)
    capabilities = meta.get(CLIENT_CAPABILITIES) if isinstance(meta, Mapping) else None
    extensions = capabilities.get("extensions") if isinstance(capabilities, Mapping) else None
    files = extensions.get(FILES) if isinstance(extensions, Mapping) else None
    declared = isinstance(files, Mapping) and isinstance(files.get("download"), Mapping)
    return {
        "protocol_version": version,
        "client_files_extension_present": isinstance(files, Mapping),
        "client_file_download_declared": declared,
        "client_files_revision_initial": isinstance(files, Mapping) and "revision" not in files,
        "hub_file_download_available": adapter_available,
        "hub_file_download_implemented": adapter_implemented or adapter_available,
        "download_state": (
            "adapter_ready"
            if adapter_available
            else "adapter_disabled"
            if adapter_implemented
            else "adapter_not_implemented"
        ),
    }
