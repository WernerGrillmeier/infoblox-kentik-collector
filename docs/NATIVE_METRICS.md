# Kentik native measurements

Version 0.1.7 adds native aliases alongside the existing measurements. No dashboard migration, historical
rewrite, Kentik device creation, or change of device collection method is performed.

Version 0.1.8 corrects a source-label compatibility issue: native host metrics
accept Infoblox's `host_id` and `pool_id` metadata. Version 0.1.7 rejected these
labels even for a single valid host-level CPU sample. Multiple source series
remain rejected, and memory used/total pairs must still match all source labels.

Version 0.1.9 also accepts `service_id` metadata on the reviewed DNS/DHCP
sources and ACK-derived rates. Multiple protocol series per OPHID still cause
the corresponding native alias to be omitted. This does not allow service-scoped
CPU or memory observations to become device totals. Source labels remain intact
on the original measurements and in the DHCP rate baseline.

## Reviewed contracts

The Infoblox paths, fields, types and primary keys were checked against an export
of Kentik EU's public read-only `/nms/v202505/metrics_schema` API retrieved on
2026-12-08. `/system/cpus/summary` was validated against that API in a live,
single-device experiment on 2026-12-09; real API CPU samples were visible in
Metrics Explorer. A minimal, tenant-independent contract extract is kept in
`tests/fixtures/kentik-native-schema.json`; it contains no credentials, hostnames,
device IDs, or OPHIDs from that tenant.

The schema distinguishes INT counters, INT interval deltas, and FLOAT rates.
Sending every numeric field as an integer would destroy fractional DHCP rates.
Use the declared type for each field. Collection uses this reviewed mapping and
does not download or alter a tenant schema on every poll.

| Source | Native measurement | Field | Encoding / meaning |
| --- | --- | --- | --- |
| `onprem_host_cpu_percentage_combined` | `/system/cpus/summary` | `utilization` | INT percent, nearest whole percent |
| Same combined CPU sample | `/devices/infoblox/system` | `cpu-usage` | INT percent, same sample and rounding |
| `onprem_host_memory_usage_used` / `onprem_host_memory_usage_total` | `/devices/infoblox/system` | `memory-usage` | INT percent: `100 * used / total`, nearest whole percent |
| `onprem_named_qps` | `/devices/infoblox/dns` | `query-rate` | INT QPS, nearest whole query/second, as required by the schema |
| `onprem_kea_pkt4_discover_received` | `/devices/infoblox/dhcp/ipv4` | `discovers-counter` | INT cumulative count |
| `onprem_kea_pkt4_offer_sent` | `/devices/infoblox/dhcp/ipv4` | `offers-counter` | INT cumulative count |
| `onprem_kea_pkt4_request_received` | `/devices/infoblox/dhcp/ipv4` | `requests-counter` | INT cumulative count |
| `onprem_kea_pkt4_ack_sent` | `/devices/infoblox/dhcp/ipv4` | `acks-counter` | INT cumulative count, including renewals |
| Existing ACK-derived `infoblox_dhcp_lps.leases_per_second` | `/devices/infoblox/dhcp/ipv4` | `acks-rate` | FLOAT ACKs/second; existing reset/gap/replay handling retained |
| Existing structured host service inventory | `/devices/infoblox/member/node/service` | `status` | INT enum translated from the reported lifecycle state |

Memory requires one used/total pair with identical source labels and timestamps,
positive total, and `0 <= used <= total`. It describes the API's used-memory
definition; no cache subtraction or SNMP-specific adjustment is invented.
Sub-percent CPU/memory precision and fractional QPS remain in the original metrics.

Service enum translation is explicit: `started -> 1 (working)`,
`error -> 3 (failed)`, `stopped -> 4 (inactive)`, and `starting`, `stopping` or
`unknown -> 5 (unknown)`. No lifecycle state is assumed to mean `2 (warning)`.
This is the **last-known process lifecycle**, not an active service health test.
As with existing service metrics, check host disconnection/freshness separately.
The `name` dimension is the stable Infoblox service ID; `description` is the
reported service type. Multiple services of the same type remain separate.

## Identity and collection behavior

- Native records require a confirmed OPHID-to-device mapping. Every record has
  `device_id`, `device_name`, and `origin=infoblox-api`. Service records also have
  the two dimensions above. No tenant-specific identity is built into the code.
- Original `infoblox_*` records, their OPHID/source tags, floating-point values,
  rates, and dashboard queries remain available. Native aliases intentionally
  use only dimensions declared in the reviewed target schema.
