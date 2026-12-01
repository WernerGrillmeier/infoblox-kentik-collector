import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector.config import CollectorError, validate
from collector.metrics import Point, convert, parse_metrics
from collector.rates import ACK, LPS, derive, dhcp_rates, state_lock
from collector.runtime import collect

SECOND = 1_000_000_000


def point(value, seconds, host="a", **tags):
    return Point(ACK, {"collector_id": "test", "ophid": host, **tags},
                 {"value": float(value)}, seconds * SECOND)


class RateTests(unittest.TestCase):
    def test_scientific_source_timestamps_reproduce_live_billionfold_error(self):
        cfg = validate({})

        def samples(count, timestamp):
            raw = (f'onprem_kea_pkt4_ack_sent{{ophid="a"}} {count} {timestamp}\n# EOF\n')
            return convert(parse_metrics(raw, "application/openmetrics-text", 100), cfg)[0]

        first = samples(7744, "1.796134839e+09")
        second = samples(7746, "1.796134869e+09")
        self.assertEqual(first[0].timestamp_ns, 1796134839000000000)
        _, state = derive(first, {}, 90 * SECOND)
        rates, _ = derive(second, state, 90 * SECOND)
        self.assertAlmostEqual(rates[0].fields["leases_per_second"], 2 / 30)
        self.assertNotIn("value", rates[0].fields)

    def test_v1_baseline_with_seconds_in_ns_field_is_discarded(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = validate({})
            dhcp_rates([point(100, 1796134839)], cfg, directory)
            path = Path(directory) / "dhcp-rates.json"
            old = json.loads(path.read_text())
            old["version"] = 1
            for entry in old["series"].values():
                entry["timestamp_ns"] //= SECOND
            path.write_text(json.dumps(old))
            self.assertFalse(dhcp_rates([point(102, 1796134869)], cfg, directory))
            self.assertEqual(json.loads(path.read_text())["version"], 2)

    def test_ack_growth_including_renewals_uses_elapsed_time(self):
        rates, state = derive([point(100, 100)], {}, 90 * SECOND)
        self.assertEqual(rates, [])
        rates, state = derive([point(175, 130)], state, 90 * SECOND)
        self.assertEqual(rates[0].measurement, LPS)
        self.assertEqual(rates[0].fields, {"leases_per_second": 2.5})
        self.assertEqual(rates[0].timestamp_ns, 130 * SECOND)
        rates, _ = derive([point(175, 160)], state, 90 * SECOND)
        self.assertEqual(rates[0].fields["leases_per_second"], 0)

    def test_counter_reset_warms_up_without_negative_spike(self):
        _, state = derive([point(1000, 100)], {}, 90 * SECOND)
        rates, state = derive([point(5, 130)], state, 90 * SECOND)
        self.assertFalse(rates)
        rates, _ = derive([point(35, 160)], state, 90 * SECOND)
        self.assertEqual(rates[0].fields["leases_per_second"], 1)

    def test_outage_and_missing_series_require_new_baseline(self):
        _, state = derive([point(100, 100)], {}, 90 * SECOND)
        rates, state = derive([point(1000, 300)], state, 90 * SECOND)
        self.assertFalse(rates)
        _, state = derive([], state, 90 * SECOND)
        rates, _ = derive([point(1030, 330)], state, 90 * SECOND)
        self.assertFalse(rates)

    def test_repeated_or_older_timestamps_do_not_rewind_baseline(self):
        _, state = derive([point(100, 100)], {}, 90 * SECOND)
        for sample in [point(100, 100), point(90, 90), point(110, 100)]:
            rates, state = derive([sample], state, 90 * SECOND)
            self.assertFalse(rates)
        rates, _ = derive([point(160, 130)], state, 90 * SECOND)
        self.assertEqual(rates[0].fields["leases_per_second"], 2)

    def test_full_series_identity_preserves_hosts_and_services(self):
        points = [point(100, 100, "a", ib_service_id="x"),
                  point(200, 100, "a", ib_service_id="y"), point(300, 100, "b")]
        _, state = derive(points, {}, 90 * SECOND)
        rates, _ = derive([point(130, 130, "a", ib_service_id="x"),
                           point(260, 130, "a", ib_service_id="y"),
                           point(390, 130, "b")], state, 90 * SECOND)
        self.assertEqual([p.fields["leases_per_second"] for p in rates], [1, 2, 3])
        self.assertEqual(rates[1].tags["ib_service_id"], "y")

    def test_invalid_values_and_other_measurements_are_ignored(self):
        other = Point("other", {}, {"value": 1}, SECOND)
        rates, state = derive([point(-1, 1), point(float("nan"), 1), other], {}, 90 * SECOND)
        self.assertEqual((rates, state), ([], {}))

    def test_state_survives_exec_processes_and_corruption_warms_up(self):
        cfg = validate({})
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(dhcp_rates([point(100, 100)], cfg, directory))
            self.assertEqual(dhcp_rates([point(160, 130)], cfg, directory)[0].fields["leases_per_second"], 2)
            path = Path(directory) / "dhcp-rates.json"
            for bad in ["not-json", "[]", '{"version":1}',
                        json.dumps({**json.loads(path.read_text()), "series": {"x" * 64: {"value": "secret"}}})]:
                path.write_text(bad)
                self.assertFalse(dhcp_rates([point(200, 160)], cfg, directory))
            # A different Infoblox origin must not reuse the previous tenant's baseline.
            eu = validate({"infoblox_url": "https://csp.eu.infoblox.com"})
            self.assertFalse(dhcp_rates([point(230, 190)], eu, directory))

    def test_concurrent_state_writer_fails_without_corrupting_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            with state_lock(Path(directory) / "dhcp-rates.lock"):
                with self.assertRaises(CollectorError):
                    dhcp_rates([point(100, 100)], validate({}), directory)

    def test_collection_applies_selection_and_check_does_not_consume_baseline(self):
        class Client:
            value = 100

            def hosts(self):
                return [{"ophid": "a"}]

            def metrics(self):
                return (f'onprem_kea_pkt4_ack_sent{{ophid="a"}} {self.value}\n'
                        'onprem_kea_pkt4_ack_sent{ophid="b"} 500\n', "text/plain")

        cfg = validate({"mode": "selected", "ophids": ["a"]})
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            def poll(seconds, update=True):
                with patch("collector.runtime.time.time_ns", return_value=seconds * SECOND):
                    return collect(cfg, {}, client=client, work_dir=directory, update_rates=update)

            self.assertNotIn(LPS, poll(100)[0])
            client.value = 130
            self.assertNotIn(LPS, poll(115, False)[0])
            client.value = 160
            lines, health, errors = poll(130)
            self.assertIn("infoblox_dhcp_lps,collector_id=infoblox,ib_ophid=a,ophid=a leases_per_second=2.0", lines)
            self.assertNotIn("ophid=b", lines)
            self.assertEqual(health["success"], 1)
            self.assertFalse(errors)
            # State failure preserves the raw data, but makes overall health fail.
            with patch("collector.runtime.dhcp_rates", side_effect=CollectorError("rate state failed")):
                lines, health, errors = poll(160)
            self.assertIn(ACK, lines)
            self.assertEqual(health["rates_ok"], 0)
            self.assertEqual(health["success"], 0)


if __name__ == "__main__":
    unittest.main()
