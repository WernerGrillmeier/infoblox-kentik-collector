# Metric reference

Every measurement has a `collector_id` tag. Host-scoped measurements also have
an `ophid` tag. Do not aggregate unrelated counter types or different collectors
without an explicit monitoring query.

| Measurement | Fields | Meaning |
| --- | --- | --- |
| `infoblox_source_<source_sample_name>` | `value` (float) | Original sample, preserving units and counter/gauge semantics from Infoblox. All nonempty original labels become `ib_<label>` tags. |
| `infoblox_host_status` | `state_online`, `state_degraded`, `state_error`, `state_offline`, `state_pending`, `state_awaiting_approval`, `state_unknown` | One-hot **last-known** composite state. |
| `infoblox_host_status` | `disconnected` (when supplied) | 1 when Infoblox reports a disconnection timestamp, otherwise 0. Can coexist with last-known online state. |
| `infoblox_host_status` | `maintenance` (when supplied) | 1 for enabled, 0 for disabled. |
| `infoblox_service_status` | `state_started`, `state_starting`, `state_stopping`, `state_stopped`, `state_error`, `state_unknown` | One-hot service state; additional `service_id` and `service_type` tags. Includes DFP where deployed. |
| `infoblox_collector` | `inventory_ok`, `metrics_ok` | 1 for successful read/validation of that source. |
| `infoblox_collector` | `success` | 1 when both reads succeed, some selected source samples exist and no explicitly selected host is absent from inventory. |
| `infoblox_collector` | `hosts_selected`, `hosts_missing` | Selected hosts in inventory; configured OPHIDs absent from inventory. |
| `infoblox_collector` | `samples_received`, `samples_selected`, `samples_unattributed`, `samples_filtered`, `samples_nonfinite` | Per-collection sample counts, not cumulative counters. |
| `infoblox_collector` | `duration_seconds` | Wall duration of collection. |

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
