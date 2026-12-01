"""ACK-derived DHCPv4 leases/second, with a baseline shared by exec polls."""

import hashlib
import json
import math
import os
from contextlib import contextmanager
from pathlib import Path

from .config import CollectorError, atomic_json
from .metrics import Point

ACK = "infoblox_source_onprem_kea_pkt4_ack_sent"
LPS = "infoblox_dhcp_lps"
LPS_FIELD = "leases_per_second"
STATE_VERSION = 2


@contextmanager
def state_lock(path):
    # Kernel locks are released even if a diagnostic/collector process crashes.
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0, 2)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def derive(points, previous, max_gap_ns):
    """Return rates and the next baseline. Never turn unknown intervals into zero."""
    current, rates = {}, []
    for point in sorted(points, key=lambda p: p.timestamp_ns):
        if point.measurement != ACK:
            continue
        value = point.fields["value"]
        if not math.isfinite(value) or value < 0:
            continue
        identity = hashlib.sha256(json.dumps(point.tags, sort_keys=True).encode()).hexdigest()
        old = current.get(identity, previous.get(identity))
        if old is not None:
            elapsed = point.timestamp_ns - old["timestamp_ns"]
            if elapsed <= 0:
                # Replayed/out-of-order source samples must not rewind the baseline.
                current[identity] = old
                continue
            delta = value - old["value"]
            if elapsed <= max_gap_ns and delta >= 0:
                rate = delta * 1_000_000_000 / elapsed
                if math.isfinite(rate):
                    rates.append(Point(LPS, dict(point.tags), {LPS_FIELD: rate}, point.timestamp_ns))
        current[identity] = {"value": value, "timestamp_ns": point.timestamp_ns}
    return rates, current


def read_baselines(path, scope):
    if not path.exists():
        return {}
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["version"] != STATE_VERSION or state["scope"] != scope:
            return {}
        series = state["series"]
        if not isinstance(series, dict):
            raise ValueError
        for key, entry in series.items():
            if not isinstance(key, str) or len(key) != 64:
                raise ValueError
            value, timestamp = entry["value"], entry["timestamp_ns"]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError
            if type(timestamp) is not int or not 0 < timestamp < 2**63:
                raise ValueError
        return series
    except (ValueError, KeyError, TypeError, OverflowError):
        # Corrupt transient state warms up again; it must not fabricate a rate.
        return {}


def dhcp_rates(points, cfg, work_dir):
    directory = Path(work_dir)
    scope = hashlib.sha256(json.dumps([cfg["infoblox_url"], cfg["collector_id"],
                                      cfg["ophid_label"]]).encode()).hexdigest()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with state_lock(directory / "dhcp-rates.lock"):
            path = directory / "dhcp-rates.json"
            previous = read_baselines(path, scope)
            rates, current = derive(points, previous, cfg["interval_seconds"] * 3 * 1_000_000_000)
            atomic_json(path, {"version": STATE_VERSION, "scope": scope, "series": current})
        return rates
    except OSError:
        raise CollectorError("Cannot update DHCP rate state; check runtime directory access or overlapping polls.") from None
