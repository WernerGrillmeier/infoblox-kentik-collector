"""Read-only Infoblox transport, bounded and without credential-bearing errors."""

import json
import math
import ssl
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from . import __version__
from .config import CollectorError, atomic_json, identifier


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def retry_delay(value, attempt):
    try:
        delay = float(value)
    except (TypeError, ValueError):
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            delay = 2 ** attempt
    return max(0, delay) if math.isfinite(delay) else 2 ** attempt


class Client:
    def __init__(self, cfg, token, *, opener=None, clock=time.monotonic, sleep=time.sleep, cooldown_path=None):
        self.cfg, self.token = cfg, token
        self.clock, self.sleep = clock, sleep
        self.deadline = clock() + cfg["interval_seconds"] - 10
        self.opener = opener or build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))
        self.cooldown_path = Path(cooldown_path) if cooldown_path else None
        self.cooldown_until = 0
        if self.cooldown_path and self.cooldown_path.exists():
            try:
                state = json.loads(self.cooldown_path.read_text(encoding="utf-8"))
                if state.get("origin") == cfg["infoblox_url"]:
                    self.cooldown_until = float(state["until"])
            except (OSError, ValueError, TypeError, KeyError):
                raise CollectorError("Cannot read the API rate-limit checkpoint.") from None

    def get(self, path, *, params=None, accept="application/json"):
        if path not in ("/api/infra/v1/detail_hosts", "/api/monitoring/v1/metrics"):
            raise CollectorError("Unsupported Infoblox endpoint.")
        if time.time() < self.cooldown_until:
            raise CollectorError("Infoblox Retry-After cooldown is still active; no request sent.")
        url = self.cfg["infoblox_url"] + path
        if params:
            url += "?" + urlencode(params)
        req = Request(url, headers={
            "Authorization": "Token " + self.token,
            "Accept": accept, "User-Agent": "infoblox-kentik-collector/" + __version__,
        }, method="GET")
        for attempt in range(self.cfg["retries"] + 1):
            remaining = self.deadline - self.clock()
            if remaining <= 0:
                raise CollectorError("Infoblox collection exceeded its time budget.")
            delay = 2 ** attempt
            try:
                with self.opener.open(req, timeout=min(remaining, self.cfg["timeout_seconds"])) as response:
                    chunks, size = [], 0
                    while True:
                        if self.clock() >= self.deadline:
                            raise CollectorError("Infoblox collection exceeded its time budget.")
                        chunk = response.read(min(65536, self.cfg["max_response_bytes"] + 1 - size))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > self.cfg["max_response_bytes"]:
                            raise CollectorError("Infoblox response exceeds the configured size limit.")
                    return b"".join(chunks).decode("utf-8"), response.headers.get("Content-Type", "")
            except HTTPError as exc:
                code = exc.code
                delay = retry_delay(exc.headers.get("Retry-After"), attempt)
                exc.close()
                if code == 429:
                    self.cooldown_until = time.time() + delay
                    if self.cooldown_path:
                        atomic_json(self.cooldown_path, {"origin": self.cfg["infoblox_url"], "until": self.cooldown_until})
                if code not in (429, 500, 502, 503, 504):
                    raise CollectorError(f"Infoblox HTTP {code}; check region, API key and read permissions.") from None
                message = f"Infoblox HTTP {code}; temporary failure or rate limit."
            except (URLError, OSError):
                message = "Infoblox connection failed; check DNS, network and trusted TLS certificates."
            except UnicodeError:
                raise CollectorError("Infoblox returned invalid UTF-8.") from None
            if attempt == self.cfg["retries"] or delay >= self.deadline - self.clock():
                raise CollectorError(message)
            self.sleep(delay)
        raise CollectorError("Infoblox request failed.")

    def hosts(self):
        hosts, seen_ids, seen_pages = [], set(), set()
        params = {"_limit": self.cfg["page_size"], "_offset": 0}
        for _ in range(self.cfg["max_pages"]):
            text, _ = self.get("/api/infra/v1/detail_hosts", params=params)
            try:
                data = json.loads(text)
                if not isinstance(data, dict) or "error" in data or "errors" in data:
                    raise ValueError
                # Infoblox can omit the repeated results field on an empty page.
                # Accept only the empty list envelope, not arbitrary/error objects.
                if "results" not in data and set(data) - {"page"}:
                    raise ValueError
                rows = data.get("results", [])
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise ValueError
                page = data.get("page")
                if page is not None and not isinstance(page, dict):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise CollectorError("Unexpected Infoblox host-list response.") from None
            for row in rows:
                ophid = row.get("ophid")
                if not ophid:  # Unregistered hosts have no metrics identity.
                    continue
                if not identifier(ophid) or ophid in seen_ids:
                    raise CollectorError("Invalid or repeated OPHID in host inventory.")
                seen_ids.add(ophid)
                hosts.append(row)
            if page is not None:
                token, offset = page.get("page_token"), page.get("offset")
                if token:
                    if not isinstance(token, str) or len(token) > 8192:
                        raise CollectorError("Invalid inventory pagination token.")
                    params = {"_limit": self.cfg["page_size"], "_page_token": token}
                elif offset is not None:
                    if type(offset) is not int or offset <= params.get("_offset", -1):
                        raise CollectorError("Invalid inventory pagination offset.")
                    params = {"_limit": self.cfg["page_size"], "_offset": offset}
                else:
                    return hosts
            elif rows:
                # With no page metadata, keep going even if the server caps page size.
                params = {"_limit": self.cfg["page_size"], "_offset": params.get("_offset", 0) + len(rows)}
            else:
                return hosts
            signature = tuple(sorted(params.items()))
            if signature in seen_pages:
                raise CollectorError("Repeated inventory pagination cursor.")
            seen_pages.add(signature)
        raise CollectorError("Host inventory exceeded max_pages; no partial inventory exported.")

    def metrics(self):
        return self.get("/api/monitoring/v1/metrics", accept="application/openmetrics-text")
