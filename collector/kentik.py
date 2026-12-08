"""Setup-only Kentik inventory reads and conservative device suggestions."""

import ipaddress
import json
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener

from . import __version__
from .api import NoRedirect
from .config import CollectorError, device_name, identifier

DEVICE_URLS = {
    region: f"https://grpc.api.kentik.{suffix}/device/v202504beta2/device"
    for region, suffix in (("us", "com"), ("eu", "eu"))
}


def normalized_ip(value):
    try:
        return str(ipaddress.ip_address(value)) if isinstance(value, str) else None
    except ValueError:
        return None


class KentikClient:
    def __init__(self, cfg, secrets, *, opener=None, clock=time.monotonic):
        self.cfg, self.secrets, self.clock = cfg, secrets, clock
        self.opener = opener or build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def devices(self):
        """ListDevices has no pagination; reject incomplete/oversized responses."""
        request = Request(DEVICE_URLS[self.cfg["kentik_region"]], method="GET", headers={
            "X-CH-Auth-Email": self.secrets["kentik_email"],
            "X-CH-Auth-API-Token": self.secrets["kentik_token"],
            "Accept": "application/json",
            "User-Agent": "infoblox-kentik-collector/" + __version__,
        })
        deadline = self.clock() + self.cfg["timeout_seconds"]
        try:
            with self.opener.open(request, timeout=self.cfg["timeout_seconds"]) as response:
                chunks, size = [], 0
                while True:
                    if self.clock() >= deadline:
                        raise CollectorError("Kentik inventory read exceeded its time budget.")
                    chunk = response.read(min(65536, self.cfg["max_response_bytes"] + 1 - size))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.cfg["max_response_bytes"]:
                        raise CollectorError("Kentik inventory exceeds max_response_bytes.")
                    chunks.append(chunk)
            payload = json.loads(b"".join(chunks).decode("utf-8"))
        except HTTPError as exc:
            code = exc.code
            exc.close()
            raise CollectorError(f"Kentik HTTP {code}; check region, email, token and admin.device:read permission. "
                                 "Existing setup has not changed; rerun setup to retry or skip mapping.") from None
        except (URLError, OSError):
            raise CollectorError("Kentik inventory connection failed; check network and trusted TLS certificates. "
                                 "Existing setup has not changed.") from None
        except (ValueError, UnicodeError):
            raise CollectorError("Cannot parse Kentik device inventory.") from None
        return parse_devices(payload)


def parse_devices(payload):
    if (not isinstance(payload, dict) or set(payload) - {"devices", "invalidCount"} or
            type(payload.get("invalidCount", 0)) is not int or payload.get("invalidCount", 0) != 0):
        raise CollectorError("Unexpected or incomplete Kentik device-list response.")
    # Protobuf JSON may omit an empty repeated field.
    rows = payload.get("devices", [])
    if not isinstance(rows, list) or len(rows) > 10000:
        raise CollectorError("Invalid Kentik device list or more than 10000 devices.")
    devices, seen = [], set()
    for row in rows:
        if (not isinstance(row, dict) or not identifier(row.get("id")) or
                not device_name(row.get("deviceName")) or row["id"] in seen):
            raise CollectorError("Invalid or repeated Kentik device identity.")
        seen.add(row["id"])
        nms = row.get("nms") or {}
        addresses = row.get("sendingIps") or []
        if not isinstance(nms, dict) or not isinstance(addresses, list):
            raise CollectorError("Invalid Kentik device address metadata.")
        ips = {ip for value in [nms.get("ipAddress"), *addresses] if (ip := normalized_ip(value))}
        devices.append({"device_id": row["id"], "device_name": row["deviceName"],
                        "ips": sorted(ips), "nms": bool(nms)})
    return sorted(devices, key=lambda d: (d["device_name"].casefold(), d["device_id"]))


def candidates(host, devices):
    """No fuzzy/short-name matches, DNS lookups, or shared NAT-address matches."""
    name = str(host.get("display_name") or "").casefold().rstrip(".")
    address = normalized_ip(host.get("ip_address"))
    return [d for d in devices if
            (name and name == d["device_name"].casefold().rstrip(".")) or
            (address and address in d["ips"])]
