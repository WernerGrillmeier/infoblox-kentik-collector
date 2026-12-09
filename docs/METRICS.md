# Metric reference

Every original `infoblox_*` measurement has a `collector_id` tag. Host-scoped measurements also have
an `ophid` tag. Do not aggregate unrelated counter types or different collectors
without an explicit monitoring query.

Development builds also emit [reviewed Kentik native aliases](NATIVE_METRICS.md)
for mapped devices. Those use schema-defined `device_id`, `device_name`, and
`origin` dimensions instead of custom OPHID/collector tags. The linked reference
lists all source-to-native mappings, exact field types, service enums, exclusions,
diagnostic counts and the `native_metrics` compatibility switch.

| Measurement | Fields | Meaning |
| --- | --- | --- |
| `infoblox_source_<source_sample_name>` | `value` (float) | Original sample, preserving units and counter/gauge semantics from Infoblox. All nonempty original labels become `ib_<label>` tags. |
| `infoblox_dhcp_lps` | `leases_per_second` (float, ACKs/second) | DHCPv4 LPS estimate including renewals, derived from `onprem_kea_pkt4_ack_sent`. Preserves the counter's tags. This is a rate gauge, not a cumulative counter or a count of unique new leases. |
| `infoblox_host_status` | `state_online`, `state_degraded`, `state_error`, `state_offline`, `state_pending`, `state_awaiting_approval`, `state_unknown` | One-hot **last-known** composite state. |
| `infoblox_host_status` | `disconnected` (when supplied) | 1 when Infoblox reports a disconnection timestamp, otherwise 0. Can coexist with last-known online state. |
| `infoblox_host_status` | `maintenance` (when supplied) | 1 for enabled, 0 for disabled. |
| `infoblox_service_status` | `state_started`, `state_starting`, `state_stopping`, `state_stopped`, `state_error`, `state_unknown` | One-hot service state; additional `service_id` and `service_type` tags. Includes DFP where deployed. |
| `infoblox_collector` | `inventory_ok`, `metrics_ok` | 1 for successful read/validation of that source. |
| `infoblox_collector` | `rates_ok` | 0 if the runtime rate-state update fails; raw source metrics still emit and overall `success` becomes 0. |
| `infoblox_collector` | `success` | 1 when both reads succeed, some selected source samples exist and no explicitly selected host is absent from inventory. |
| `infoblox_collector` | `hosts_selected`, `hosts_missing` | Selected hosts in inventory; configured OPHIDs absent from inventory. |
| `infoblox_collector` | `samples_received`, `samples_selected`, `samples_unattributed`, `samples_filtered`, `samples_nonfinite` | Per-collection sample counts, not cumulative counters. |
| `infoblox_collector` | `duration_seconds` | Wall duration of collection. |

Since 0.1.6, all points associated with a configured OPHID mapping also carry
`device_id` and `device_name` string tags. This includes source metrics, host and
service status, and DHCP LPS. The tags come from confirmed local setup mappings;
source labels remain separately prefixed with `ib_`. Unmapped hosts and the
collector-wide health measurement keep their previous tags. Field types and
values are unchanged. Tags apply to future samples, not historical data. Native
NMS device panels may require compatible measurement schemas or templates.

Recommended first checks in Kentik:

1. Alert on absence of `infoblox_collector` for several collection intervals.
   This catches an unreachable collector or delivery failure, neither of which
   can reliably announce itself through the failed delivery path.
2. Alert on `success=0`, `inventory_ok=0` or `metrics_ok=0`.
3. Check `disconnected=1` before interpreting the last-known host state.
4. Inspect source sample freshness and counter resets before charting rates.
5. In selected mode, alert on `hosts_missing>0` and investigate hosts with no
   protocol samples. Overall collection success does not prove that every host
   exposes every desired metric.

Use the `catalog` command for actual source measurement names. This project
deliberately does not label synthetic test names as vendor-supported metrics.
It also does not install Kentik dashboards or alert policies automatically.

## DHCP LPS including renewals (0.1.3)

Version 0.1.3 corrects scientific-notation OpenMetrics timestamps before parsing.
Version 0.1.2 could misread these timestamps and inflate rates by one billion.
Use the new `leases_per_second` field; the old `value` field may contain invalid
historical rates. Old version-1 rate baselines are discarded automatically.

The collector computes `(ACK_now - ACK_previous) / elapsed_seconds` for each
fully labeled source series, after applying the configured OPHID and source
metric filters. Keep `onprem_kea_pkt4_ack_sent` included in those filters.
ACKs cover renewals as well as new allocations; retransmitted ACKs and other
ACK responses may also contribute. This is not a unique-lease count.

Two valid samples are needed. Counter decreases, negative values, intervals
longer than three configured polling intervals, and missing series produce no
rate until a new baseline exists. Unchanged counters produce zero. Repeated or
out-of-order timestamps do not advance the baseline. A reset that catches up
past the old count between polls cannot be detected from the counter alone.

Source timestamps are used where supplied; otherwise collection timestamps are
used. The rate is an interval average, not instantaneous throughput. Cached
source data without timestamps can produce alternating zeros and bursts.
State lives in `/tmp/collector/dhcp-rates.json` (tmpfs); container restarts require
two fresh samples. No credentials are stored in that file. `check` does not
consume the rate baseline; manually invoking `collect` does.

In Kentik Metrics Explorer choose measurement `infoblox_dhcp_lps`, metric `leases_per_second`,
group by `ib_host` (or `ophid`), Line visualization, Average aggregation and
Transformation **None**. The measurement is already per second: do not apply
Counter or Rate again. Title: `DHCPv4 LPS by host (ACKs, including renewals)`.
