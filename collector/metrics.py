"""Lossless metric identity, strict OPHID filtering and Influx serialization."""

import fnmatch
import math
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from prometheus_client.openmetrics.parser import text_string_to_metric_families as openmetrics_parser
from prometheus_client.parser import text_string_to_metric_families as prometheus_parser
from prometheus_client.samples import Timestamp

from .config import CollectorError


@dataclass(frozen=True)
class Point:
    measurement: str
    tags: dict
    fields: dict
    timestamp_ns: int

    def line(self):
        def escape(value, *, tag=False):
            text = str(value)
            if not text or len(text) > 2048 or any(ord(c) < 32 or ord(c) == 127 for c in text):
                raise CollectorError("Invalid or oversized metric name/tag.")
            # Backslashes must be escaped before separators.
            text = text.replace("\\", "\\\\").replace(" ", "\\ ").replace(",", "\\,")
            return text.replace("=", "\\=") if tag else text
        fields = []
        for key, value in sorted(self.fields.items()):
            if isinstance(value, bool):
                encoded = "true" if value else "false"
            elif isinstance(value, int) and -(2**63) <= value < 2**63:
                encoded = f"{value}i"
            elif isinstance(value, (int, float)) and math.isfinite(value):
                encoded = repr(float(value))
            else:
                raise CollectorError("Metric fields must be finite numeric values.")
            fields.append(escape(key, tag=True) + "=" + encoded)
        if not fields or not 0 < self.timestamp_ns < 9223372036854775807:
            raise CollectorError("Invalid metric fields or timestamp.")
        tags = "".join("," + escape(k, tag=True) + "=" + escape(v, tag=True) for k, v in sorted(self.tags.items()))
        return escape(self.measurement) + tags + " " + ",".join(fields) + " " + str(self.timestamp_ns)


def normalize_openmetrics_timestamps(text):
    # prometheus-client 0.26.0 truncates fractional text to nine characters
    # before checking for an exponent: 1.796134839e+09 becomes Timestamp(1,
    # 796134839). Expand only the sample timestamp, not values/quoted labels.
    pattern = re.compile(
        r'^((?!#)(?:[^"\s]|"(?:\\.|[^"\\])*")+[ \t]+\S+[ \t]+)'
        r'([+-]?(?:\d+(?:\.\d*)?|\.\d+)[eE][+-]?\d+)(?=[ \t]*(?:#|\r?$))',
        re.MULTILINE,
    )

    def expand(match):
        raw = match.group(2)
        try:
            if len(raw) > 128:
                raise ValueError
            value = Decimal(raw)
            if not Decimal('0.000000001') <= value <= Decimal('9223372036.854775807'):
                raise ValueError
            return match.group(1) + format(value, 'f')
        except (ValueError, InvalidOperation):
            raise CollectorError("Unsupported OpenMetrics timestamp.") from None

    return pattern.sub(expand, text)


def parse_metrics(text, content_type, limit):
    is_openmetrics = "openmetrics" in content_type or text.rstrip().endswith("# EOF")
    parser = openmetrics_parser if is_openmetrics else prometheus_parser
    if is_openmetrics:
        text = normalize_openmetrics_timestamps(text)
    samples = []
    try:
        for family in parser(text):
            for sample in family.samples:
                samples.append(sample)
                if len(samples) > limit:
                    raise CollectorError("Metric sample count exceeds max_samples.")
    except (ValueError, TypeError, KeyError):
        raise CollectorError("Cannot parse Infoblox metrics; expected OpenMetrics/Prometheus text.") from None
    return samples


def infer_ophid_label(samples, hosts):
    ids = {host["ophid"] for host in hosts}
    candidates = {key for sample in samples for key, value in sample.labels.items() if value in ids}
    if "ophid" in candidates:
        return "ophid"
    if len(candidates) == 1:
        return candidates.pop()
    raise CollectorError("Cannot unambiguously identify the OPHID label from inventory and metrics.")


def selected_hosts(hosts, cfg):
    return [h for h in hosts if cfg["mode"] == "all" or h["ophid"] in cfg["ophids"]]


