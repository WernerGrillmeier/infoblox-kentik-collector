"""Terminal setup, diagnostics and runtime commands."""

import argparse
import getpass
import json
import os
import sys
import warnings
from pathlib import Path

from . import __version__
from .api import Client
from .config import CollectorError, DEFAULTS, INFOBLOX_REGIONS, load, save, validate, validate_secrets
from .kentik import KentikClient, candidates
from .metrics import attribute_devices, convert, infer_ophid_label, parse_metrics, selected_hosts
from .runtime import collect, healthy, record_health, start


def safe_display(value):
    return "".join(c if c.isprintable() else "?" for c in str(value))[:200]


def prompt(label, default=None):
    suffix = f" [{default}]" if default is not None else ""
    value = input(label + suffix + ": ").strip()
    return value or default or ""


def secret_prompt(label, existing=None):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            value = getpass.getpass(label + (" [Enter keeps current]" if existing else "") + ": ").strip()
        except getpass.GetPassWarning:
            raise CollectorError("Hidden input requires a terminal. Run Docker setup with -it, or use Compose run without -T.") from None
    return value or existing or ""


def parse_selection(value, hosts):
    if value.lower() == "all":
        return "all", []
    numbers = value.split(",")
    try:
        indices = [int(n.strip()) - 1 for n in numbers]
        if not indices or any(i < 0 or i >= len(hosts) for i in indices) or len(set(indices)) != len(indices):
            raise ValueError
    except ValueError:
        raise CollectorError("Choose all or unique comma-separated host numbers, for example 1,3.") from None
    return "selected", sorted(hosts[i]["ophid"] for i in indices)


def configure_device_mappings(cfg, secrets, hosts, *, context_changed=False):
    while True:
        answer = prompt("Map selected Infoblox hosts to existing Kentik devices? y/n", "y").lower()
        if answer in ("y", "yes", "n", "no"):
            break
        print("Choose y or n.")
    if answer in ("n", "no"):
        if context_changed and cfg["device_mappings"]:
            raise CollectorError("Review device mappings after changing regions or credentials. Existing setup has not changed.")
        print("Device mapping skipped; existing mappings preserved.")
        return cfg["device_mappings"]
    print("Reading Kentik device inventory (requires admin.device:read)...")
    devices = KentikClient(cfg, secrets).devices()
    selected = selected_hosts(hosts, cfg)
    previous = {} if context_changed else cfg["device_mappings"]
    if context_changed and cfg["device_mappings"]:
        print("Regions or credentials changed; previous mappings will not be suggested.")
    if cfg["device_mappings"]:
        print("This review replaces stored mappings with your choices for the currently selected hosts.")
    if not devices:
        print("No existing Kentik devices found. Onboard devices in Kentik, then rerun setup.")
        if prompt("Save setup with all selected hosts unmapped? y/n", "n").lower() not in ("y", "yes"):
            raise CollectorError("Setup cancelled; existing configuration has not changed.")
        return {}
    print("Kentik devices (choosing one does not enroll or change it):")
    for i, device in enumerate(devices, 1):
        addresses = ", ".join(device["ips"]) or "no IP reported"
        nms = "NMS configured" if device["nms"] else "no NMS configuration reported"
        print(f"  {i}. {safe_display(device['device_name'])} | ID {safe_display(device['device_id'])} | {safe_display(addresses)} | {nms}")
    by_id = {d["device_id"]: d for d in devices}
    mappings, assigned = {}, set()
    for host in selected:
        ophid = host["ophid"]
        print(f"Infoblox: {safe_display(host.get('display_name') or '(unnamed)')} | OPHID {safe_display(ophid)} | {safe_display(host.get('ip_address') or 'no IP reported')}")
        saved = previous.get(ophid)
        matches = candidates(host, devices)
        suggestion = by_id.get(saved["device_id"]) if saved else None
        if saved and suggestion is None:
            print("Previously mapped device is absent from Kentik; choose a replacement or leave unmapped.")
        if suggestion is None:
            if len(matches) == 1:
                suggestion = matches[0]
            elif len(matches) > 1:
                print("Multiple name/IP matches; choose explicitly. No automatic match selected.")
        default = "0"
        if suggestion and suggestion["device_id"] not in assigned:
            default = str(devices.index(suggestion) + 1)
            print(f"Suggested: {safe_display(suggestion['device_name'])} | ID {safe_display(suggestion['device_id'])}; Enter confirms this choice.")
        while True:
            value = prompt("Kentik device number, id:<device ID>, or 0 to leave unmapped", default)
            if value == "0":
                print("Left unmapped; rerun setup after onboarding or to choose a device.")
                break
            device = by_id.get(value[3:]) if value.startswith("id:") else None
            if not value.startswith("id:"):
                try:
                    index = int(value) - 1
                    device = devices[index] if 0 <= index < len(devices) else None
                except ValueError:
                    pass
            if device is None:
                print("Choose a listed device number, id:<device ID>, or 0.")
                continue
            if device["device_id"] in assigned:
                print("That Kentik device is already mapped to another selected OPHID.")
                continue
            mappings[ophid] = {k: device[k] for k in ("device_id", "device_name")}
            assigned.add(device["device_id"])
            break
    print(f"Device mappings: {len(mappings)} mapped, {len(selected) - len(mappings)} unmapped.")
    if cfg["mode"] == "all":
        print("Future hosts remain included in monitoring; rerun setup to map newly discovered OPHIDs.")
    print("Mappings will be saved with setup and used as device_id/device_name labels on mapped host metrics.")
    return mappings


