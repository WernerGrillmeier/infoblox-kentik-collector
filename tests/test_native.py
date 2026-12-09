"""Native schema, identity, numeric semantics and runtime regression tests."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector.cli import main
from collector.config import CollectorError, save, validate
from collector.metrics import Point, convert, inventory_points, parse_metrics
from collector.native import CPU, DHCP, DNS, SERVICE, SYSTEM, native_points
from collector.runtime import collect
from test_collector import HOSTS, SECRETS, FixtureClient

NOW = 1_800_000_000_000_000_000
BINDING = {"host-a": {"device_id": "101", "device_name": "DNS Paris, rack=1"}}


def config(**extra):
    return validate({"device_mappings": BINDING, **extra})


def source(name, value, timestamp=NOW, **tags):
    return Point("infoblox_source_" + name,
                 {"ophid": "host-a", "collector_id": "fixture", "ib_ophid": "host-a", **tags},
                 {"value": value}, timestamp)


def fields(points, measurement):
    return [p.fields for p in points if p.measurement == measurement]


class NativeTests(unittest.TestCase):
    def test_reported_cpu_metadata_shape_survives_parser_and_native_conversion(self):
        # Synthetic identities, with values/ages from the reported regression.
        for value, age in [(6.31, 22.4), (10.62, 27.4), (7.99, 57.4),
                           (8.74, 39.4), (2.45, 90.4), (12.07, 45.4)]:
            timestamp = NOW - int(age * 1_000_000_000)
            raw = (f'onprem_host_cpu_percentage_combined{{ophid="host-a",host="fixture",'
                   f'host_id="fixture-id",pool_id="fixture-pool"}} {value}\n# EOF\n')
            original, _ = convert(parse_metrics(raw, "application/openmetrics-text", 100), config(), timestamp)
            lines_before = [p.line() for p in original]
            result, stats = native_points(original, config(), NOW)
            self.assertEqual(stats["native_rejected"], 0)
            self.assertEqual(len(result), 2)
            cpu = next(p for p in result if p.measurement == CPU)
            self.assertEqual(cpu.fields["utilization"], int(value + 0.5))
            self.assertEqual(cpu.tags, {**BINDING["host-a"], "origin": "infoblox-api"})
            self.assertEqual(cpu.timestamp_ns, timestamp)
            self.assertEqual([p.line() for p in original], lines_before)

    def test_host_metadata_does_not_merge_distinct_series_or_memory_pairs(self):
        first = source("onprem_named_qps", 10, ib_host_id="h1", ib_pool_id="p1")
        for tags in [dict(ib_host_id="h2", ib_pool_id="p1"),
                     dict(ib_host_id="h1", ib_pool_id="p2")]:
            result, stats = native_points([first, source("onprem_named_qps", 20, **tags)], config(), NOW)
            self.assertEqual(result, [])
            self.assertEqual(stats["native_rejected"], 1)
            used = source("onprem_host_memory_usage_used", 256, ib_host_id="h1", ib_pool_id="p1")
            total = source("onprem_host_memory_usage_total", 1024, **tags)
            self.assertEqual(native_points([used, total], config(), NOW)[0], [])

    def test_cpu_percent_rounding_native_identity_and_original_unchanged(self):
        original = source("onprem_host_cpu_percentage_combined", 6.66)
        before = original.line()
        points, stats = native_points([original], config(), NOW)
        self.assertEqual(fields(points, CPU), [{"utilization": 7}])
        self.assertEqual(fields(points, SYSTEM), [{"cpu-usage": 7}])
        self.assertEqual(stats["native_points"], 2)
        for p in points:
            self.assertEqual(p.tags, {**BINDING["host-a"], "origin": "infoblox-api"})
            self.assertEqual(p.timestamp_ns, NOW)
            self.assertIn("=7i ", p.line())
        self.assertEqual(original.line(), before)
        for value, expected in [(0, 0), (0.49, 0), (0.5, 1), (100, 100)]:
            result, _ = native_points([source("onprem_host_cpu_percentage_combined", value)], config(), NOW)
            self.assertEqual(fields(result, CPU), [{"utilization": expected}])

    def test_memory_ratio_requires_coherent_pair(self):
        used = source("onprem_host_memory_usage_used", 256)
        total = source("onprem_host_memory_usage_total", 1024)
        result, _ = native_points([used, total], config(), NOW)
        self.assertEqual(fields(result, SYSTEM), [{"memory-usage": 25}])
        for bad in [[], [source("onprem_host_memory_usage_total", 0)],
                    [source("onprem_host_memory_usage_total", 100)],
                    [source("onprem_host_memory_usage_total", 1024, NOW - 1)],
                    [source("onprem_host_memory_usage_total", 1024, ib_host="other")],
                    [total, total]]:
            result, stats = native_points([used, *bad], config(), NOW)
            self.assertEqual(result, [])
            self.assertEqual(stats["native_rejected"], 1)

    def test_counter_rate_and_qps_use_actual_schema_types(self):
        points = [source("onprem_named_qps", 3.6), source("onprem_kea_pkt4_ack_sent", 50000),
                  source("onprem_kea_pkt4_offer_sent", 30000)]
        points.append(Point("infoblox_dhcp_lps", points[-1].tags,
                            {"leases_per_second": 2 / 30}, NOW))
        result, _ = native_points(points, config(), NOW)
        self.assertEqual(fields(result, DNS), [{"query-rate": 4}])
        self.assertEqual(fields(result, DHCP), [{"acks-counter": 50000, "offers-counter": 30000,
                                                "acks-rate": 2 / 30}])
        line = next(p.line() for p in result if p.measurement == DHCP)
        self.assertIn("acks-counter=50000i", line)
        self.assertIn("acks-rate=0.06666666666666667", line)
        self.assertNotIn("acks=", line)

    def test_invalid_or_inexact_counters_never_coerced(self):
        for value in [-1, 1.5, 2**53, float("nan"), float("inf"), True]:
            result, stats = native_points([source("onprem_kea_pkt4_ack_sent", value)], config(), NOW)
            self.assertEqual(result, [])
            self.assertEqual(stats["native_rejected"], 1)
        for value in [-1, 100.1, float("nan"), float("inf")]:
            self.assertEqual(native_points([source("onprem_host_cpu_percentage_combined", value)], config(), NOW)[0], [])

    def test_unmapped_disabled_and_unknown_sources(self):
        point = source("onprem_named_qps", 10)
        self.assertEqual(native_points([point], config(native_metrics=False), NOW)[0], [])
        result, stats = native_points([point], config(device_mappings={}), NOW)
        self.assertEqual(result, [])
        self.assertEqual(stats["native_unmapped"], 1)
        self.assertEqual(stats["native_rejected"], 0)
        for name in ["ddi_dns_ddns_updates_total", "onprem_named_success_queries_total",
                     "onprem_kea_pkt4_received", "onprem_host_cpu_percentage"]:
            self.assertEqual(native_points([source(name, 10)], config(), NOW)[0], [])
        with self.assertRaises(CollectorError):
            config(native_metrics="false")

    def test_ambiguous_series_and_unknown_dimensions_never_collapsed(self):
        point = source("onprem_named_qps", 10)
        for candidates in [[point, source("onprem_named_qps", 20, ib_host="second")],
                           [point, source("onprem_named_qps", 20, NOW - 1)],
                           [source("onprem_named_qps", 10, ib_view="internal")],
                           [source("onprem_kea_pkt4_ack_sent", 10, ib_subnet="1")]]:
            result, stats = native_points(candidates, config(), NOW)
            self.assertEqual(result, [])
            self.assertEqual(stats["native_rejected"], 1)

    def test_stale_or_future_samples_not_retimestamped(self):
        for timestamp in [NOW + 1, NOW - 301_000_000_000]:
            result, stats = native_points([source("onprem_named_qps", 10, timestamp)], config(), NOW)
            self.assertEqual(result, [])
            self.assertEqual(stats["native_rejected"], 1)

    def test_service_lifecycle_enum_and_stable_unique_name(self):
        points = inventory_points(HOSTS, config(), NOW)
        result, _ = native_points(points, config(), NOW)
        services = [p for p in result if p.measurement == SERVICE]
        self.assertEqual({p.tags["name"]: p.fields["status"] for p in services},
                         {"infra/service/fixture-dns": 1, "infra/service/fixture-dhcp": 4})
        for state, expected in [("error", 3), ("starting", 5), ("stopping", 5), ("unknown", 5)]:
            point = Point("infoblox_service_status", {"ophid": "host-a", "service_id": "service-id"},
                          {"state_" + state: 1}, NOW)
            result, _ = native_points([point], config(), NOW)
            self.assertEqual(fields(result, SERVICE), [{"status": expected}])

    def test_selection_and_filters_run_before_native_conversion(self):
        raw = 'onprem_named_qps{ophid="host-a"} 10\nonprem_named_qps{ophid="host-b"} 20\n# EOF\n'
        cfg = config(mode="selected", ophids=["host-a"])
        points, _ = convert(parse_metrics(raw, "application/openmetrics-text", 100), cfg, NOW)
        self.assertEqual(len(native_points(points, cfg, NOW)[0]), 1)
        cfg = config(metric_exclude=["onprem_named_*"])
        points, _ = convert(parse_metrics(raw, "application/openmetrics-text", 100), cfg, NOW)
        self.assertEqual(native_points(points, cfg, NOW)[0], [])

    def test_runtime_keeps_legacy_and_reports_rejected_aliases(self):
        class Client(FixtureClient):
            def metrics(self):
                return 'onprem_named_qps{ophid="host-a",view="private"} 10\n# EOF\n', "application/openmetrics-text"
        lines, health, errors = collect(config(), SECRETS, client=Client(), update_rates=False)
        self.assertIn("infoblox_source_onprem_named_qps", lines)
        self.assertIn("infoblox_service_status", lines)
        self.assertIn(SERVICE, lines)
        self.assertNotIn(DNS + ",", lines)
        self.assertEqual(health["native_rejected"], 1)
        self.assertEqual(health["success"], 1)  # Original collection remains operational.
        self.assertTrue(errors)
        self.assertNotIn(SECRETS["kentik_token"], lines + str(errors))

    def test_preview_has_no_ingestion_or_rate_state_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            save(directory, config(), SECRETS)
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch("collector.runtime.Client", return_value=FixtureClient()), \
                    patch("collector.runtime.dhcp_rates") as rates, \
                    patch("collector.cli.record_health") as health, \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(["--config-dir", directory, "native-preview"])
            self.assertEqual(code, 0)
            rates.assert_not_called()
            health.assert_not_called()
            self.assertTrue(all(line.startswith(SERVICE) for line in stdout.getvalue().splitlines()))
            self.assertNotIn(SECRETS["kentik_token"], stdout.getvalue() + stderr.getvalue())

    def test_outputs_match_exported_schema_fields_dimensions_and_enums(self):
        schema = json.loads((Path(__file__).parent / "fixtures/kentik-native-schema.json").read_text())
        inputs = [source(name, 5) for name in (
            "onprem_host_cpu_percentage_combined", "onprem_named_qps", "onprem_kea_pkt4_ack_sent",
            "onprem_kea_pkt4_discover_received", "onprem_kea_pkt4_offer_sent", "onprem_kea_pkt4_request_received",
            "onprem_host_memory_usage_used", "onprem_host_memory_usage_total")]
        inputs += inventory_points(HOSTS, config(), NOW)
        inputs.append(Point("infoblox_dhcp_lps", inputs[0].tags, {"leases_per_second": 0.1}, NOW))
        result, _ = native_points(inputs, config(), NOW)
        self.assertEqual({p.measurement for p in result}, {CPU, SYSTEM, DNS, DHCP, SERVICE})
        for point in result:
            contract = schema["measurements"][point.measurement]
            self.assertTrue(set(point.tags) <= set(contract["dimensions"]))
            for name, spec in contract["dimensions"].items():
                if spec.get("isPrimaryKey"):
                    self.assertIn(name, point.tags)
            for name, value in point.fields.items():
                metric = contract["metrics"][name]
                expected = int if metric["type"] == "FIELD_TYPE_INT" else float
                self.assertIs(type(value), expected)
                if metric.get("values"):
                    self.assertIn(str(value), metric["values"])


if __name__ == "__main__":
    unittest.main()
