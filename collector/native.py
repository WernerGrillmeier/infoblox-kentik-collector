"""Reviewed Kentik native aliases. Original measurements remain lossless.

Only mapped devices and unambiguous source series are eligible. Never sum away
source dimensions or put cumulative counters into Kentik's delta fields.
See docs/NATIVE_METRICS.md for schema provenance and deliberate exclusions.
"""

import math
from collections import defaultdict

from .config import CollectorError
from .metrics import Point

CPU = "/system/cpus/summary"
SYSTEM = "/devices/infoblox/system"
DNS = "/devices/infoblox/dns"
DHCP = "/devices/infoblox/dhcp/ipv4"
SERVICE = "/devices/infoblox/member/node/service"
PREFIX = "infoblox_source_"
ORIGIN = "infoblox-api"
MAX_EXACT_FLOAT_INT = 2**53 - 1

# Source name -> (measurement, field, conversion). INT fields use Influx's i suffix.
RULES = {
    "onprem_host_cpu_percentage_combined": ((CPU, "utilization", "percent"),
                                            (SYSTEM, "cpu-usage", "percent")),
    "onprem_named_qps": ((DNS, "query-rate", "rounded"),),
    "onprem_kea_pkt4_discover_received": ((DHCP, "discovers-counter", "counter"),),
    "onprem_kea_pkt4_offer_sent": ((DHCP, "offers-counter", "counter"),),
    "onprem_kea_pkt4_request_received": ((DHCP, "requests-counter", "counter"),),
    "onprem_kea_pkt4_ack_sent": ((DHCP, "acks-counter", "counter"),),
}
PROTOCOL_SOURCES = {PREFIX + name for name, targets in RULES.items()
                    if any(path in (DNS, DHCP) for path, _, _ in targets)}
MEMORY_USED = PREFIX + "onprem_host_memory_usage_used"
MEMORY_TOTAL = PREFIX + "onprem_host_memory_usage_total"
# Lifecycle states are translated by meaning, never by their ordinal position.
SERVICE_ENUM = {"started": 1, "stopped": 4, "error": 3,
                "starting": 5, "stopping": 5, "unknown": 5}


def number(value, kind):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError
    if kind == "percent" and value > 100:
        raise ValueError
    if kind == "rate":
        return float(value)
    # Source parser uses binary64; do not pretend larger counters are exact.
    if value > MAX_EXACT_FLOAT_INT:
        raise ValueError
    if kind == "counter":
        if int(value) != value:
            raise ValueError
        return int(value)
    return math.floor(value + 0.5)


def native_points(points, cfg, now_ns):
    """Return extra native points and bounded diagnostic counts; no I/O/state.

    One source series per device/field is required across the whole poll. When
    distinct source labels would collapse, omit that alias instead of guessing.
    Memory additionally requires matching labels AND source timestamps.
    """
    stats = {"native_points": 0, "native_rejected": 0, "native_unmapped": 0}
    if not cfg.get("native_metrics", True):
        return [], stats
    groups = defaultdict(list)
    for point in points:
        source = point.measurement.removeprefix(PREFIX)
        if (source in RULES or point.measurement in
                (MEMORY_USED, MEMORY_TOTAL, "infoblox_dhcp_lps", "infoblox_service_status")):
            ophid = point.tags.get("ophid")
            if ophid not in cfg["device_mappings"]:
                stats["native_unmapped"] += 1
                continue
            service = point.tags.get("service_id") if point.measurement == "infoblox_service_status" else None
            groups[(ophid, point.measurement, service)].append(point)

    output = {}
    max_age_ns = max(300, cfg["interval_seconds"] * 3) * 1_000_000_000

    def single(items):
        if len(items) != 1:
            raise ValueError
        point = items[0]
        if not 0 <= now_ns - point.timestamp_ns <= max_age_ns:
            raise ValueError
        # Host aliases must not reinterpret a lone CPU/core/subnet/view series
        # as a device total just because no second series happened to arrive.
        # Infoblox also attaches host_id/pool_id to host-level observations.
        # Accept that metadata without promoting it into Kentik dimensions;
        # the single-series check above still rejects multiple hosts/pools.
        allowed = {"ophid", "collector_id", "ib_host", "ib_ophid", "ib_host_id", "ib_pool_id",
                   "ib_" + cfg["ophid_label"]}
        # Protocol samples and ACK-derived rates carry their service identity.
        # Keep grouping by OPHID above: multiple services must not collapse into
        # a single device total. CPU/memory do not gain this service dimension.
        if point.measurement in PROTOCOL_SOURCES or point.measurement == "infoblox_dhcp_lps":
            allowed.add("ib_service_id")
        if point.measurement == "infoblox_service_status":
            allowed |= {"service_id", "service_type"}
        if set(point.tags) - allowed:
            raise ValueError
        return point

    def emit(source, measurement, field, value, extra=None):
        binding = cfg["device_mappings"][source.tags["ophid"]]
        tags = {"device_id": binding["device_id"], "device_name": binding["device_name"],
                "origin": ORIGIN, **(extra or {})}
        key = (measurement, tuple(sorted(tags.items())), source.timestamp_ns)
        fields = output.setdefault(key, {})
        if field in fields:
            raise ValueError
        # Validate before accepting into the output batch.
        Point(measurement, tags, {field: value}, source.timestamp_ns).line()
        fields[field] = value

    for (ophid, measurement, service), items in groups.items():
        if measurement == MEMORY_TOTAL:
            continue
        try:
            point = single(items)
            if measurement == MEMORY_USED:
                total = single(groups.get((ophid, MEMORY_TOTAL, None), []))
                if point.tags != total.tags or point.timestamp_ns != total.timestamp_ns:
                    raise ValueError
                used, capacity = point.fields["value"], total.fields["value"]
                if (not math.isfinite(used) or not math.isfinite(capacity) or
                        not 0 <= used <= capacity or capacity <= 0):
                    raise ValueError
                emit(point, SYSTEM, "memory-usage", number(used / capacity * 100, "percent"))
            elif measurement == "infoblox_dhcp_lps":
                emit(point, DHCP, "acks-rate", number(point.fields["leases_per_second"], "rate"))
            elif measurement == "infoblox_service_status":
                if not service:
                    raise ValueError
                active = [s for s in SERVICE_ENUM if point.fields.get("state_" + s) == 1]
                if len(active) != 1:
                    raise ValueError
                emit(point, SERVICE, "status", SERVICE_ENUM[active[0]],
                     {"name": service, "description": point.tags.get("service_type", "unknown")})
            else:
                for path, field, kind in RULES[measurement.removeprefix(PREFIX)]:
                    emit(point, path, field, number(point.fields["value"], kind))
        except (ValueError, KeyError, TypeError, OverflowError, CollectorError):
            stats["native_rejected"] += 1

    result = [Point(path, dict(tags), fields, timestamp)
              for (path, tags, timestamp), fields in output.items() if fields]
    stats["native_points"] = len(result)
    return result, stats
