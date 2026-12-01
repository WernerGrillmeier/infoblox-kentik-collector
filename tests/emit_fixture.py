"""Synthetic collector output for the real Telegraf smoke test; no credentials."""

import json
import time
from pathlib import Path

from collector.config import validate
from collector.metrics import Point, convert, inventory_points, parse_metrics
from collector.rates import ACK, derive

directory = Path(__file__).parent / "fixtures"
cfg = validate({"mode": "selected", "ophids": ["host-a"]})
samples = parse_metrics((directory / "metrics.prom").read_text(), "application/openmetrics-text", 100)
points, _ = convert(samples, cfg)
points.extend(inventory_points(json.loads((directory / "hosts.json").read_text())["results"], cfg, time.time_ns()))
points.append(Point("infoblox_escape_test", {"label": "space comma, equals= backslash\\end"}, {"value": 1.25}, time.time_ns()))
now = time.time_ns()
tags = {"collector_id": "infoblox", "ophid": "host-a", "ib_host": "fixture-host"}
_, baseline = derive([Point(ACK, tags, {"value": 100.0}, now - 30_000_000_000)], {}, 90_000_000_000)
rates, _ = derive([Point(ACK, tags, {"value": 175.0}, now)], baseline, 90_000_000_000)
points.extend(rates)
print("\n".join(p.line() for p in points))
