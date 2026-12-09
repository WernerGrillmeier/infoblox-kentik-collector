# Single-device native CPU compatibility test

This opt-in experiment tests whether an API-only device's CPU can populate
Kentik's native device overview. It is not a permanent collector feature and
does not change device onboarding, templates, configuration or normal metrics.
It runs inside an existing 0.1.6 collector on ARM64 or AMD64; no rebuild is needed.

The native CPU link on the working NMS device overview was inspected on
2026-12-09. Its Metrics Explorer query selects `/system/cpus/summary`, metric
`utilization` (gauge), grouped/filtered by device ID. It displays percent.
The helper additionally reads the tenant's live schema before every run and
requires the exact field, percent unit, numeric type and supported dimensions.
Unknown schema contracts stop the experiment without sending anything.

Only `onprem_host_cpu_percentage_combined` for one explicitly supplied, monitored
and mapped OPHID is eligible. Exactly one finite sample from 0 to 100 is required.
No per-core summing, idle inversion, ratio scaling, missing-data zeros or fabricated
readings are used. An INT schema rounds half up to whole percent; FLOAT preserves
the original fractional percentage. The normal source measurement is unaffected.
Source timestamps are retained and checked against a five-minute age limit;
future and repeated timestamps are rejected/skipped. Where Infoblox supplies no
timestamp, poll time is used and cannot prove that the underlying API value is fresh.

The native point uses the confirmed device_id and device_name. If the schema
supports origin, it is set to `infoblox-api-probe`; this does not impersonate SNMP.
No custom OPHID or collector dimensions are added to the native measurement.
Do not run against a device already receiving native CPU data from another source.

## Run from the Pi

Download `tools/native_cpu_probe.py` from a reviewed commit to the directory
containing the active compose.yaml. Substitute your mapped OPHID below.
The running collector must have its existing config directory mounted as usual.

Read-only preview (checks saved mapping against live device inventory, reads the
native schema, reads the API CPU value, and prints one line without ingestion):

```bash
sudo docker compose exec -T collector python - --ophid YOUR_OPHID < native_cpu_probe.py
```

Bounded send (six readings, one minute apart, approximately five minutes):

```bash
sudo docker compose exec -T collector python - --ophid YOUR_OPHID --send --samples 6 --interval 60 < native_cpu_probe.py
```

It reuses the locally mounted credentials; do not paste tokens into commands.
The Kentik token needs device inventory and metric-schema read access, plus its
existing custom-metric ingestion access. GETs use the fixed US/EU public API;
POSTs use the collector's existing regional metrics endpoint. TLS verification
is enabled, redirects are refused, error bodies are not printed and failed Kentik
requests are not retried. Infoblox reads retain the collector's bounded retry policy.
Concurrent normal collection keeps working; the experiment adds only these bounded
reads and native CPU points. No daemon is started. Ctrl+C cancels the foreground
test; its hard limit is ten polls with a 30–300 second interval. Already accepted
points remain in Kentik according to retention; stopping does not delete history.

## Verify the result

1. In Metrics Explorer choose `/system/cpus/summary` and CPU Utilization.
2. Filter Device ID to the mapped device and use the last 15 minutes. Confirm
   the real API reading is visible; HTTP acceptance alone does not establish this.
3. Refresh the Devices list and that device's overview; check the native CPU cell.
4. If Explorer shows CPU but the native cell stays blank, the remaining issue may
   be Kentik's ICMP-only classification or its overview enrichment/selection rules.
   Ask Kentik how API-only devices should be enabled for native vitals; do not
   switch on unsupported SNMP or fabricate source metadata.

The experiment stops automatically. No rollback or collector restart is required.
Do not enable it fleet-wide until the ingestion and overview result are verified.
