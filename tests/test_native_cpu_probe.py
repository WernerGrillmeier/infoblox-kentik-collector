"""Bounded native CPU experiment: schema, scope, values and credential routing."""

import contextlib
import copy
import importlib.util
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from collector.config import CollectorError
from test_collector import SECRETS, cfg

spec = importlib.util.spec_from_file_location('native_cpu_probe', Path(__file__).parents[1] / 'tools/native_cpu_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
MAPPING = {'host-a': {'device_id': '101', 'device_name': 'DNS A, rack=1'}}
CONFIG = cfg(device_mappings=MAPPING)
SCHEMA = {'schema': {'measurements': {probe.MEASUREMENT: {
    'metrics': {'utilization': {'type': 'FIELD_TYPE_INT', 'unit': 'percent'}},
    'dimensions': {'device_id': {'type': 'FIELD_TYPE_STRING', 'isPrimaryKey': True},
                   'device_name': {'type': 'FIELD_TYPE_STRING'}, 'origin': {'type': 'FIELD_TYPE_STRING'}}}}}}
NOW = 1000 * 1_000_000_000


def sample(value=12.5, ophid='host-a', timestamp=1000, extra=''):
    return f'onprem_host_cpu_percentage_combined{{ophid="{ophid}"{extra}}} {value} {timestamp}\n'


def cpu_sample(raw, *args):
    return probe.cpu_point(raw + "# EOF\n", *args)


class NativeCpuProbeTests(unittest.TestCase):
    def test_exact_native_schema_and_unknown_types_fail_closed(self):
        self.assertEqual(probe.schema_contract(SCHEMA), ('FIELD_TYPE_INT', True))
        for field, value in [('type', 'FIELD_TYPE_STRING'), ('unit', 'ratio')]:
            data = copy.deepcopy(SCHEMA)
            data['schema']['measurements'][probe.MEASUREMENT]['metrics']['utilization'][field] = value
            with self.assertRaises(CollectorError):
                probe.schema_contract(data)
        data = copy.deepcopy(SCHEMA)
        data['schema']['measurements'][probe.MEASUREMENT]['dimensions']['component'] = {'isPrimaryKey': True}
        with self.assertRaises(CollectorError):
            probe.schema_contract(data)
        for data in ({}, [], None):
            with self.assertRaises(CollectorError):
                probe.schema_contract(data)

    def test_percentage_integer_encoding_and_exact_device_scope(self):
        raw = sample() + sample(75, ophid='host-b')
        point, value = cpu_sample(raw, 'application/openmetrics-text', CONFIG, 'host-a',
                                       probe.schema_contract(SCHEMA), NOW)
        self.assertEqual(value, 12.5)
        self.assertEqual(point.fields, {'utilization': 13})
        self.assertEqual(point.timestamp_ns, NOW)
        self.assertEqual(point.tags, {**MAPPING['host-a'], 'origin': probe.ORIGIN})
        self.assertIn(' utilization=13i ', point.line())
        self.assertNotIn('host-b', point.line())
        self.assertNotIn('ophid=', point.line())

    def test_float_schema_preserves_precision_without_percentage_rescaling(self):
        point, value = cpu_sample(sample(.25), 'application/openmetrics-text', CONFIG, 'host-a',
                                       ('FIELD_TYPE_FLOAT', False), NOW)
        self.assertEqual(point.fields, {'utilization': .25})
        self.assertNotIn('origin', point.tags)
        self.assertIn('utilization=0.25 ', point.line())

    def test_missing_ambiguous_nonfinite_out_of_range_and_stale_sources_rejected(self):
        for raw in (sample(ophid='host-b'), sample() + sample(extra=',cpu="other"'),
                    sample(-1), sample(101), sample('NaN'), sample('Inf'), sample(timestamp=699),
                    sample(timestamp=1001)):
            with self.subTest(raw=raw), self.assertRaises(CollectorError):
                cpu_sample(raw, 'application/openmetrics-text', CONFIG, 'host-a', ('FIELD_TYPE_INT', True), NOW)

    def test_selection_mapping_and_metric_filters_are_respected(self):
        for config in (cfg(), cfg(mode='selected', ophids=['host-b'], device_mappings=MAPPING),
                       cfg(device_mappings=MAPPING, metric_exclude=['onprem_host_cpu*'])):
            with self.assertRaises(CollectorError):
                cpu_sample(sample(), 'application/openmetrics-text', config, 'host-a', ('FIELD_TYPE_INT', True), NOW)

    def run_probe(self, send=False, schema=SCHEMA, devices=None, payloads=None):
        args = SimpleNamespace(config_dir='/config', ophid='host-a', send=send, samples=3, interval=60)
        out = io.StringIO()
        with patch.object(probe, 'load', return_value=(CONFIG, SECRETS)), \
                patch.object(probe, 'KentikClient') as kentik, patch.object(probe, 'Client') as source, \
                patch.object(probe, 'Transport') as transport, patch.object(probe.time, 'sleep') as sleep, \
                patch.object(probe.time, 'time_ns', return_value=NOW + 120_000_000_000), contextlib.redirect_stdout(out):
            kentik.return_value.devices.return_value = devices if devices is not None else [MAPPING['host-a']]
            source.return_value.metrics.side_effect = [(s + '# EOF\n', 'application/openmetrics-text') for s in
                                                       (payloads or [sample(), sample(timestamp=1060), sample(timestamp=1120)])]
            transport.return_value.schema.return_value = schema
            probe.run(args)
        return transport.return_value, source, sleep, out.getvalue()

    def test_preview_reads_once_without_post_or_wait(self):
        transport, source, sleep, output = self.run_probe()
        transport.send.assert_not_called()
        sleep.assert_not_called()
        self.assertEqual(source.return_value.metrics.call_count, 1)
        self.assertIn('PREVIEW only', output)
        self.assertIn('utilization=13i', output)
        for secret in SECRETS.values():
            self.assertNotIn(secret, output)

    def test_send_is_bounded_and_skips_replayed_source_timestamps(self):
        transport, source, sleep, output = self.run_probe(send=True, payloads=[sample(), sample(), sample(timestamp=1060)])
        self.assertEqual(source.return_value.metrics.call_count, 3)
        self.assertEqual(transport.send.call_count, 2)
        self.assertEqual(sleep.call_count, 2)
        self.assertIn('skipped (no replay)', output)
        self.assertIn('2 samples sent', output)

    def test_changed_device_or_missing_schema_stops_before_send(self):
        with self.assertRaisesRegex(CollectorError, 'identity'):
            self.run_probe(send=True, devices=[{'device_id': '101', 'device_name': 'Renamed'}])
        with self.assertRaisesRegex(CollectorError, 'schema'):
            self.run_probe(send=True, schema={})

    def test_fixed_region_urls_credentials_only_in_headers_and_redacted_errors(self):
        for region, suffix in [('us', 'com'), ('eu', 'eu')]:
            with patch.object(probe, 'build_opener') as build:
                response = build.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.read.side_effect = [json.dumps(SCHEMA).encode(), b'', b'']
                transport = probe.Transport(cfg(kentik_region=region), SECRETS)
                self.assertEqual(transport.schema(), SCHEMA)
                point, _ = cpu_sample(sample(), 'application/openmetrics-text', CONFIG, 'host-a',
                                           ('FIELD_TYPE_INT', True), NOW)
                transport.send(point)
                requests = [call.args[0] for call in build.return_value.open.call_args_list]
                self.assertEqual(requests[0].full_url, f'https://grpc.api.kentik.{suffix}/nms/v202505/metrics_schema')
                self.assertEqual(requests[1].full_url, probe.KENTIK_ENDPOINTS[region])
                self.assertEqual([r.get_method() for r in requests], ['GET', 'POST'])
                self.assertEqual(requests[1].data, (point.line() + '\n').encode())
                for request in requests:
                    self.assertEqual(request.get_header('X-ch-auth-api-token'), SECRETS['kentik_token'])
                    self.assertNotIn(SECRETS['infoblox_token'], str(request.headers))
                    self.assertNotIn(SECRETS['kentik_token'], request.full_url)
                build.return_value.open.side_effect = HTTPError('https://example.invalid', 429, 'sensitive', {}, None)
                with self.assertRaisesRegex(CollectorError, '429') as caught:
                    transport.send(point)
                self.assertNotIn('sensitive', str(caught.exception))
                self.assertEqual(build.return_value.open.call_count, 3)

    def test_cli_rejects_unbounded_sample_count_and_too_fast_polls(self):
        for args in (['--samples', '1000'], ['--interval', '0']):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                probe.main(['--ophid', 'host-a', *args])
