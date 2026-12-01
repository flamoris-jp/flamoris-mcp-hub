"""Pinned host file-input metadata; no file fetching or upload state in Hub."""

from __future__ import annotations

from typing import Any

KEY = "openai/fileParams"


def validate_file_params(names: list[str] | None, schema: dict) -> None:
    if names is None or names == []:
        return
    if not names or len(names) > 16 or len(set(names)) != len(names):
        raise ValueError("invalid file_params")
    for name in names:
        if not isinstance(name, str) or name not in schema.get("properties", {}):
            raise ValueError("file_params must name top-level properties")
        node = schema["properties"][name]
        seen = set()
        arrays = 0
        for _ in range(12):
            if not isinstance(node, dict):
                raise ValueError("file parameter must be an object schema")
            if "$ref" in node:
                ref = node["$ref"]
                if not isinstance(ref, str) or not ref.startswith("#/$defs/") or ref in seen:
                    raise ValueError("unsupported file parameter reference")
                seen.add(ref)
                node = schema.get("$defs", {}).get(ref[len("#/$defs/") :], {})
            elif node.get("type") == "array":
                arrays += 1
                if arrays > 1:
                    raise ValueError("nested file arrays are unsupported")
                node = node.get("items", {})
            else:
                break
        else:
            raise ValueError("recursive file parameter")
        fields = node.get("properties", {})
        if (
            node.get("type") != "object"
            or set(node.get("required", [])) != {"download_url", "file_id"}
            or any(
                fields.get(key, {}).get("type") != "string"
                for key in ("download_url", "file_id", "mime_type", "file_name")
            )
        ):
            raise ValueError("file parameter requires the complete host file schema")


def tool_file_params(tool: Any) -> list[str] | None:
    meta = getattr(tool, "meta", None)
    if not isinstance(meta, dict) or KEY not in meta:
        return None
    names = meta[KEY]
    if not isinstance(names, list) or any(type(name) is not str for name in names):
        raise ValueError("invalid file metadata")
    if names == []:
        return None
    validate_file_params(names, tool.input_schema)
    return names


def contract_fields(names: list[str] | None, download_transport=None) -> dict:
    # Omit the field entirely for legacy catalogs: preserve their stored digests.
    result = {} if names is None else {"file_params": names}
    if download_transport is not None:
        result["download_transport"] = download_transport
    return result
