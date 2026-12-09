"""Bounded, opt-in native CPU experiment; run inside the existing collector image.

Default: read-only preview. --send explicitly enables at most ten real samples.
No configuration writes, device changes, synthetic values, or credential output.
"""

import argparse
import json
import math
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener

from collector.api import Client, NoRedirect
from collector.config import CollectorError, KENTIK_ENDPOINTS, load
from collector.kentik import KentikClient
from collector.metrics import Point, convert, parse_metrics

MEASUREMENT = "/system/cpus/summary"
SOURCE = "infoblox_source_onprem_host_cpu_percentage_combined"
ORIGIN = "infoblox-api-probe"
MAX_AGE_NS = 300 * 1_000_000_000


class Transport:
    def __init__(self, cfg, secrets):
        self.cfg = cfg
        self.headers = {"X-CH-Auth-Email": secrets["kentik_email"],
                        "X-CH-Auth-API-Token": secrets["kentik_token"],
                        "User-Agent": "infoblox-kentik-native-cpu-probe"}
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def request(self, url, data=None):
        headers = {**self.headers, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "text/plain; charset=utf-8"
        request = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        deadline = time.monotonic() + 60
        limit = 64 * 1024 * 1024 if data is None else 65536
        try:
            with self.opener.open(request, timeout=30) as response:
                if not 200 <= response.status < 300:
                    raise CollectorError("Kentik returned a non-success status; probe stopped.")
                chunks, size = [], 0
                while True:
                    if time.monotonic() >= deadline:
                        raise CollectorError("Kentik response exceeded the time budget.")
                    chunk = response.read(min(65536, limit + 1 - size))
                    if not chunk:
                        return b"".join(chunks)
                    size += len(chunk)
                    if size > limit:
                        raise CollectorError("Kentik response exceeded the size limit.")
                    chunks.append(chunk)
        except HTTPError as exc:
            code = exc.code
            exc.close()
            raise CollectorError(f"Kentik HTTP {code}; probe stopped without retry. Check read/ingestion permissions.") from None
        except (URLError, OSError):
            raise CollectorError("Kentik connection failed; probe stopped without retry.") from None

    def schema(self):
        suffix = "eu" if self.cfg["kentik_region"] == "eu" else "com"
        try:
            return json.loads(self.request(f"https://grpc.api.kentik.{suffix}/nms/v202505/metrics_schema"))
        except (ValueError, UnicodeError):
            raise CollectorError("Invalid Kentik schema response.") from None

    def send(self, point):
        self.request(KENTIK_ENDPOINTS[self.cfg["kentik_region"]], (point.line() + "\n").encode("utf-8"))


def schema_contract(payload):
    try:
        measurement = payload["schema"]["measurements"][MEASUREMENT]
        metric = measurement["metrics"]["utilization"]
        dimensions = measurement["dimensions"]
        kind = metric["type"]
        if kind not in ("FIELD_TYPE_INT", "FIELD_TYPE_FLOAT") or metric.get("unit") != "percent":
            raise ValueError
        for key in ("device_id", "device_name"):
            if dimensions[key]["type"] != "FIELD_TYPE_STRING":
                raise ValueError
        use_origin = "origin" in dimensions
        if use_origin and dimensions["origin"]["type"] != "FIELD_TYPE_STRING":
            raise ValueError
        supported = {"device_id", "device_name", "origin"}
        if any(value.get("isPrimaryKey") and key not in supported for key, value in dimensions.items()):
            raise ValueError
        return kind, use_origin
    except (KeyError, TypeError, ValueError, AttributeError):
        raise CollectorError("Native CPU schema does not match the reviewed contract; nothing sent.") from None


def binding_for(cfg, ophid):
    binding = cfg.get("device_mappings", {}).get(ophid)
    if binding is None or (cfg["mode"] == "selected" and ophid not in cfg["ophids"]):
        raise CollectorError("Choose one monitored OPHID with a confirmed device mapping; nothing sent.")
    return binding


def cpu_point(text, content_type, cfg, ophid, contract, now_ns):
    binding = binding_for(cfg, ophid)
    points, _ = convert(parse_metrics(text, content_type, cfg["max_samples"]), cfg, now_ns)
    candidates = [p for p in points if p.measurement == SOURCE and p.tags.get("ophid") == ophid]
    if len(candidates) != 1:
        raise CollectorError("Expected exactly one selected combined CPU sample; nothing sent. Check filters/source labels.")
    source = candidates[0]
    value = source.fields["value"]
    if not math.isfinite(value) or not 0 <= value <= 100:
        raise CollectorError("Combined CPU must be a percentage from 0 to 100; nothing sent.")
    if not 0 <= now_ns - source.timestamp_ns <= MAX_AGE_NS:
        raise CollectorError("CPU source timestamp is stale or in the future; nothing sent.")
    kind, use_origin = contract
    # Native INT percent loses sub-percent precision; the original metric is untouched.
    encoded = math.floor(value + 0.5) if kind == "FIELD_TYPE_INT" else float(value)
    tags = {"device_id": binding["device_id"], "device_name": binding["device_name"]}
    if use_origin:
        tags["origin"] = ORIGIN
    point = Point(MEASUREMENT, tags, {"utilization": encoded}, source.timestamp_ns)
    point.line()
    return point, value


def run(args):
    cfg, secrets = load(args.config_dir)
    binding = binding_for(cfg, args.ophid)
    devices = KentikClient(cfg, secrets).devices()
    if not any(d["device_id"] == binding["device_id"] and d["device_name"] == binding["device_name"] for d in devices):
        raise CollectorError("Saved device identity no longer matches Kentik; rerun setup. Nothing sent.")
    transport = Transport(cfg, secrets)
    contract = schema_contract(transport.schema())
    print(f"Target: {binding['device_name']} (ID {binding['device_id']}); OPHID {args.ophid}")
    print(f"Validated {MEASUREMENT}: utilization, {contract[0]}, percent.")
    print("SEND mode: real API samples only." if args.send else "PREVIEW only: no metrics will be sent.")
    previous_timestamp, sent = None, 0
    for index in range(args.samples if args.send else 1):
        if index:
            time.sleep(args.interval)
        # A fresh client resets the bounded request deadline for each poll.
        text, content_type = Client(cfg, secrets["infoblox_token"]).metrics()
        point, value = cpu_point(text, content_type, cfg, args.ophid, contract, time.time_ns())
        if previous_timestamp is not None and point.timestamp_ns <= previous_timestamp:
            print("Source timestamp has not advanced; skipped (no replay).")
            continue
        print(f"API CPU: {value:g}%; native CPU: {point.fields['utilization']}%")
        if args.send:
            transport.send(point)
            sent += 1
            print(f"Accepted by Kentik ingestion ({sent}); overview visibility is not yet verified.")
        else:
            print(point.line())
        previous_timestamp = point.timestamp_ns
    print(f"Finished: {sent} samples sent. Configuration and normal collection unchanged.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", default="/config")
    parser.add_argument("--ophid", required=True)
    parser.add_argument("--send", action="store_true", help="Explicitly enable bounded native CPU ingestion")
    parser.add_argument("--samples", type=int, choices=range(1, 11), default=6)
    parser.add_argument("--interval", type=int, choices=range(30, 301), default=60)
    args = parser.parse_args(argv)
    try:
        run(args)
        return 0
    except CollectorError as exc:
        print(str(exc), file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        print("Probe stopped. Previously accepted samples remain in Kentik.", file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError):
        print("Probe failed; inspect configuration/schema access. No raw exception or credentials logged.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
