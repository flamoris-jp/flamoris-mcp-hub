import importlib.util
import json
from pathlib import Path


def module():
    spec = importlib.util.spec_from_file_location(
        "route_diagnostic", Path(__file__).parents[1] / "scripts/diagnose_download_routes.py"
    )
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_route_evidence_omits_credentials_and_unrelated_configuration():
    diagnostic = module()
    secret = "SYNTHETIC-PRIVATE-VALUE"
    raw = f"""server_name studio.example;
location /hub-mcp/ {{
proxy_pass http://127.0.0.1:8769/;
proxy_set_header Authorization {secret};
proxy_set_header X-Forwarded-Proto $scheme;
ssl_certificate_key /private/{secret};
proxy_pass https://user:{secret}@other.example/private;
proxy_pass https://example.com/files?signature={secret};
"""
    evidence = diagnostic.nginx_evidence(raw)
    wire = json.dumps(evidence)
    assert secret not in wire and "user:" not in wire
    assert "http://127.0.0.1:8769/" in wire
    assert "https://example.com/files" in wire
    assert "request_scheme" in wire and "configured_value_omitted" in wire
    inspected = diagnostic.container_evidence(
        json.dumps(
            [
                {
                    "Config": {
                        "Env": [f"FILES_TOKEN={secret}", "FORWARDED_ALLOW_IPS=127.0.0.1,172.17.0.1"]
                    },
                    "HostConfig": {"NetworkMode": "bridge"},
                    "NetworkSettings": {
                        "Ports": {"8786/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8786"}]}
                    },
                }
            ]
        )
    )
    assert secret not in json.dumps(inspected)
    assert inspected["network"] == "bridge"
    assert inspected["trusted_forwarded_peers"] == ["127.0.0.1", "172.17.0.1"]
