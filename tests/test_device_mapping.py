"""Setup mapping, credential routing, and device-attributed collection."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from collector.cli import configure_device_mappings, setup
from collector.config import CollectorError, load, save, validate
from collector.kentik import DEVICE_URLS, KentikClient, candidates, parse_devices
from collector.metrics import Point, attribute_devices, convert, parse_metrics
from collector.runtime import collect
from test_collector import FixtureClient, HOSTS, Opener, Response, SECRETS, cfg

ROWS = [
    {"id": "101", "deviceName": "Example DNS server", "nms": {"ipAddress": "192.0.2.1"}},
    {"id": "102", "deviceName": "Example Threat Defense server", "sendingIps": ["2001:db8::1"]},
]
DEVICES = parse_devices({"devices": ROWS})
BINDING = {"host-a": {"device_id": "101", "device_name": "Example DNS server"}}


class KentikTransportTests(unittest.TestCase):
    def test_only_fixed_regional_get_and_kentik_headers(self):
        for region in ("us", "eu"):
            op = Opener(Response(json.dumps({"devices": ROWS})))
            self.assertEqual(KentikClient(cfg(kentik_region=region), SECRETS, opener=op).devices(), DEVICES)
            req = op.requests[0]
            self.assertEqual(req.full_url, DEVICE_URLS[region])
            self.assertEqual(req.get_method(), "GET")
            self.assertIsNone(req.data)
            self.assertEqual(req.get_header("X-ch-auth-api-token"), SECRETS["kentik_token"])
            self.assertEqual(req.get_header("X-ch-auth-email"), SECRETS["kentik_email"])
            self.assertNotIn(SECRETS["infoblox_token"], str(req.headers))
            self.assertNotIn(SECRETS["kentik_token"], req.full_url)

    def test_default_transport_refuses_redirects(self):
        client = KentikClient(cfg(), SECRETS)
        redirect = next(h for h in client.opener.handlers if hasattr(h, "redirect_request"))
        self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "https://example.invalid"))

    def test_errors_are_redacted_and_not_retried(self):
        for error in (HTTPError("https://example.invalid", 403, "sensitive", {}, io.BytesIO(b"sensitive")),
                      HTTPError("https://example.invalid", 429, "sensitive", {}, None), URLError("sensitive")):
            op = Opener(error)
            with self.assertRaises(CollectorError) as caught:
                KentikClient(cfg(), SECRETS, opener=op).devices()
            self.assertNotIn("sensitive", str(caught.exception))
            self.assertNotIn(SECRETS["kentik_token"], str(caught.exception))
            self.assertEqual(len(op.requests), 1)

    def test_size_timeout_and_malformed_json_bounds(self):
        with self.assertRaisesRegex(CollectorError, "max_response_bytes"):
            KentikClient(cfg(max_response_bytes=1024), SECRETS, opener=Opener(Response("x" * 1025))).devices()
        with self.assertRaisesRegex(CollectorError, "time budget"):
            KentikClient(cfg(), SECRETS, opener=Opener(Response("{}")), clock=iter([0, 100]).__next__).devices()
        with self.assertRaisesRegex(CollectorError, "Cannot parse"):
            KentikClient(cfg(), SECRETS, opener=Opener(Response("<html>sensitive</html>"))).devices()

    def test_empty_protobuf_response_and_invalid_inventory(self):
        self.assertEqual(parse_devices({}), [])
        self.assertEqual(parse_devices({"devices": [], "invalidCount": 0}), [])
        for value in (None, [], {"error": "private"}, {"devices": None}, {"invalidCount": 1},
                      {"invalidCount": False}, {"devices": [ROWS[0], ROWS[0]]},
                      {"devices": [{"id": "101", "deviceName": "bad\nname"}]},
                      {"devices": [{"id": "101", "deviceName": "name", "nms": "bad"}]}):
            with self.subTest(value=value), self.assertRaises(CollectorError):
                parse_devices(value)


class MappingConfigTests(unittest.TestCase):
    def test_old_configuration_and_new_roundtrip(self):
        self.assertEqual(validate({})["device_mappings"], {})
        with tempfile.TemporaryDirectory() as directory:
            save(directory, cfg(device_mappings=BINDING), SECRETS)
            saved, secrets = load(directory)
            self.assertEqual(saved["device_mappings"], BINDING)
            self.assertEqual(secrets, SECRETS)
            self.assertNotIn(SECRETS["kentik_token"], (Path(directory) / "config.json").read_text())

    def test_strict_mapping_shape_and_unique_devices(self):
        for mappings in ([], {"a": None}, {"a": {"device_id": "1"}},
                         {"a": {"device_id": "1", "device_name": "bad\nname"}},
                         {"a": {"device_id": "1", "device_name": "name", "token": "secret"}},
                         {"a": BINDING["host-a"], "b": BINDING["host-a"]}):
            with self.subTest(mappings=mappings), self.assertRaises(CollectorError):
                cfg(device_mappings=mappings)

    def test_cannot_save_mapping_larger_than_reader_limit(self):
        mappings = {f"host-{i}": {"device_id": str(i), "device_name": "a" * 256} for i in range(4000)}
        with self.assertRaisesRegex(CollectorError, "size limit"):
            cfg(device_mappings=mappings)

    def test_mapping_enriches_only_matching_host_points_and_preserves_values(self):
        with patch("collector.runtime.time.time_ns", return_value=1767225600000000000), \
                patch("collector.runtime.time.monotonic", return_value=1):
            before = collect(cfg(native_metrics=False), SECRETS, client=FixtureClient())
            after = collect(cfg(device_mappings=BINDING, native_metrics=False), SECRETS, client=FixtureClient())
        self.assertEqual(before[1:], after[1:])
        old_lines, new_lines = before[0].splitlines(), after[0].splitlines()
        self.assertEqual(len(old_lines), len(new_lines))
        mapped = []
        for old, new in zip(old_lines, new_lines):
            if re.search(r',ophid=host-a(?:,| )', old):
                self.assertIn(',device_id=101,device_name=Example\\ DNS\\ server,', new)
                self.assertEqual(new.replace(',device_id=101,device_name=Example\\ DNS\\ server', ''), old)
                mapped.append(old.split(',')[0])
            else:
                self.assertEqual(old, new)
        self.assertIn('infoblox_host_status', mapped)
        self.assertIn('infoblox_service_status', mapped)
        self.assertTrue(any(name.startswith('infoblox_source_') for name in mapped))

    def test_source_device_labels_cannot_override_confirmed_mapping(self):
        raw = 'example{ophid="host-a",device_id="wrong",device_name="wrong"} 3\n'
        points, _ = convert(parse_metrics(raw, 'text/plain', 100), cfg())
        point = attribute_devices(points, cfg(device_mappings=BINDING))[0]
        self.assertEqual(point.tags['device_id'], '101')
        self.assertEqual(point.tags['ib_device_id'], 'wrong')
        self.assertEqual(point.tags['ib_device_name'], 'wrong')
        self.assertNotIn('device_id', points[0].tags)

    def test_device_names_escape_as_tags_and_non_host_points_stay_unmapped(self):
        name = 'DNS Paris, rack=1\\primary'
        config = cfg(device_mappings={'host-a': {'device_id': '101', 'device_name': name}})
        points = [Point('test', {'ophid': 'host-a'}, {'value': 1}, 100),
                  Point('infoblox_collector', {'collector_id': 'host-a'}, {'success': 1}, 100)]
        output = attribute_devices(points, config)
        self.assertIn(r'device_name=DNS\ Paris\,\ rack\=1\\primary', output[0].line())
        self.assertEqual(output[0].fields, {'value': 1})
        self.assertIs(output[1], points[1])
        self.assertEqual(attribute_devices(points, {}), points)

    def test_selected_hosts_remain_filtered_even_if_other_host_is_mapped(self):
        lines, _, _ = collect(cfg(mode='selected', ophids=['host-b'], device_mappings=BINDING),
                              SECRETS, client=FixtureClient())
        self.assertNotIn('ophid=host-a', lines)
        self.assertNotIn('device_id=', lines)
        self.assertIn('ophid=host-b', lines)

    def test_mapping_changes_preserve_rate_baselines_and_enrich_derived_rates(self):
        class Client:
            count, timestamp = 100, 100

            def hosts(self):
                return [{'ophid': 'host-a'}]

            def metrics(self):
                return (f'onprem_kea_pkt4_ack_sent{{ophid="host-a"}} {self.count} {self.timestamp}\n# EOF\n',
                        'application/openmetrics-text')

        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            collect(cfg(), SECRETS, client=client, work_dir=directory)
            for binding in (BINDING, {'host-a': {'device_id': '102', 'device_name': 'Renamed DNS'}}, {}):
                client.count += 60
                client.timestamp += 30
                with patch('collector.runtime.time.time_ns', return_value=client.timestamp * 1_000_000_000):
                    lines, health, errors = collect(cfg(device_mappings=binding), SECRETS,
                                                    client=client, work_dir=directory)
                self.assertFalse(errors)
                self.assertEqual(health['rates_ok'], 1)
                rate = next(line for line in lines.splitlines() if line.startswith('infoblox_dhcp_lps,'))
                self.assertIn(' leases_per_second=2.0 ', rate)
                if binding:
                    self.assertIn(',device_id=' + binding['host-a']['device_id'] + ',', rate)
                    native = next(line for line in lines.splitlines() if line.startswith('/devices/infoblox/dhcp/ipv4,'))
                    self.assertIn('acks-rate=2.0', native)
                    self.assertIn(',device_id=' + binding['host-a']['device_id'] + ',', native)
                else:
                    self.assertNotIn('device_id=', rate)


class MappingWizardTests(unittest.TestCase):
    def run_wizard(self, answers, config=None, devices=None, **kwargs):
        out = io.StringIO()
        with patch("collector.cli.KentikClient") as client, patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(out):
            client.return_value.devices.return_value = DEVICES if devices is None else devices
            result = configure_device_mappings(config or cfg(), SECRETS, HOSTS, **kwargs)
        return result, out.getvalue()

    def test_name_and_ipv6_suggestions_no_shortname_or_nat_guess(self):
        self.assertEqual(candidates({"display_name": "EXAMPLE DNS SERVER."}, DEVICES), [DEVICES[0]])
        self.assertEqual(candidates({"ip_address": "2001:0db8:0:0:0:0:0:1"}, DEVICES), [DEVICES[1]])
        self.assertEqual(candidates({"display_name": "Example", "nat_ip": "192.0.2.1"}, DEVICES), [])

    def test_unique_suggestion_requires_prompt_and_skip_is_explicit(self):
        result, output = self.run_wizard(["y", "", "0"])
        self.assertEqual(result, BINDING)
        self.assertIn("Enter confirms", output)
        self.assertIn("1 mapped, 1 unmapped", output)
        self.assertNotIn(SECRETS["kentik_token"], output)

    def test_ambiguous_names_have_no_default_match(self):
        devices = parse_devices({"devices": [ROWS[0], {**ROWS[0], "id": "103"}]})
        result, output = self.run_wizard(["y", "", "0"], devices=devices)
        self.assertEqual(result, {})
        self.assertIn("Multiple name/IP matches", output)

    def test_conflicting_name_and_ip_are_ambiguous(self):
        matches = candidates({"display_name": ROWS[0]["deviceName"], "ip_address": "2001:db8::1"}, DEVICES)
        self.assertEqual(len(matches), 2)

    def test_manual_id_duplicate_and_invalid_choices(self):
        result, output = self.run_wizard(["y", "-1", "id:missing", "id:102", "2", "id:101"])
        self.assertEqual(result["host-a"]["device_id"], "102")
        self.assertEqual(result["host-b"]["device_id"], "101")
        self.assertIn("already mapped", output)

    def test_selected_mode_does_not_prompt_for_other_hosts(self):
        result, _ = self.run_wizard(["y", ""], config=cfg(mode="selected", ophids=["host-a"]))
        self.assertEqual(result, BINDING)

    def test_renamed_device_retains_id_after_confirmation(self):
        devices = parse_devices({"devices": [{**ROWS[0], "deviceName": "Renamed host"}, ROWS[1]]})
        result, _ = self.run_wizard(["y", "", "0"], config=cfg(device_mappings=BINDING), devices=devices)
        self.assertEqual(result["host-a"], {"device_id": "101", "device_name": "Renamed host"})

    def test_deleted_device_not_silently_kept(self):
        result, output = self.run_wizard(["y", "0", "0"], config=cfg(device_mappings=BINDING), devices=DEVICES[1:])
        self.assertEqual(result, {})
        self.assertIn("absent from Kentik", output)

    def test_skip_preserves_mappings_without_network(self):
        with patch("collector.cli.KentikClient") as client, patch("builtins.input", return_value="n"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(configure_device_mappings(cfg(device_mappings=BINDING), SECRETS, HOSTS), BINDING)
            client.assert_not_called()

    def test_changed_credentials_cannot_skip_existing_mapping_review(self):
        with self.assertRaisesRegex(CollectorError, "Review device mappings"):
            self.run_wizard(["n"], config=cfg(device_mappings=BINDING), context_changed=True)
        devices = parse_devices({"devices": [{**ROWS[0], "deviceName": "Unrelated host"}, ROWS[1]]})
        result, _ = self.run_wizard(["y", "", "0"], config=cfg(device_mappings=BINDING), context_changed=True, devices=devices)
        self.assertEqual(result, {})

    def test_empty_inventory_requires_consent_before_saving_unmapped(self):
        with self.assertRaises(CollectorError):
            self.run_wizard(["y", ""], devices=[])
        result, _ = self.run_wizard(["y", "y"], devices=[])
        self.assertEqual(result, {})

    def test_complete_setup_saves_mapping_and_can_reuse_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            save(directory, cfg(), SECRETS)
            answers = ["us", "us", "", "1", "y", "", "*", "60", "test-collector"]
            with patch("collector.cli.Client", return_value=FixtureClient()), patch("collector.cli.KentikClient") as kentik, \
                    patch("builtins.input", side_effect=answers), patch("getpass.getpass", side_effect=["", ""]), \
                    contextlib.redirect_stdout(io.StringIO()):
                kentik.return_value.devices.return_value = DEVICES
                setup(directory)
            saved, credentials = load(directory)
            self.assertEqual(saved["device_mappings"], BINDING)
            self.assertEqual(credentials, SECRETS)

    def test_api_failure_or_cancellation_preserves_config_and_credentials(self):
        for failure in (CollectorError("Kentik HTTP 403"), KeyboardInterrupt()):
            with tempfile.TemporaryDirectory() as directory:
                save(directory, cfg(device_mappings=BINDING), SECRETS)
                before = {str(p.relative_to(directory)): p.read_bytes() for p in Path(directory).rglob("*.json")}
                with patch("collector.cli.Client", return_value=FixtureClient()), patch("collector.cli.KentikClient") as kentik, \
                        patch("builtins.input", side_effect=["us", "us", "", "all", "y"]), \
                        patch("getpass.getpass", side_effect=["", ""]), contextlib.redirect_stdout(io.StringIO()):
                    kentik.return_value.devices.side_effect = failure
                    with self.assertRaises(type(failure)):
                        setup(directory)
                after = {str(p.relative_to(directory)): p.read_bytes() for p in Path(directory).rglob("*.json")}
                self.assertEqual(before, after)
