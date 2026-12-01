Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

Version 0.1.4 limits the interactive Infoblox region selection to `us` and `eu`.
The custom-origin option and URL prompt have been removed. Existing US/EU
configurations retain their selected region when setup is rerun.

This release also includes the 0.1.3 fix for scientific-notation OpenMetrics timestamps that could inflate
DHCP LPS by one billion in 0.1.2. The corrected `infoblox_dhcp_lps` measurement
uses the new `leases_per_second` field (ACKs/second), excluding bad historical
`value` samples from new dashboards. Old rate baselines are discarded automatically.

The rate uses the change in `onprem_kea_pkt4_ack_sent` divided by elapsed seconds,
separately for every source series and selected host. Raw ACK counters remain
available. No configuration change or setup rerun is needed.

Allow two successful polling cycles after startup. Counter resets and long gaps
warm up a new baseline instead of emitting misleading rates. In Kentik select
the measurement `infoblox_dhcp_lps`, field `leases_per_second`, group by `ib_host`, Average aggregation and
Transformation None. Do not apply a second rate/counter transformation.

The rate is an ACK-based proxy, not a count of unique new leases. It includes
renewals and other ACK responses. See docs/METRICS.md for limitations.

To upgrade, replace your existing `compose.yaml` with the attached file and pull
the image. Preserve the local `config/` directory. If initial setup failed, rerun
setup; otherwise restart the collector with `docker compose up -d collector`.

Download the attached `compose.yaml` into an empty directory. With Docker Engine
and Docker Compose v2 installed, run:

```text
docker compose --profile tools pull
docker compose run --rm setup
docker compose run --rm collector check
docker compose up -d collector
docker compose logs -f collector
```

No Git, Python installation or local image build is required. The setup wizard
prompts for Infoblox and Kentik credentials and either all or selected OPHIDs.
Credentials stay in the local `config/` directory; do not upload it.

This is an initial community integration. CI checks synthetic fixtures and real
Telegraf output inside both container architectures. Live tenant access, metric
availability and Kentik delivery must be verified with your credentials. Threat
Defense coverage includes service state and available host/protocol metrics;
security-event aggregation and blocked-query reports are not included.
