import contextlib
import io
import json
import math
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from prometheus_client.samples import Sample

from collector.api import Client, NoRedirect, retry_delay
from collector.cli import main, parse_selection, safe_display, secret_prompt, setup
from collector.config import CollectorError, load, save, validate, validate_secrets
from collector.metrics import Point, convert, infer_ophid_label, inventory_points, parse_metrics
from collector.runtime import collect, healthy, record_health, telegraf_config

FIXTURES = Path(__file__).parent / "fixtures"
HOST_RESPONSE = json.loads((FIXTURES / "hosts.json").read_text())
HOSTS = HOST_RESPONSE["results"]
METRICS = (FIXTURES / "metrics.prom").read_text()
SECRETS = {"infoblox_token": "fixture-infoblox-secret", "kentik_email": "test@example.invalid", "kentik_token": "fixture-kentik-secret"}


def cfg(**kwargs):
    return validate(kwargs)


class Response(io.BytesIO):
    def __init__(self, value, content_type="application/json"):
        super().__init__(value.encode() if isinstance(value, str) else value)
        self.headers = {"Content-Type": content_type}


class Opener:
    def __init__(self, *items):
        self.items, self.requests = list(items), []

    def open(self, request, timeout):
        self.requests.append(request)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FixtureClient:
    def hosts(self):
        return HOSTS

    def metrics(self):
        return METRICS, "application/openmetrics-text"


class ConfigTests(unittest.TestCase):
    def test_roundtrip_secret_rotation_and_portability(self):
        with tempfile.TemporaryDirectory() as d:
            first = save(d, cfg(mode="selected", ophids=["host-a"]), SECRETS)
            self.assertEqual(load(d)[1], SECRETS)
            self.assertNotIn(SECRETS["kentik_token"], (Path(d) / "config.json").read_text())
            save(d, cfg(), {**SECRETS, "kentik_token": "rotated"})
            self.assertFalse((Path(d) / ".secrets" / first["secrets_file"]).exists())
            self.assertEqual(len(list((Path(d) / ".secrets").iterdir())), 1)

    def test_invalid_selection_rejected(self):
        for value in [dict(mode="selected"), dict(mode="all", ophids=["a"]), dict(mode="selected", ophids=["a", "a"]), dict(ophids="all")]:
            with self.subTest(value=value), self.assertRaises(CollectorError):
                cfg(**value)

    def test_url_credentials_and_insecure_urls_rejected(self):
        for url in ["http://example.org", "https://token@example.org", "https://example.org/api", "https://example.org?token=x", "https://example.org\n"]:
            with self.subTest(url=url), self.assertRaises(CollectorError):
                cfg(infoblox_url=url)

    def test_path_traversal_and_unknown_keys(self):
        for value in [dict(secrets_file="../secret.json"), dict(unknown=True), dict(interval_seconds=True), dict(retries=100)]:
            with self.subTest(value=value), self.assertRaises(CollectorError):
                cfg(**value)

    def test_secret_injection_rejected_without_echo(self):
        for value in ['secret\r\nX-Header:bad', 'secret"toml', '${ENV}', 'Token secret']:
            with self.assertRaises(CollectorError) as error:
                validate_secrets({**SECRETS, "kentik_token": value})
            self.assertNotIn(value, str(error.exception))

    def test_save_failure_preserves_previous_configuration(self):
        with tempfile.TemporaryDirectory() as d:
            save(d, cfg(), SECRETS)
            with patch("collector.config.os.replace", side_effect=OSError("failed")):
                with self.assertRaises(OSError):
                    save(d, cfg(), {**SECRETS, "kentik_token": "new"})
            self.assertEqual(load(d)[1], SECRETS)