def convert(samples, cfg, now_ns=None):
    now_ns = now_ns or time.time_ns()
    points, seen = [], set()
    stats = {"samples_received": len(samples), "samples_selected": 0, "samples_unattributed": 0,
             "samples_filtered": 0, "samples_nonfinite": 0}
    for sample in samples:
        ophid = sample.labels.get(cfg["ophid_label"])
        if not ophid:
            stats["samples_unattributed"] += 1
            continue
        if cfg["mode"] == "selected" and ophid not in cfg["ophids"]:
            stats["samples_filtered"] += 1
            continue
        if not any(fnmatch.fnmatchcase(sample.name, p) for p in cfg["metric_include"]) or any(fnmatch.fnmatchcase(sample.name, p) for p in cfg["metric_exclude"]):
            stats["samples_filtered"] += 1
            continue
        if not math.isfinite(sample.value):
            stats["samples_nonfinite"] += 1
            continue
        if not re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:]*", sample.name) or len(sample.labels) > 64:
            raise CollectorError("Unsupported metric name or too many labels.")
        tags = {"collector_id": cfg["collector_id"], "ophid": ophid}
        # Preserve every source label to avoid merging distinct CPU/interface/bucket series.
        tags.update({"ib_" + k: v for k, v in sample.labels.items() if v != ""})
        if sample.timestamp is None:
            timestamp = now_ns
        elif isinstance(sample.timestamp, Timestamp):
            timestamp = sample.timestamp.sec * 1_000_000_000 + sample.timestamp.nsec
        else:
            timestamp = int(Decimal(str(sample.timestamp)) * 1_000_000_000)
        point = Point("infoblox_source_" + sample.name, tags, {"value": float(sample.value)}, timestamp)
        identity = (point.measurement, tuple(sorted(tags.items())), timestamp)
        if identity in seen:
            raise CollectorError("Duplicate metric identity; refusing an ambiguous batch.")
        seen.add(identity)
        point.line()  # Validate the entire batch before returning any output.
        points.append(point)
    stats["samples_selected"] = len(points)
    return points, stats


HOST_STATES = ("online", "degraded", "error", "offline", "pending", "awaiting approval", "unknown")
SERVICE_STATES = ("started", "starting", "stopping", "stopped", "error", "unknown")


def attribute_devices(points, cfg):
    """Attach confirmed device dimensions after source/rate identity processing."""
    mappings = cfg.get("device_mappings", {})
    result = []
    for point in points:
        mapping = mappings.get(point.tags.get("ophid"))
        if mapping:
            point = Point(point.measurement, {**point.tags,
                          "device_id": mapping["device_id"], "device_name": mapping["device_name"]},
                          point.fields, point.timestamp_ns)
        result.append(point)
    return result


def inventory_points(hosts, cfg, now_ns):
    points = []
    for host in selected_hosts(hosts, cfg):
        tags = {"collector_id": cfg["collector_id"], "ophid": host["ophid"]}
        if cfg["host_status"]:
            state = host.get("composite_status", "unknown")
            state = state if state in HOST_STATES else "unknown"
            fields = {"state_" + s.replace(" ", "_"): int(s == state) for s in HOST_STATES}
            # A disconnected host may retain an 'online' last-known composite status.
            if "disconnected_at" in host:
                fields["disconnected"] = int(bool(host["disconnected_at"]))
            if host.get("maintenance_mode") in ("enabled", "disabled"):
                fields["maintenance"] = int(host["maintenance_mode"] == "enabled")
            points.append(Point("infoblox_host_status", tags, fields, now_ns))
        if cfg["service_status"]:
            services = host.get("services", host.get("configs", []))
            if not isinstance(services, list):
                raise CollectorError("Invalid host service inventory.")
            seen = set()
            for service in services:
                if not isinstance(service, dict) or not service.get("service_id"):
                    raise CollectorError("Invalid service identity.")
                if service["service_id"] in seen:
                    raise CollectorError("Duplicate service identity.")
                seen.add(service["service_id"])
                status = service.get("status") or {}
                if not isinstance(status, dict):
                    raise CollectorError("Invalid service status.")
                state = status.get("status", "unknown")
                state = state if state in SERVICE_STATES else "unknown"
                stags = {**tags, "service_id": service["service_id"], "service_type": service.get("service_type") or "unknown"}
                points.append(Point("infoblox_service_status", stags,
                                    {"state_" + s: int(s == state) for s in SERVICE_STATES}, now_ns))
    for point in points:
        point.line()
    return points
