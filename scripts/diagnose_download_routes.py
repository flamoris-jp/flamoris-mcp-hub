"""Read-only, sanitized routing evidence for the installed Files download boundary."""

import argparse
import ipaddress
import json
import os
import re
import subprocess
from urllib.parse import urlsplit, urlunsplit

LIMIT = 2 * 1024**2


def command(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or len(result.stdout.encode()) > LIMIT:
        return None
    return result.stdout


def proxy_url(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return "dynamic_or_other_target"
        if parsed.username or parsed.password:
            return "credentialed_target_omitted"
        if "$" in value or not re.fullmatch(r"/[A-Za-z0-9/_.~-]*", parsed.path or "/"):
            return "dynamic_or_other_target"
        host = parsed.hostname
        if ":" in host:
            host = "[" + host + "]"
        if parsed.port is not None:
            host += ":" + str(parsed.port)
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except ValueError:
        return "invalid_target_omitted"


def nginx_evidence(raw):
    events = []
    selected = False
    for number, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if line.startswith("server_name "):
            selected = False
            values = line.removeprefix("server_name ").rstrip(";").split()
            events.append(
                {
                    "line": number,
                    "server_names": [
                        v for v in values[:10] if re.fullmatch(r"[A-Za-z0-9_.*-]{1,253}", v)
                    ],
                }
            )
        elif line.startswith("location "):
            value = line.removeprefix("location ").split("{", 1)[0].strip()
            if len(value) <= 300 and re.fullmatch(r"[A-Za-z0-9/_.~^$*+?()|=:\[\]\\ -]+", value):
                selected = bool(re.search(r"mcp|files|hub", value, re.I)) or value in {"/", "= /"}
                if selected:
                    events.append({"line": number, "location": value})
        elif selected and line.startswith("proxy_pass "):
            value = line.removeprefix("proxy_pass ").rstrip(";")
            events.append({"line": number, "proxy_pass": proxy_url(value)})
        else:
            match = re.fullmatch(
                r"proxy_set_header (X-Forwarded-Proto|Authorization|X-Files-Download) (.*);",
                line,
                re.I,
            )
            if match and selected:
                value = match[2]
                state = (
                    "request_scheme"
                    if value == "$scheme"
                    else "https"
                    if value == "https"
                    else "http"
                    if value == "http"
                    else "cleared"
                    if value in {'""', "''"}
                    else "forwarded"
                    if value in {"$http_authorization", "$http_x_files_download"}
                    else "configured_value_omitted"
                )
                events.append({"line": number, "header": match[1].lower(), "setting": state})
        if len(events) >= 200:
            return {"events": events, "truncated": True}
    return {"events": events, "truncated": False}


def container_evidence(raw):
    value = json.loads(raw)[0]
    forwarded = "default_loopback_only"
    for item in value.get("Config", {}).get("Env", []):
        if item.startswith("FORWARDED_ALLOW_IPS="):
            candidates = item.split("=", 1)[1].split(",")
            valid = []
            for candidate in candidates[:16]:
                candidate = candidate.strip()
                if candidate == "*":
                    valid.append("wildcard")
                else:
                    try:
                        valid.append(str(ipaddress.ip_address(candidate)))
                    except ValueError:
                        valid.append("non_ip_value_omitted")
            forwarded = valid
    publications = []
    for port, bindings in value.get("NetworkSettings", {}).get("Ports", {}).items():
        if not re.fullmatch(r"[0-9]{1,5}/tcp", port):
            continue
        for binding in bindings or []:
            try:
                address = str(ipaddress.ip_address(binding["HostIp"]))
                host_port = int(binding["HostPort"])
                if not 1 <= host_port <= 65535:
                    continue
                publications.append(
                    {"container_port": port, "host_ip": address, "host_port": host_port}
                )
            except (ValueError, KeyError):
                continue
    return {
        "network": value.get("HostConfig", {}).get("NetworkMode"),
        "publications": publications[:16],
        "trusted_forwarded_peers": forwarded,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hub-container", default="flamoris-mcp-hub")
    parser.add_argument("--files-container", default="flamoris-files")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "Use sudo for this read-only installed-route inspection.\n")
    result = {"read_only": True, "configuration_changed": False}
    for label, name in [("hub", args.hub_container), ("files", args.files_container)]:
        raw = command(["docker", "inspect", name])
        try:
            result[label] = container_evidence(raw) if raw else {"inspection": "unavailable"}
        except (ValueError, KeyError, IndexError, TypeError):
            result[label] = {"inspection": "unavailable"}
    raw = command(["nginx", "-T"])
    result["nginx"] = nginx_evidence(raw) if raw else {"inspection": "unavailable"}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
