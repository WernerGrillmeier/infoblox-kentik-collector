"""Validated, portable configuration. Secrets are never command arguments."""

import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit


class CollectorError(Exception):
    """An intentionally safe message suitable for stderr (no remote bodies)."""


INFOBLOX_REGIONS = {"us": "https://csp.infoblox.com", "eu": "https://csp.eu.infoblox.com"}
KENTIK_ENDPOINTS = {
    "us": "https://grpc.api.kentik.com/kmetrics/v202207/metrics",
    "eu": "https://grpc.api.kentik.eu/kmetrics/v202207/metrics",
}
DEFAULTS = {
    "schema_version": 1,
    "infoblox_url": INFOBLOX_REGIONS["us"],
    "kentik_region": "us",
    "collector_id": "infoblox",
    "interval_seconds": 60,
    "timeout_seconds": 10,
    "retries": 2,
    "max_response_bytes": 16777216,
    "max_samples": 100000,
    "max_pages": 100,
    "page_size": 100,
    "mode": "all",
    "ophids": [],
    "ophid_label": "ophid",
    "metric_include": ["*"],
    "metric_exclude": [],
    "host_status": True,
    "service_status": True,
    "device_mappings": {},
    "native_metrics": True,
    "secrets_file": "credentials.json",
}


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", value))


def device_name(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip()) and all(c.isprintable() for c in value)


def validate(raw):
    if not isinstance(raw, dict) or set(raw) - set(DEFAULTS):
        raise CollectorError("Configuration contains unknown keys or is not an object.")
    cfg = {**DEFAULTS, **raw}
    if type(cfg["schema_version"]) is not int or cfg["schema_version"] != 1:
        raise CollectorError("Unsupported configuration version.")
    u = urlsplit(cfg["infoblox_url"]) if isinstance(cfg["infoblox_url"], str) else None
    if not u or u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
        raise CollectorError("Infoblox URL must be an HTTPS origin without credentials or a path.")
    cfg["infoblox_url"] = cfg["infoblox_url"].rstrip("/")
    if any(ord(c) < 33 or ord(c) > 126 for c in cfg["infoblox_url"]):
        raise CollectorError("Invalid Infoblox URL.")
    try:
        u.port
    except ValueError:
        raise CollectorError("Invalid Infoblox port.") from None
    if cfg["kentik_region"] not in KENTIK_ENDPOINTS:
        raise CollectorError("Kentik region must be us or eu.")
    if not identifier(cfg["collector_id"]):
        raise CollectorError("Invalid collector ID.")
    for key, low, high in [
        ("interval_seconds", 30, 3600), ("timeout_seconds", 1, 60), ("retries", 0, 3),
        ("max_response_bytes", 1024, 67108864), ("max_samples", 1, 1000000),
        ("max_pages", 1, 1000), ("page_size", 1, 1000),
    ]:
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise CollectorError(f"Invalid {key}; expected an integer from {low} to {high}.")
    if cfg["mode"] not in ("all", "selected"):
        raise CollectorError("Host mode must be all or selected.")
    ids = cfg["ophids"]
    if not isinstance(ids, list) or len(ids) > 10000 or not all(identifier(x) for x in ids) or len(set(ids)) != len(ids):
        raise CollectorError("OPHIDs must be a list of unique identifiers.")
    if (cfg["mode"] == "selected" and not ids) or (cfg["mode"] == "all" and ids):
        raise CollectorError("Selected mode requires OPHIDs; all mode requires an empty OPHID list.")
    if not isinstance(cfg["ophid_label"], str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", cfg["ophid_label"]):
        raise CollectorError("Invalid OPHID metric label.")
    for key in ("metric_include", "metric_exclude"):
        if not isinstance(cfg[key], list) or len(cfg[key]) > 100 or not all(isinstance(x, str) and 0 < len(x) <= 200 and not any(ord(c) < 32 for c in x) for x in cfg[key]):
            raise CollectorError(f"Invalid {key} patterns.")
    if not cfg["metric_include"]:
        raise CollectorError("At least one metric include pattern is required.")
    for key in ("host_status", "service_status", "native_metrics"):
        if type(cfg[key]) is not bool:
            raise CollectorError(f"{key} must be true or false.")
    mappings, device_ids = cfg["device_mappings"], set()
    if not isinstance(mappings, dict) or len(mappings) > 10000:
        raise CollectorError("Device mappings must be an object with at most 10000 OPHIDs.")
    for ophid, entry in mappings.items():
        if (not identifier(ophid) or not isinstance(entry, dict) or
                set(entry) != {"device_id", "device_name"} or
                not identifier(entry["device_id"]) or not device_name(entry["device_name"])):
            raise CollectorError("Each device mapping requires a valid OPHID, device_id and device_name.")
        if entry["device_id"] in device_ids:
            raise CollectorError("A Kentik device can be mapped to only one OPHID.")
        device_ids.add(entry["device_id"])
    cfg["device_mappings"] = {ophid: dict(entry) for ophid, entry in mappings.items()}
    if not isinstance(cfg["secrets_file"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.json", cfg["secrets_file"]):
        raise CollectorError("Invalid secrets filename.")
    if len((json.dumps(cfg, indent=2) + "\n").encode("utf-8")) > 1048576:
        raise CollectorError("Configuration exceeds the size limit; reduce device mappings or selection.")
    return cfg


def validate_secrets(raw):
    if not isinstance(raw, dict) or set(raw) != {"infoblox_token", "kentik_email", "kentik_token"}:
        raise CollectorError("Credentials require infoblox_token, kentik_email and kentik_token.")
    for key in ("infoblox_token", "kentik_token"):
        value = raw[key]
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=:-]{1,4096}", value):
            raise CollectorError(f"Invalid {key}; paste only the token, without a header prefix.")
    email = raw["kentik_email"]
    if not isinstance(email, str) or not re.fullmatch(r"[A-Za-z0-9.!#%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+", email):
        raise CollectorError("Invalid Kentik email address.")
    return dict(raw)


def read_json(path):
    try:
        if path.stat().st_size > 1048576:
            raise CollectorError("Configuration file exceeds the size limit.")
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise CollectorError("Cannot read configuration or credentials. Run setup first.") from None


def load(directory):
    directory = Path(directory)
    cfg = validate(read_json(directory / "config.json"))
    return cfg, validate_secrets(read_json(directory / ".secrets" / cfg["secrets_file"]))


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save(directory, cfg, secrets):
    """Switch config to a new secret file atomically; preserve old setup on failure."""
    directory = Path(directory)
    old = None
    if (directory / "config.json").exists():
        old = validate(read_json(directory / "config.json"))["secrets_file"]
    cfg = validate({**cfg, "secrets_file": f"credentials-{uuid.uuid4().hex}.json"})
    secrets = validate_secrets(secrets)
    secret_dir = directory / ".secrets"
    secret_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(secret_dir, 0o700)
    secret_path = secret_dir / cfg["secrets_file"]
    atomic_json(secret_path, secrets)
    # The setup container initializes bind mounts as root. The runtime is UID 10001.
    container_root = os.name == "posix" and os.geteuid() == 0 and os.environ.get("COLLECTOR_CONTAINER") == "1"
    if container_root:
        for path in (directory, secret_dir, secret_path):
            os.chown(path, 10001, 10001)
    atomic_json(directory / "config.json", cfg)
    if container_root:
        os.chown(directory / "config.json", 10001, 10001)
    if old and old != cfg["secrets_file"]:
        (secret_dir / old).unlink(missing_ok=True)
    return cfg