class TransportTests(unittest.TestCase):
    def test_auth_and_no_redirects(self):
        op = Opener(Response("ok"))
        client = Client(cfg(), SECRETS["infoblox_token"], opener=op)
        self.assertEqual(client.metrics()[0], "ok")
        self.assertEqual(op.requests[0].get_method(), "GET")
        self.assertEqual(op.requests[0].get_header("Authorization"), "Token " + SECRETS["infoblox_token"])
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.invalid"))

    def test_http_errors_do_not_expose_body_or_token(self):
        error = HTTPError("https://example.invalid", 403, SECRETS["infoblox_token"], {}, io.BytesIO(b"sensitive body"))
        with self.assertRaises(CollectorError) as caught:
            Client(cfg(), "token", opener=Opener(error)).metrics()
        self.assertIn("403", str(caught.exception))
        self.assertNotIn("fixture", str(caught.exception))

    def test_rate_limit_retry(self):
        error = HTTPError("https://example.invalid", 429, "limited", {"Retry-After": "2"}, None)
        delays = []
        op = Opener(error, Response("ok"))
        self.assertEqual(Client(cfg(), "x", opener=op, sleep=delays.append).metrics()[0], "ok")
        self.assertEqual(delays, [2])

    def test_long_retry_after_not_ignored(self):
        error = HTTPError("https://example.invalid", 429, "limited", {"Retry-After": "900"}, None)
        with self.assertRaises(CollectorError):
            Client(cfg(), "x", opener=Opener(error), sleep=lambda _: self.fail("must not sleep")).metrics()

    def test_rate_limit_survives_next_exec_collection(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rate-limit.json"
            error = HTTPError("https://example.invalid", 429, "limited", {"Retry-After": "900"}, None)
            with self.assertRaises(CollectorError):
                Client(cfg(), "x", opener=Opener(error), cooldown_path=path).metrics()
            op = Opener()
            with self.assertRaisesRegex(CollectorError, "cooldown"):
                Client(cfg(), "x", opener=op, cooldown_path=path).metrics()
            self.assertFalse(op.requests)

    def test_nonfinite_retry_after_uses_bounded_default(self):
        self.assertEqual(retry_delay("inf", 2), 4)
        self.assertEqual(retry_delay("nan", 2), 4)

    def test_network_failure_is_bounded_and_redacted(self):
        errors = [URLError("credential-do-not-log") for _ in range(3)]
        op = Opener(*errors)
        with self.assertRaises(CollectorError) as caught:
            Client(cfg(), "x", opener=op, sleep=lambda _: None).metrics()
        self.assertEqual(len(op.requests), 3)
        self.assertNotIn("credential", str(caught.exception))

    def test_response_size_bound(self):
        with self.assertRaises(CollectorError):
            Client(cfg(max_response_bytes=1024), "x", opener=Opener(Response("x" * 1025))).metrics()

    def test_cursor_pagination(self):
        op = Opener(Response(json.dumps({"results": [HOSTS[0]], "page": {"page_token": "next"}})),
                    Response(json.dumps({"results": [HOSTS[1]], "page": {"page_token": None}})))
        self.assertEqual(len(Client(cfg(), "x", opener=op).hosts()), 2)
        self.assertIn("_page_token=next", op.requests[1].full_url)
        self.assertNotIn("_offset", op.requests[1].full_url)

    def test_server_capped_page_without_metadata(self):
        op = Opener(Response(json.dumps({"results": [HOSTS[0]]})), Response(json.dumps({"results": [HOSTS[1]]})), Response('{"results": []}'))
        self.assertEqual(len(Client(cfg(), "x", opener=op).hosts()), 2)
        self.assertIn("_offset=1", op.requests[1].full_url)

    def test_inventory_44_hosts_then_omitted_results(self):
        hosts = [{**HOSTS[0], "ophid": f"host-{i}"} for i in range(44)]
        op = Opener(Response(json.dumps({"results": hosts})), Response('{}'))
        self.assertEqual(Client(cfg(), "x", opener=op).hosts(), hosts)
        self.assertEqual(len(op.requests), 2)
        self.assertIn("_offset=44", op.requests[1].full_url)

    def test_empty_inventory_with_omitted_results(self):
        for empty in ({}, {"page": None}, {"page": {}}, {"page": {"offset": None}}):
            with self.subTest(empty=empty):
                op = Opener(Response(json.dumps(empty)))
                self.assertEqual(Client(cfg(), "x", opener=op).hosts(), [])
                self.assertEqual(len(op.requests), 1)

    def test_bad_inventory_envelopes_never_return_partial_hosts(self):
        for bad in ([], None, {"result": []}, {"error": "private detail"},
                    {"errors": []}, {"results": [], "error": "private detail"},
                    {"results": None}, {"results": {}}, {"results": [None]},
                    {"page": "private detail"}):
            with self.subTest(bad=bad):
                op = Opener(Response(json.dumps({"results": [HOSTS[0]]})),
                            Response(json.dumps(bad)))
                with self.assertRaisesRegex(CollectorError, "Unexpected Infoblox host-list") as caught:
                    Client(cfg(), "x", opener=op).hosts()
                self.assertNotIn("private detail", str(caught.exception))

    def test_repeated_page_refuses_partial_inventory(self):
        op = Opener(Response(json.dumps({"results": [HOSTS[0]]})), Response(json.dumps({"results": [HOSTS[0]]})))
        with self.assertRaises(CollectorError):
            Client(cfg(), "x", opener=op).hosts()

    def test_page_limit(self):
        op = Opener(Response(json.dumps({"results": [HOSTS[0]], "page": {"page_token": "next"}})))
        with self.assertRaises(CollectorError):
            Client(cfg(max_pages=1), "x", opener=op).hosts()

    def test_only_fixed_read_endpoints(self):
        with self.assertRaises(CollectorError):
            Client(cfg(), "x").get("/api/infra/v1/hosts/delete")


class MetricTests(unittest.TestCase):
    def setUp(self):
        self.samples = parse_metrics(METRICS, "application/openmetrics-text", 100)

    def test_exact_host_selection_and_unattributed_drop(self):
        points, stats = convert(self.samples, cfg(mode="selected", ophids=["host-a"]))
        self.assertEqual(len(points), 3)
        self.assertEqual({p.tags["ophid"] for p in points}, {"host-a"})
        self.assertEqual(stats["samples_unattributed"], 1)

    def test_all_includes_new_hosts_without_inventory_dependency(self):
        samples = self.samples + [Sample("future_metric", {"ophid": "new-host"}, 1)]
        points, _ = convert(samples, cfg())
        self.assertIn("new-host", {p.tags["ophid"] for p in points})

    def test_labels_preserved_without_collision(self):
        points, _ = convert(self.samples, cfg())
        cpu = [p for p in points if p.measurement.endswith("cpu_ratio") and p.tags["ophid"] == "host-a"]
        self.assertEqual({p.tags["ib_cpu"] for p in cpu}, {"0", "1"})

    def test_histograms_preserve_buckets(self):
        text = '# TYPE latency histogram\nlatency_bucket{ophid="a",le="1"} 3\nlatency_bucket{ophid="a",le="+Inf"} 4\nlatency_sum{ophid="a"} 2.5\nlatency_count{ophid="a"} 4\n# EOF\n'
        points, _ = convert(parse_metrics(text, "application/openmetrics-text", 20), cfg())
        self.assertEqual(len(points), 4)
        self.assertEqual({p.tags.get("ib_le") for p in points}, {"1", "+Inf", None})

    def test_prometheus_timestamp_milliseconds_and_openmetrics_seconds(self):
        for text, ct in [('m{ophid="a"} 1 1767225600000\n', 'text/plain'), ('# TYPE m gauge\nm{ophid="a"} 1 1767225600\n# EOF\n', 'application/openmetrics-text')]:
            point = convert(parse_metrics(text, ct, 20), cfg())[0][0]
            self.assertEqual(point.timestamp_ns, 1767225600000000000)

    def test_missing_timestamp_uses_collection_time(self):
        points, _ = convert(self.samples, cfg(), now_ns=1767225600000000000)
        self.assertEqual(points[0].timestamp_ns, 1767225600000000000)

    def test_openmetrics_nanoseconds_are_not_rounded_through_float(self):
        text = '# TYPE m gauge\nm{ophid="a"} 1 1767225600.123456789\n# EOF\n'
        point = convert(parse_metrics(text, "application/openmetrics-text", 20), cfg())[0][0]
        self.assertEqual(point.timestamp_ns, 1767225600123456789)

    def test_openmetrics_scientific_timestamp_variants_preserve_nanoseconds(self):
        for timestamp in ["1.796134839123456789e+09", "1.796134839123456789E9", "1796134839123456789e-9"]:
            with self.subTest(timestamp=timestamp):
                raw = f'm{{ophid="a",note="space 1.796134839e+09 and \\\"quote\\\""}} 1e2 {timestamp}\n# EOF\n'
                point = convert(parse_metrics(raw, "application/openmetrics-text", 20), cfg())[0][0]
                self.assertEqual(point.timestamp_ns, 1796134839123456789)
                self.assertEqual(point.fields["value"], 100)
                self.assertEqual(point.tags["ib_note"], 'space 1.796134839e+09 and "quote"')

    def test_openmetrics_scientific_timestamps_with_exemplars(self):
        raw = ('# TYPE m counter\nm_total{ophid="a"} 3 1.796134839e+09 '
               '# {trace_id="abc"} 2 1796134838\n# EOF\n')
        point = convert(parse_metrics(raw, "application/openmetrics-text", 20), cfg())[0][0]
        self.assertEqual(point.timestamp_ns, 1796134839000000000)

    def test_openmetrics_extreme_timestamp_exponents_are_bounded(self):
        for timestamp in ["1.796134839e+999999", "1.796134839e-999999"]:
            with self.subTest(timestamp=timestamp), self.assertRaises(CollectorError):
                parse_metrics(f'm{{ophid="a"}} 1 {timestamp}\n# EOF\n', "application/openmetrics-text", 20)

    def test_nonfinite_values_omitted(self):
        points, stats = convert([Sample("m", {"ophid": "a"}, n) for n in [math.nan, math.inf, -math.inf]], cfg())
        self.assertFalse(points)
        self.assertEqual(stats["samples_nonfinite"], 3)

    def test_metric_filters(self):
        points, _ = convert(self.samples, cfg(metric_include=["example_*"], metric_exclude=["*_cpu_*"]))
        self.assertEqual(len(points), 2)

    def test_duplicate_identity_rejected(self):
        with self.assertRaises(CollectorError):
            convert([self.samples[0], self.samples[0]], cfg())

    def test_parse_limit_and_malformed_text(self):
        for text, limit in [(METRICS, 1), ('m{bad="unterminated} 1', 100), ('<html>login required</html>', 100)]:
            with self.assertRaises(CollectorError):
                parse_metrics(text, "text/plain", limit)

    def test_label_inference_uses_actual_ophids(self):
        self.assertEqual(infer_ophid_label(self.samples, HOSTS), "ophid")
        self.assertEqual(infer_ophid_label([Sample("m", {"onprem_id": "host-a"}, 1)], HOSTS), "onprem_id")
        with self.assertRaises(CollectorError):
            infer_ophid_label([Sample("m", {"name": "Example DNS server"}, 1)], HOSTS)

    def test_line_protocol_escaping(self):
        text = Point("a b,c", {"tag": "value, with=separator"}, {"n": 2}, 123).line()
        self.assertEqual(text, 'a\\ b\\,c,tag=value\\,\\ with\\=separator n=2i 123')
        with self.assertRaises(CollectorError):
            Point("metric", {"tag": "line\nbreak"}, {"n": 1}, 123).line()

    def test_disconnect_separate_from_last_known_online(self):
        points = inventory_points(HOSTS, cfg(), time.time_ns())
        host = next(p for p in points if p.measurement == "infoblox_host_status" and p.tags["ophid"] == "host-b")
        self.assertEqual(host.fields["state_online"], 1)
        self.assertEqual(host.fields["disconnected"], 1)

    def test_missing_status_is_unknown_not_healthy(self):
        point = inventory_points([{"ophid": "a"}], cfg(), time.time_ns())[0]
        self.assertEqual(point.fields["state_unknown"], 1)
        self.assertNotIn("disconnected", point.fields)


class RuntimeTests(unittest.TestCase):
    def test_collection_contains_operational_and_protocol_data(self):
        lines, health, errors = collect(cfg(), SECRETS, client=FixtureClient())
        self.assertEqual(health["success"], 1)
        self.assertFalse(errors)
        self.assertIn("service_type=dfp", lines)
        self.assertIn("infoblox_source_example_dns_queries_total", lines)
        self.assertNotIn(SECRETS["infoblox_token"], lines)

    def test_metrics_failure_keeps_inventory_and_failure_signal(self):
        client = FixtureClient()
        client.metrics = lambda: (_ for _ in ()).throw(CollectorError("Infoblox HTTP 403"))
        lines, health, errors = collect(cfg(), SECRETS, client=client)
        self.assertEqual(health["success"], 0)
        self.assertIn("infoblox_host_status", lines)
        self.assertIn("metrics_ok=0i", lines)
        self.assertTrue(errors)

    def test_missing_selected_host_does_not_expand_scope(self):
        lines, health, _ = collect(cfg(mode="selected", ophids=["absent"]), SECRETS, client=FixtureClient())
        self.assertEqual(health["hosts_missing"], 1)
        self.assertEqual(health["success"], 0)
        self.assertNotIn("ophid=host-a", lines)

    def test_telegraf_config_is_valid_toml_for_both_regions(self):
        for region in ["us", "eu"]:
            parsed = tomllib.loads(telegraf_config(cfg(kentik_region=region), SECRETS))
            self.assertEqual(parsed["outputs"]["http"][0]["data_format"], "influx")
            self.assertEqual(parsed["outputs"]["http"][0]["headers"]["X-CH-Auth-API-Token"], SECRETS["kentik_token"])
            self.assertNotIn("insecure_skip_verify", str(parsed))

    def test_health_is_persistent_within_runtime_but_expires(self):
        with tempfile.TemporaryDirectory() as d:
            record_health(d, {"success": 1})
            self.assertTrue(healthy(cfg(), d))
            with patch("collector.runtime.time.time", return_value=time.time() + 1000):
                self.assertFalse(healthy(cfg(), d))
            record_health(d, {"success": 0})
            self.assertFalse(healthy(cfg(), d))

    def test_setup_wizard_saves_exact_selection_and_never_echoes_tokens(self):
        answers = ["us", "eu", SECRETS["kentik_email"], "1", "n", "*", "60", "test-collector"]
        with tempfile.TemporaryDirectory() as d, patch("collector.cli.Client", return_value=FixtureClient()), patch("builtins.input", side_effect=answers), patch("getpass.getpass", side_effect=[SECRETS["infoblox_token"], SECRETS["kentik_token"]]), contextlib.redirect_stdout(io.StringIO()) as out:
            setup(d)
            saved, credentials = load(d)
            self.assertEqual(saved["ophids"], ["host-a"])
            self.assertEqual(saved["kentik_region"], "eu")
            self.assertEqual(credentials, SECRETS)
            self.assertNotIn(SECRETS["infoblox_token"], out.getvalue())
            self.assertNotIn(SECRETS["kentik_token"], out.getvalue())

    def test_selection_rejects_bad_indices(self):
        for value in ["", "0", "3", "1,1", "-1", "abc"]:
            with self.assertRaises(CollectorError):
                parse_selection(value, HOSTS)
        self.assertEqual(parse_selection("all", HOSTS), ("all", []))

    def test_control_characters_not_printed(self):
        self.assertNotIn("\x1b", safe_display("server\x1b[31m"))

    def test_check_does_not_send_and_returns_failure(self):
        with tempfile.TemporaryDirectory() as d:
            save(d, cfg(), SECRETS)
            with patch("collector.cli.collect", return_value=("", {"success": 0}, [])), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["--config-dir", d, "check"]), 1)
            self.assertIn("No metrics were sent", out.getvalue())


if __name__ == "__main__":
    unittest.main()
