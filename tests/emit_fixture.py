"""Synthetic collector output for the real Telegraf smoke test; no credentials."""

import json
import time
from pathlib import Path

from collector.config import validate
from collector.metrics import Point, attribute_devices, convert, inventory_points, parse_metrics
from collector.rates import derive

directory = Path(__file__).parent / "fixtures"
cfg = validate({"mode": "selected", "ophids": ["host-a"],
                "device_mappings": {"host-a": {"device_id": "101", "device_name": "DNS Paris, rack=1"}}})
samples = parse_metrics((directory / "metrics.prom").read_text(), "application/openmetrics-text", 100)
points, _ = convert(samples, cfg)
points.extend(inventory_points(json.loads((directory / "hosts.json").read_text())["results"], cfg, time.time_ns()))
points.append(Point("infoblox_escape_test", {"label": "space comma, equals= backslash\\end"}, {"value": 1.25}, time.time_ns()))
def ack_points(value, timestamp):
    raw = f'onprem_kea_pkt4_ack_sent{{ophid="host-a",host="fixture-host"}} {value} {timestamp}\n# EOF\n'
    return convert(parse_metrics(raw, "application/openmetrics-text", 100), cfg)[0]

_, baseline = derive(ack_points(100, "1.796134839e+09"), {}, 90_000_000_000)
rates, _ = derive(ack_points(102, "1.796134869e+09"), baseline, 90_000_000_000)
points.extend(rates)
print("\n".join(p.line() for p in attribute_devices(points, cfg)))
