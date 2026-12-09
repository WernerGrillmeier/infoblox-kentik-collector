"""One collection transaction and the Telegraf process configuration."""

import json
import os
import time
from pathlib import Path

from .api import Client
from .config import CollectorError, KENTIK_ENDPOINTS, atomic_json
from .metrics import Point, attribute_devices, convert, inventory_points, parse_metrics, selected_hosts
from .rates import dhcp_rates
from .native import native_points


def collect(cfg, secrets, *, client=None, work_dir=None, update_rates=True):
    cooldown_path = Path(work_dir) / "rate-limit.json" if work_dir else None
    client = client or Client(cfg, secrets["infoblox_token"], cooldown_path=cooldown_path)
    started, now_ns = time.monotonic(), time.time_ns()
    errors, points = [], []
    health = {"inventory_ok": 0, "metrics_ok": 0, "rates_ok": 1, "hosts_selected": 0, "hosts_missing": 0,
              "samples_received": 0, "samples_selected": 0, "samples_unattributed": 0,
              "samples_filtered": 0, "samples_nonfinite": 0}
    try:
        hosts = client.hosts()
        new_points = inventory_points(hosts, cfg, now_ns)
        health["hosts_selected"] = len(selected_hosts(hosts, cfg))
        health["hosts_missing"] = len(set(cfg["ophids"]) - {h["ophid"] for h in hosts})
        points.extend(new_points)
        health["inventory_ok"] = 1
    except CollectorError as exc:
        errors.append(str(exc))
    try:
        text, content_type = client.metrics()
        samples = parse_metrics(text, content_type, cfg["max_samples"])
        new_points, stats = convert(samples, cfg, now_ns)
        points.extend(new_points)
        health.update(stats)
        health["metrics_ok"] = 1
        if work_dir is not None and update_rates:
            try:
                points.extend(dhcp_rates(new_points, cfg, work_dir))
            except CollectorError as exc:
                health["rates_ok"] = 0
                errors.append(str(exc))
    except CollectorError as exc:
        errors.append(str(exc))
    # Empty/unattributable output is not successful monitoring, even if HTTP was 200.
    health["success"] = int(health["inventory_ok"] and health["metrics_ok"] and health["rates_ok"] and
                            health["samples_selected"] > 0 and not health["hosts_missing"])
    health["duration_seconds"] = time.monotonic() - started
    if health["metrics_ok"] and not health["samples_selected"]:
        errors.append("No selected host metrics; check the OPHID label, selection, metric filters and Infoblox permissions.")
    if health["hosts_missing"]:
        errors.append("Some selected OPHIDs are missing from the current host inventory.")
    aliases, native_stats = native_points(points, cfg, now_ns)
    health.update(native_stats)
    if health["native_rejected"]:
        errors.append("Some native metric aliases were omitted: ambiguous series, stale timestamps or invalid values. Original metrics retained; inspect native_rejected.")
    points.extend(aliases)
    points.append(Point("infoblox_collector", {"collector_id": cfg["collector_id"]}, health, now_ns))
    points = attribute_devices(points, cfg)
    return "\n".join(p.line() for p in points) + "\n", health, errors


def telegraf_config(cfg, secrets, *, python="/usr/local/bin/python", config_dir="/config"):
    # Paths are fixed by the container; this hook also allows the offline integration test.
    command = f'"{python}" -m collector --config-dir "{config_dir}" collect'
    quote = json.dumps
    return f'''# Generated in tmpfs at runtime. Contains a Kentik credential: never share.
[agent]
  interval = "{cfg['interval_seconds']}s"
  round_interval = false
  flush_interval = "10s"
  flush_jitter = "2s"
  metric_batch_size = 1000
  metric_buffer_limit = 20000
  omit_hostname = true
  debug = false

[[inputs.exec]]
  commands = [{quote(command)}]
  timeout = "{cfg['interval_seconds'] - 5}s"
  data_format = "influx"

[[outputs.http]]
  url = {quote(KENTIK_ENDPOINTS[cfg['kentik_region']])}
  method = "POST"
  timeout = "10s"
  data_format = "influx"
  influx_sort_fields = true
  [outputs.http.headers]
    Content-Type = "text/plain; charset=utf-8"
    X-CH-Auth-Email = {quote(secrets['kentik_email'])}
    X-CH-Auth-API-Token = {quote(secrets['kentik_token'])}
'''


def start(cfg, secrets, config_dir, work_dir):
    path = Path(work_dir) / "telegraf.conf"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Restrict permissions at creation time, before any secret reaches disk.
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(telegraf_config(cfg, secrets, config_dir=str(config_dir)))
    os.chmod(path, 0o600)
    # Exec gives Telegraf PID 1 (or the child of Docker's init) and normal signals.
    os.execvp("telegraf", ["telegraf", "--config", str(path)])


def record_health(work_dir, health):
    atomic_json(Path(work_dir) / "health.json", {"at": time.time(), **health})


def healthy(cfg, work_dir):
    try:
        state = json.loads((Path(work_dir) / "health.json").read_text(encoding="utf-8"))
        age = time.time() - state["at"]
        return state["success"] == 1 and 0 <= age <= cfg["interval_seconds"] * 3
    except (OSError, ValueError, KeyError, TypeError):
        return False
