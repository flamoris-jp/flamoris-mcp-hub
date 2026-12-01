"""Explicitly pinned producer transport metadata, not a generic URL contract."""

KEY = "flamoris/filesDownload"
MODE = "header-lease-v1"


def tool_download_transport(tool):
    meta = getattr(tool, "meta", None)
    if not isinstance(meta, dict) or KEY not in meta:
        return None
    if meta[KEY] != MODE or tool.name != "files_download_prepare":
        raise ValueError("invalid download transport metadata")
    return MODE
