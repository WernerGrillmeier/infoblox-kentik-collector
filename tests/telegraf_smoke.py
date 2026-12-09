"""Exercise the real Telegraf exec/parser/HTTP path against a loopback receiver."""

import argparse
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from collector.config import KENTIK_ENDPOINTS, validate
from collector.runtime import telegraf_config


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--telegraf", default=shutil.which("telegraf"))
    args = parser.parse_args()
    if not args.telegraf:
        raise SystemExit("Telegraf is required for this integration test.")
    received = []

    class Receiver(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((dict(self.headers), data.decode()))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as d:
            secrets = {"infoblox_token": "fixture", "kentik_email": "test@example.invalid", "kentik_token": "fixture-token"}
            config = telegraf_config(validate({}), secrets, python=sys.executable)
            old_command = f'"{sys.executable}" -m collector --config-dir "/config" collect'
            command = f'"{sys.executable}" "{Path(__file__).parent / "emit_fixture.py"}"'
            config = config.replace(json.dumps(old_command), json.dumps(command))
            config = config.replace(KENTIK_ENDPOINTS["us"], f"http://127.0.0.1:{server.server_port}/metrics")
            path = Path(d) / "telegraf.conf"
            path.write_text(config, encoding="utf-8")
            result = subprocess.run([args.telegraf, "--config", str(path), "--once"], capture_output=True, text=True, timeout=60)
            if result.returncode:
                print(result.stderr, file=sys.stderr)  # Only synthetic credentials in this test.
                raise AssertionError("Telegraf smoke run failed")
            assert received, "No HTTP request received"
            headers, _ = received[0]
            normalized = {k.lower(): v for k, v in headers.items()}
            assert normalized["x-ch-auth-email"] == secrets["kentik_email"]
            assert normalized["x-ch-auth-api-token"] == secrets["kentik_token"]
            body = "\n".join(item[1] for item in received)
            assert "infoblox_source_example_cpu_ratio" in body
            assert "ophid=host-a" in body and "ophid=host-b" not in body
            assert "infoblox_host_status" in body
            assert "infoblox_service_status" in body
            assert "example_tenant_total" not in body
            assert "infoblox_escape_test" in body
            assert 'value=1.25' in body
            assert secrets["kentik_token"] not in body
            assert "infoblox_dhcp_lps" in body and "leases_per_second=0.06666666666666667" in body
            native = [line for line in body.splitlines() if line.startswith('/')]
            assert len(native) == 6
            cpu = next(line for line in native if line.startswith('/system/cpus/summary,'))
            assert 'utilization=7i' in cpu
            system = next(line for line in native if line.startswith('/devices/infoblox/system,'))
            assert 'cpu-usage=7i' in system and 'memory-usage=25i' in system
            dns = next(line for line in native if line.startswith('/devices/infoblox/dns,'))
            assert 'query-rate=4i' in dns
            dhcp = next(line for line in native if line.startswith('/devices/infoblox/dhcp/ipv4,'))
            assert 'acks-counter=102i' in dhcp and 'acks-rate=0.06666666666666667' in dhcp
            assert len([line for line in body.splitlines() if line]) == 19
            mapped = [line for line in body.splitlines() if ',ophid=host-a' in line]
            assert len(mapped) == 12
            for line in mapped + native:
                assert ',device_id=101,' in line
                assert r',device_name=DNS\ Paris\,\ rack\=1,' in line
            other = next(line for line in body.splitlines() if line.startswith('infoblox_escape_test,'))
            assert 'device_id=' not in other and 'device_name=' not in other
            print("PASS: real Telegraf parsed 19 fixture points, preserved native INT/FLOAT types and device labels, and sent the Kentik headers over HTTP.")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