- Apply OPHID and source metric filters first, calculate DHCP rates, create
  native aliases, then add device attribution to the original records. Renaming
  or changing a device mapping does not reset DHCP rate baselines.
- Require one source series per OPHID and field per poll. Never sum different
  cores, interfaces, subnets, views, or other source series into a device total.
  Only source identity labels `host`, `host_id`, `pool_id`, `ophid`, and the configured OPHID label are
  accepted for native host metrics. DNS/DHCP and ACK-derived rates additionally
  accept `service_id`. Additional labels require a mapping review;
  the original series remains available regardless.
- Preserve source timestamps. Omit aliases older than the greater of five
  minutes or three polling intervals, or dated in the future. If the source has
  no timestamp, the existing parser uses collection time; upstream cache age
  cannot then be detected. Stateless aliases retain the original ingestion
  behavior for repeated timestamps; only the existing ACK rate calculation
  suppresses replayed rate intervals.
- Reject negative/fractional cumulative counters and counters above `2^53 - 1`:
  the source parser uses binary64, so larger integer precision is not assured.
  Native INT values use the Influx `i` suffix. FLOAT `acks-rate` remains fractional.
- Fields sharing a native measurement, device, dimensions, and timestamp are
  combined into one record. Do not combine CPU summary and Infoblox CPU into a
  single aggregate: these are two aliases of the same observation.

`infoblox_collector` adds `native_points` (emitted native records),
`native_rejected` (candidate groups omitted for invalid/ambiguous/stale data), and
`native_unmapped` (eligible source points with no mapping). These are per-poll
counts. Rejected aliases produce a bounded warning while original collection
continues. Existing `success` still describes original source collection and
rate processing; alert separately on `native_rejected > 0` if using native data.

## Sources deliberately kept on existing measurements

| Source category | Reason for retaining the original measurement |
| --- | --- |
| DNS successful/failed/recursive query counters | Kentik's matching fields are under `/devices/infoblox/dns/zone` or `/zone/view` and require `index`. The currently reviewed host counters do not establish that zone/view identity. Do not invent a zone or index. |
| `ddi_dns_ddns_updates_total` | `/devices/infoblox/dns/update` separates success, failure and rejection outcomes. A total alone cannot identify any one outcome. |
| DHCP total packets received/sent | These totals cannot be labeled as Kentik's `others-counter`, which excludes specific message types. |
| Per-core CPU, host info, composite/infrastructure states and error timestamps | Per-core identity and source state semantics need their own mapping; numeric status codes are not interchangeable with Kentik enums. |
| CoreDNS health, NTP offset/reach/stratum, collector health | No equivalent field was established in the reviewed native contracts. |
| Other tenant-specific or future metrics | Continue lossless original export until exact meaning, units and required dimensions have been reviewed. |

Thus absence of a native alias does not remove a collected metric. Native DNS
query-result and DDNS widgets should continue using the existing source counters
with Kentik's per-second counter transformation. For native DHCP counters use a
counter-to-rate transformation; for `acks-rate` and `query-rate` use **None**.
Do not sum cumulative counters over the selected time range.

## Preview and rollback

Native aliases default to enabled starting with version 0.1.7. Existing
configuration files remain valid and existing saved mappings are reused.
After installing such a build, preview without sending metrics or consuming the
DHCP rate baseline:

```bash
cd ~/infoblox-kentik
sudo docker compose exec collector python -m collector native-preview
```

This prints native line protocol and diagnostic counts. It performs the same
Infoblox reads as `check`; it does not contact Kentik ingestion or change device
configuration. The preview intentionally omits `acks-rate`, which is produced by
normal scheduled collection after two valid ACK samples. Exit status is nonzero
for failed collection, rejected aliases, or no native output.

To disable aliases, set `"native_metrics": false` in the mounted `config.json`
and restart the collector. No token re-entry or OPHID re-selection is needed.
For rollback to a version predating this option, remove `native_metrics` from
the JSON first, because older releases reject unknown configuration keys.
Already accepted native data remains subject to Kentik retention.

The CPU experiment proved ingestion and Metrics Explorer visibility, **not**
native device-overview support. An ICMP-only device still displayed no CPU in
its overview. These mappings do not change that classification or enable SNMP.
The other aliases have schema and offline transport coverage; live validation
in a tenant remains required before relying on them for alerts.

References: [Kentik custom-metrics ingestion](https://kb.kentik.com/docs/kentik-nms-configuration),
[Kentik NMS devices](https://kb.kentik.com/docs/nms-devices).
