"""Synthetic collector output for the real Telegraf smoke test; no credentials."""

import json
import time
from pathlib import Path

from collector.config import validate
from collector.metrics import Point, attribute_devices, convert, inventory_points, parse_metrics
from collector.rates import derive
from collector.native import native_points

directory = Path(__file__).parent / "fixtures"
cfg = validate({"mode": "selected", "ophids": ["host-a"],
                "device_mappings": {"host-a": {"device_id": "101", "device_name": "DNS Paris, rack=1"}}})
samples = parse_metrics((directory / "metrics.prom").read_text(), "application/openmetrics-text", 100)
points, _ = convert(samples, cfg)
points.extend(inventory_points(json.loads((directory / "hosts.json").read_text())["results"], cfg, time.time_ns()))
points.append(Point("infoblox_escape_test", {"label": "space comma, equals= backslash\\end"}, {"value": 1.25}, time.time_ns()))
def ack_points(value, timestamp):
    raw = f'onprem_kea_pkt4_ack_sent{{ophid="host-a",host="fixture-host",host_id="fixture-id",pool_id="fixture-pool",service_id="fixture-dhcp"}} {value} {timestamp}\n# EOF\n'
    return convert(parse_metrics(raw, "application/openmetrics-text", 100), cfg)[0]

stamp = time.time_ns() // 1_000_000_000
_, baseline = derive(ack_points(100, str(stamp - 30)), {}, 90_000_000_000)
acks = ack_points(102, str(stamp))
rates, _ = derive(acks, baseline, 90_000_000_000)
points.extend(rates)
points.extend(acks)
for name, value in (("onprem_host_cpu_percentage_combined", 6.66),
                    ("onprem_host_memory_usage_used", 256),
                    ("onprem_host_memory_usage_total", 1024), ("onprem_named_qps", 3.6)):
    service_label = ',service_id="fixture-dns"' if name == "onprem_named_qps" else ""
    raw = f'{name}{{ophid="host-a",host="fixture-host",host_id="fixture-id",pool_id="fixture-pool"{service_label}}} {value} {stamp}\n# EOF\n'
    points.extend(convert(parse_metrics(raw, "application/openmetrics-text", 100), cfg)[0])
aliases, stats = native_points(points, cfg, time.time_ns())
assert not stats["native_rejected"]
points.extend(aliases)
print("\n".join(p.line() for p in attribute_devices(points, cfg)))