def setup(directory):
    cfg, old_secrets = dict(DEFAULTS), {}
    if (Path(directory) / "config.json").exists():
        cfg, old_secrets = load(directory)
    old_regions = (cfg["infoblox_url"], cfg["kentik_region"])
    print("Infoblox -> Kentik setup (tokens are hidden; Ctrl+C cancels)")
    print("Requires Infoblox Customer Metrics permission and read access to Infrastructure hosts.")
    current_region = next((r for r, u in INFOBLOX_REGIONS.items() if u == cfg["infoblox_url"]), None)
    region = prompt("Infoblox region: us, eu", current_region).lower()
    if region not in INFOBLOX_REGIONS:
        raise CollectorError("Choose us or eu.")
    cfg["infoblox_url"] = INFOBLOX_REGIONS[region]
    cfg["kentik_region"] = prompt("Kentik region: us, eu", cfg["kentik_region"]).lower()
    secrets = {
        "infoblox_token": secret_prompt("Infoblox API token", old_secrets.get("infoblox_token")),
        "kentik_email": prompt("Kentik account email", old_secrets.get("kentik_email")),
        "kentik_token": secret_prompt("Kentik API token", old_secrets.get("kentik_token")),
    }
    cfg, secrets = validate(cfg), validate_secrets(secrets)
    print("Checking read access and discovering registered hosts...")
    client = Client(cfg, secrets["infoblox_token"])
    hosts = sorted(client.hosts(), key=lambda h: (str(h.get("display_name", "")), h["ophid"]))
    if not hosts:
        raise CollectorError("No registered hosts with OPHIDs were found. Existing setup has not changed.")
    for i, host in enumerate(hosts, 1):
        print(f"  {i}. {safe_display(host.get('display_name') or '(unnamed)')} | {safe_display(host['ophid'])}")
    # Existing selected mode must never silently become all when reconfiguring.
    previous = ",".join(str(i) for i, h in enumerate(hosts, 1) if h["ophid"] in cfg["ophids"])
    default_selection = "all" if cfg["mode"] == "all" else (previous or None)
    if cfg["mode"] == "selected" and set(cfg["ophids"]) - {h["ophid"] for h in hosts}:
        print("Some previously selected hosts are absent. Review the selection explicitly.")
        default_selection = None
    while True:
        try:
            cfg["mode"], cfg["ophids"] = parse_selection(prompt("Monitor all (including future hosts), or host numbers", default_selection), hosts)
            break
        except CollectorError as exc:
            print(str(exc))
    context_changed = old_regions != (cfg["infoblox_url"], cfg["kentik_region"]) or old_secrets != secrets
    cfg["device_mappings"] = configure_device_mappings(cfg, secrets, hosts, context_changed=context_changed)
    print("Reading the Metrics Endpoint and identifying its OPHID label...")
    client = Client(cfg, secrets["infoblox_token"])
    text, content_type = client.metrics()
    samples = parse_metrics(text, content_type, cfg["max_samples"])
    cfg["ophid_label"] = infer_ophid_label(samples, hosts)
    points, stats = convert(samples, cfg)
    if not points:
        raise CollectorError("No metrics matched the selected hosts. Existing setup has not changed.")
    print(f"Matched {stats['samples_selected']} samples using label {safe_display(cfg['ophid_label'])}.")
    names = sorted({p.measurement.removeprefix("infoblox_source_") for p in points})
    print("Metric names (first 30): " + ", ".join(safe_display(n) for n in names[:30]))
    cfg["metric_include"] = [x.strip() for x in prompt("Metric name patterns, comma-separated (* means all)", ",".join(cfg["metric_include"])).split(",")]
    try:
        cfg["interval_seconds"] = int(prompt("Collection interval in seconds (30-3600)", str(cfg["interval_seconds"])))
    except ValueError:
        raise CollectorError("The interval must be a whole number.") from None
    cfg["collector_id"] = prompt("Collector ID (unique if running multiple collectors)", cfg["collector_id"])
    cfg = validate(cfg)
    if not convert(samples, cfg)[0]:
        raise CollectorError("Metric patterns exclude every selected sample. Existing setup has not changed.")
    save(directory, cfg, secrets)
    print("Saved. Infoblox reads passed. Kentik delivery has not yet been tested.")
    print("Start monitoring: docker compose up -d collector")
    print("After reconfiguration: docker compose restart collector")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Collect Infoblox host metrics for Kentik NMS.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config-dir", default=os.environ.get("COLLECTOR_CONFIG_DIR", "/config"))
    parser.add_argument("--work-dir", default=os.environ.get("COLLECTOR_WORK_DIR", "/tmp/collector"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "run", "collect", "check", "native-preview", "hosts", "catalog", "healthcheck", "validate"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    try:
        if args.command == "setup":
            setup(args.config_dir)
            return 0
        cfg, secrets = load(args.config_dir)
        if args.command == "validate":
            print("Configuration and credential format are valid; no network requests made.")
        elif args.command == "run":
            start(cfg, secrets, args.config_dir, args.work_dir)
        elif args.command == "healthcheck":
            return 0 if healthy(cfg, args.work_dir) else 1
        elif args.command in ("collect", "check", "native-preview"):
            lines, health, errors = collect(cfg, secrets, work_dir=args.work_dir,
                                           update_rates=args.command == "collect")
            for error in errors:
                print(error, file=sys.stderr)
            if args.command == "native-preview":
                sys.stdout.write("".join(line + "\n" for line in lines.splitlines() if line.startswith("/")))
                print(json.dumps({k: health[k] for k in ("native_points", "native_rejected", "native_unmapped")}), file=sys.stderr)
                print("Read-only native preview; no metrics sent and no rate baseline changed. ACK rate requires normal collection.", file=sys.stderr)
                return 0 if health["success"] and health["native_points"] and not health["native_rejected"] else 1
            if args.command == "collect":
                record_health(args.work_dir, health)
                sys.stdout.write(lines)
                # Telegraf must receive the failure metrics even when the API fails.
                return 0
            print(json.dumps(health, indent=2))
            print("Read-only check. No metrics were sent to Kentik.")
            return 0 if health["success"] else 1
        elif args.command == "hosts":
            for host in Client(cfg, secrets["infoblox_token"]).hosts():
                print(f"{safe_display(host['ophid'])}\t{safe_display(host.get('display_name', ''))}")
        elif args.command == "catalog":
            text, content_type = Client(cfg, secrets["infoblox_token"]).metrics()
            samples = parse_metrics(text, content_type, cfg["max_samples"])
            points, stats = convert(samples, cfg)
            points = attribute_devices(points, cfg)
            print(json.dumps({"stats": stats, "measurements": sorted({p.measurement for p in points}),
                              "tag_keys": sorted({k for p in points for k in p.tags})}, indent=2))
        return 0
    except CollectorError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Cancelled; rerun setup in an interactive terminal.", file=sys.stderr)
        return 130
    except (OSError, ValueError, TypeError):
        # Never print raw exceptions: remote content, paths or credentials may be present.
        print("Operation failed. Check configuration, mounted-directory permissions and runtime dependencies.", file=sys.stderr)
        return 1
