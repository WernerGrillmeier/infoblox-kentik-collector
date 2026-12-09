# Infoblox Kentik Collector

A standalone Docker container that reads Infoblox Portal monitoring data, converts
it to InfluxDB Line Protocol, and sends it to Kentik NMS through Telegraf.

Interactive setup supports hidden token paste, US/EU regions, and either all
OPHIDs (including future hosts) or an explicit selection. No InfluxDB server,
inbound port, Portal installation, or access to the monitored hosts is required.

**Version 0.1.9 is a first integration candidate.** Source contracts and offline
fixtures are tested. Live access to your tenant, the metric names it exposes, and
visibility in Kentik must be checked during installation. This is an independent
community project, not an official Infoblox or Kentik integration.

**Native measurements (since 0.1.7):** mapped devices also
receive reviewed native CPU, memory, DNS QPS, DHCPv4 counter/rate and service-state
measurements. Existing measurements and dashboards remain available. See the
[native mapping table, limitations and read-only preview](docs/NATIVE_METRICS.md).

**Version 0.1.9 fixes native DNS/DHCP conversion for Infoblox `service_id` labels, including ACK-derived rates.** Existing tokens and device mappings are reused.

## Data collected

| Source | Collection |
| --- | --- |
| Infoblox Metrics Endpoint | Host and protocol samples actually exposed by the account, with an identifiable OPHID label |
| Infrastructure Management | Last-known host status, disconnected indicator and maintenance status when supplied |
| Host service inventory | DNS, DHCP, DFP and other deployed services' reported states |
| Collector | Collection success, API availability, sample counts, missing selected hosts and collection duration |

The collector does not invent a fixed CPU/DNS/DFP metric catalogue. Setup reads
the available samples and matches the actual OPHID label against registered host
IDs. You can list the available measurements and select metric-name patterns.
Infoblox documents CPU, memory, port and protocol metrics for its Metrics Endpoint;
the actual subset depends on your hosts, permissions and subscriptions.

Threat Defense coverage here means the DFP service state and the host/protocol
metrics returned by that endpoint. **Security-event aggregation, threat-category
counts and blocked-query reports are not implemented in 0.1.9.** The published
DNS Events schema identifies a network/DFP by name but has no OPHID field. Guessing
that relationship would make host selection unreliable. Tenant-wide and other
samples without an attributable OPHID are omitted in both selection modes.

## Requirements

- Docker Engine with Docker Compose v2 on Linux, or Docker Desktop using Linux
  containers on Windows/macOS. Release CI targets AMD64 and ARM64.
- Outbound HTTPS access to your Infoblox Portal region and Kentik ingestion region.
- An Infoblox service-account API key with **Customer Metrics** permission and
  read access to Infrastructure host details. Do not grant write access for this tool.
- Kentik NMS/custom-metrics access, a Kentik account email and its API token.

## Quick start

The public image is `ghcr.io/wernergrillmeier/infoblox-kentik-collector:0.1.9`
for Linux AMD64 and ARM64. No Git, Python installation, registry login or local
build is needed.

Download [compose.yaml from release v0.1.9](https://github.com/WernerGrillmeier/infoblox-kentik-collector/releases/download/v0.1.9/compose.yaml)
into an empty directory and open a terminal there. On a Linux VM:

```sh
mkdir infoblox-kentik
cd infoblox-kentik
curl -fL -o compose.yaml https://github.com/WernerGrillmeier/infoblox-kentik-collector/releases/download/v0.1.9/compose.yaml
```

Then run these commands (also supported in PowerShell and CMD):

```text
docker compose --profile tools pull
docker compose run --rm setup
docker compose run --rm collector check
docker compose up -d collector
docker compose logs -f collector
```

The setup wizard offers only `us` and `eu` for the Infoblox region. It asks for
regions, tokens (hidden while pasting), Kentik email,
host selection, optional Kentik device mapping, metric patterns and interval. Choose `all` or host numbers such
as `1,3`. It checks both Infoblox reads before saving. Setup does not submit a
Kentik test point; starting the collector begins delivery.

The initial read-only `check` returns a nonzero exit code for missing selected
hosts, unreadable sources or no matching metric samples. Nothing is sent to
Kentik by `check`, `hosts`, `catalog`, `validate`, or `setup`.

In Kentik's **Metrics Explorer**, look for `infoblox_collector` and measurements
starting with `infoblox_source_`. Filter by `collector_id` and `ophid`. Confirm
values for one known server and check logs for HTTP output errors. Custom metric
ingestion is not an automatic NMS device-discovery or device-enrollment workflow.

## Configuration and token handling

Setup writes only to the local `config/` directory:

```text
config/
  config.json
  .secrets/
    credentials-<generation>.json
```

`config.json` contains no authentication tokens. A separate credentials file
contains `infoblox_token`, `kentik_email`, and `kentik_token`. These secrets are
plaintext protected by filesystem access controls, **not encrypted at rest**.
The entire directory is excluded from Git and from the Docker build context.
Protect it with the host's permissions and disk encryption; do not upload it.

Setup runs as root only to initialize the bind mount and assign generated files
to UID/GID 10001. The monitoring container runs as UID/GID 10001, with a read-only
root filesystem and read-only configuration. On Windows/macOS, host access is also
governed by the directory's native ACLs. Use a dedicated `config/` directory.

At runtime a restrictive Telegraf configuration containing the Kentik credential
is generated in `/tmp`, which Compose mounts as tmpfs. The Infoblox credential
is used only by the collector. No secret is passed in command arguments, printed
by diagnostics, included in metric output, or baked into an image.

To rotate tokens or change selection:

```text
docker compose stop collector
docker compose run --rm setup
docker compose up -d collector
```

An empty token prompt keeps its current value. Setup switches to new credentials
atomically and removes the previous credential file after a successful save.
Changes take effect on restart. Do not run setup and monitoring concurrently.

For unattended setup, provision `config/config.json` using
`examples/config.json` and a credentials JSON file under `config/.secrets/`
through your secret manager. Set `secrets_file` to its basename. Grant UID 10001
read access; on Linux use mode 0700 for `.secrets/` and 0600 for the files.
The container never requires interactive input after configuration.

## Selection and metric semantics

### Device mapping during setup

Setup saves confirmed OPHID-to-device associations locally. Starting with 0.1.6,
the collector uses them to add `device_id` and `device_name` as Influx tags on
every mapped host's source metrics, host/service status and derived DHCP LPS.
Mappings saved by 0.1.5 take effect on upgrade without rerunning setup.
Unmapped hosts retain their existing output; collector-wide health has no device
labels. Measurement names, field types, values and OPHID selection are unchanged.

Choose `y` to read existing Kentik devices using the entered email/token and selected
US/EU region. The token needs **`admin.device:read`** in addition to its existing
metric permissions. The only Kentik request made by setup is
`GET /device/v202504beta2/device`; setup never creates or updates devices and never
sends metric samples. Choose `n` to skip this step without a Kentik inventory request.

For each selected Infoblox host, the wizard suggests an existing mapping or an
exact name/IP match. Enter confirms the displayed suggestion; a listed number or
`id:<device ID>` selects another device. Ambiguous matches require an explicit
choice. `0` leaves the host unmapped, and a Kentik device can be assigned to only
one OPHID. The device list distinguishes reported NMS configuration from devices
without it; mapping does not perform NMS onboarding. The IP comparison uses
Infoblox's host `ip_address`, not its potentially shared NAT address.

Confirmed entries are stored in `config/config.json`, separate from tokens:

```json
"device_mappings": {
  "example-ophid": {
    "device_id": "12345",
    "device_name": "example-dns-server"
  }
}
```

These are illustrative values; each installation discovers and chooses its own
hosts and devices. All stored IDs and names are rechecked against Kentik inventory
when reviewing mappings. A renamed device is presented with its current name;
a deleted device requires a replacement or an unmapped choice. Completing a review
replaces saved mappings with the choices for the currently selected hosts.
Skipping preserves existing mappings. After changing regions or credentials,
existing mappings must be reviewed before setup can save; previous associations
are not suggested in the new context.

In `all` mode, future hosts still enter monitoring exactly as before. They remain
unmapped until setup is rerun. There are no runtime Kentik inventory calls;
rerun setup to refresh device names or replace deleted/reassigned devices. Rerun setup using the reconfiguration commands above;
Enter at each token prompt reuses the saved token. Cancelling or failing an API
read leaves existing configuration and credentials untouched.

Old configurations load with an empty mapping. Releases before 0.1.5 do
not recognize `device_mappings`; retain your previous configuration for rollback.
The mapping API contract is defined in Kentik's
[DeviceService schema](https://github.com/kentik/api-schema-public/blob/master/proto/kentik/device/v202504beta2/device.proto).

### Verify device attribution in Kentik

After upgrading, inspect recent samples in Metrics Explorer using an existing
`infoblox_source_*` measurement. Filter by your mapped `device_id` and check its
`ophid` and `device_name`. Repeat for host/service status and `infoblox_dhcp_lps`
after two successful collection cycles. Existing dashboards can continue to
filter by OPHID; device dimensions are now available for new filters/grouping.

Only newly emitted samples carry the device tags. Adding or changing tags starts
a new time-series identity, so historical samples are not relabeled and dashboard
counter-rate calculations may need fresh samples. DHCP rate calculation uses the
original source identity before adding device metadata, preserving its baseline
across mapping edits; container restarts still require two samples.

Device labels do not create devices, change their monitoring templates, or convert
these custom measurements to Kentik's built-in SNMP/OpenConfig schemas. Visibility
in native device panels depends on their configured measurements; verify the live
tenant view rather than assuming every built-in panel will populate.

### Monitoring selection

- `mode: "all"`, `ophids: []`: export every attributable host sample. Newly
  appearing OPHIDs are included automatically.
- `mode: "selected"`, `ophids: ["id-a", "id-b"]`: exact matching, never substring
  matching or fallback to all. Missing selected hosts produce a failure signal.
- `ophid_label`: discovered during setup by matching labels to real inventory
  OPHIDs. If no unambiguous label exists, setup fails without replacing the
  previous configuration. Display names are never substituted for identifiers.
- `metric_include` and `metric_exclude`: shell-style patterns matched against
  original sample names; exclusion wins. These affect source metrics, not
  collector diagnostics. Host/service states can separately be disabled with
  `host_status` / `service_status`.
- Source measurement `example_cpu_ratio` becomes
  `infoblox_source_example_cpu_ratio` with numeric field `value`. Source labels
  are preserved with an `ib_` prefix; normalized `ophid` and `collector_id` tags
  are also added. Preserving labels avoids merging interfaces, CPUs or histogram
  buckets. Review `catalog` and `collect` output locally before cloud delivery:
  metric labels may include infrastructure names or addresses.
- Source timestamps are preserved. Samples without timestamps use the collection
  time, which is **not proof that the original host observation is fresh**. Host
  states are last-known values; `disconnected=1` must be checked even when
  `state_online=1`. Missing fields are omitted or explicitly classified unknown.
- Original counters are preserved. Version 0.1.7 also emits `infoblox_dhcp_lps`,
  an ACK-derived DHCPv4 rate including renewals, calculated from consecutive
  `onprem_kea_pkt4_ack_sent` samples. See [rate semantics and dashboard setup](docs/METRICS.md#dhcp-lps-including-renewals-013).
  In Kentik, use `leases_per_second`, Average aggregation, and Transformation **None**.
  Startup, resets and long gaps require a new baseline before emitting a rate.
- NaN/infinite values are omitted and counted. Samples without OPHID are counted
  as unattributed and omitted. Duplicate output identities reject that source
  batch instead of silently overwriting one series with another.

See [docs/METRICS.md](docs/METRICS.md) for field definitions and alert suggestions.

## Metric catalogue by category

The following **34 measurements** were observed in a live deployment on
2026-12-01: **30 source measurements and 4 collector-generated measurements**.
This is an observed catalogue, not a fixed vendor-wide list or a guarantee that
every host exposes every metric. Source availability depends on the tenant,
deployed services, permissions, OPHID selection and metric filters. The collector
discovers source metrics dynamically, so additional measurements may appear.

All source measurements below use the numeric field **`value`** and retain the
source's units and counter/gauge semantics.

### DNS — 6 measurements

```text
infoblox_source_onprem_named_qps
infoblox_source_onprem_named_success_queries_total
infoblox_source_onprem_named_failure_queries_total
infoblox_source_onprem_named_recursion_queries_total
infoblox_source_ddi_dns_ddns_updates_total
infoblox_source_onprem_coredns_health
```

These cover DNS queries per second, cumulative successful/failed/recursive
queries, DDNS updates and CoreDNS health. QPS is already a rate; cumulative
counters require an elapsed-time rate calculation when charting activity per second.

### DHCPv4 — 6 measurements

```text
infoblox_source_onprem_kea_pkt4_discover_received
infoblox_source_onprem_kea_pkt4_offer_sent
infoblox_source_onprem_kea_pkt4_request_received
infoblox_source_onprem_kea_pkt4_ack_sent
infoblox_source_onprem_kea_pkt4_received
infoblox_source_onprem_kea_pkt4_sent
```

These are packet counters. The ACK counter also supplies the derived DHCPv4
LPS estimate below, including renewals.

### Host resources and status — 12 measurements

```text
infoblox_source_onprem_host_cpu_percentage
infoblox_source_onprem_host_cpu_percentage_combined
infoblox_source_onprem_host_memory_usage_total
infoblox_source_onprem_host_memory_usage_used
infoblox_source_onprem_host_info
infoblox_source_onprem_host_composite_status
infoblox_source_onprem_host_infra_status
infoblox_source_onprem_host_infra_individual_status
infoblox_source_onprem_host_infra_last_error_timestamp
infoblox_source_onprem_host_last_degraded_timestamp
infoblox_source_onprem_host_last_disconnected_timestamp
infoblox_source_onprem_host_service_status
```

These cover CPU, memory, host information, reported infrastructure/service states
and timestamps of reported errors, degradation or disconnection. Source status
encodings are preserved; the normalized state fields below provide explicit names.

### Time synchronization — 3 measurements

```text
infoblox_source_onprem_ntp_offset_milliseconds
infoblox_source_onprem_ntp_reach_octal
infoblox_source_onprem_ntp_stratum
```

These expose NTP offset, reachability and stratum.

### Configuration and container information — 3 measurements

```text
infoblox_source_configgenerator_host_maintenance_window
infoblox_source_configgenerator_rollout_timestamp
infoblox_source_hostapp_container_info
```

These expose maintenance-window, configuration-rollout and container information.

### Collector-generated measurements — 4 measurements

| Measurement | All supported fields |
| --- | --- |
| `infoblox_dhcp_lps` | `leases_per_second` |
| `infoblox_host_status` | `state_online`, `state_degraded`, `state_error`, `state_offline`, `state_pending`, `state_awaiting_approval`, `state_unknown`, `disconnected`, `maintenance` |
| `infoblox_service_status` | `state_started`, `state_starting`, `state_stopping`, `state_stopped`, `state_error`, `state_unknown` |
| `infoblox_collector` | `inventory_ok`, `metrics_ok`, `rates_ok`, `success`, `hosts_selected`, `hosts_missing`, `samples_received`, `samples_selected`, `samples_unattributed`, `samples_filtered`, `samples_nonfinite`, `duration_seconds` |

Normalized state fields use **1 or 0**. Host state is last-known;
`disconnected` and `maintenance` are emitted only when supplied by inventory.
Collector fields describe read/rate-processing success, selected/missing hosts,
per-poll sample counts and collection duration in seconds.

DHCP LPS uses `(ACK_now - ACK_previous) / elapsed_seconds`. It includes renewals
and other ACK responses, including retransmissions; it is not a count of unique
new leases. Use **`leases_per_second`**, Average aggregation and Transformation
**None** in Kentik. The old `value` field may contain inflated historical rates
from version 0.1.2 and must not be used for this widget.

Every measurement includes `collector_id`; host-scoped measurements include
`ophid`. Source labels are preserved with an `ib_` prefix, such as `ib_host`.
Normalized service status also includes `service_id` and `service_type`.

To list the source measurements currently returned for your configured OPHIDs
and filters, run this from your Compose directory while the collector is running:

```sh
docker compose exec collector python -m collector catalog
```

`catalog` lists source measurements and tag keys; it does not include the four
collector-generated measurements above. Threat-category counts, blocked-query
reports and security-event aggregates are **not currently collected**.

## Diagnostics

```text
docker compose run --rm collector validate
docker compose run --rm collector hosts
docker compose run --rm collector catalog
docker compose run --rm collector check
docker compose run --rm collector collect
docker compose ps
```

`collect` prints actual line protocol to stdout and errors to stderr; it does not
send data. Treat its output as private operational data. `catalog` shows metric
names/tag keys without sample values. Docker health indicates recent successful
**collection**, not acknowledgement from Kentik. Check Telegraf's logs and Kentik
itself for delivery verification. Docker restart policy does not restart a merely
unhealthy container; the running agent keeps attempting collection automatically.

HTTP 401/403 usually means the wrong key, region or permissions. Empty metrics
may mean Customer Metrics is unavailable for the selected hosts. Unknown OPHID
labels require inspecting your tenant's actual export; do not disable filtering
as a workaround. TLS verification is always enabled and redirects are refused.
For a corporate CA, mount its PEM bundle and set `SSL_CERT_FILE` for Python;
configure Telegraf's `tls_ca` in the runtime template if Kentik traffic also uses
TLS inspection. Do not disable verification. Redirect refusal applies to the
Infoblox transport; Telegraf uses its own HTTP client against the fixed Kentik URL.

Collection defaults to 60 seconds. Timeouts, retry count, response bytes, sample
count and inventory page count are bounded; optional settings are defined in
`collector/config.py`. Requests honor `Retry-After` within the collection budget.
If the server requests a longer delay, the current collection fails instead of
sleeping indefinitely. HTTP 429 cooldowns are retained in tmpfs across scheduled
collections (but not container restarts). Inspect rate-limit errors and increase
the poll interval.

Telegraf batches at most 1,000 metrics per request and buffers up to 20,000
metrics in memory. A long Kentik outage, buffer overflow, process restart, or
non-retryable output rejection can lose samples. There is no durable backlog or
historical replay in this version. All-mode still downloads the same account-wide
snapshot as selected-mode: OPHID filtering happens locally, since Infoblox's
published Metrics Endpoint has no server-side OPHID query parameter.

## Move to another host

Stop the old collector, copy `compose.yaml` and the complete private `config/`
directory to the new host using a protected transfer, and run the quick-start
commands there. Preserve the `.secrets/` subdirectory and permissions. You can
instead run setup again with new tokens. There are no absolute workstation paths,
host-specific dependencies, or application database to migrate. Do not run two
copies with the same `collector_id` and overlapping host selection.

## Development and publishing

GitLab is the primary development and CI location. GitHub receives a one-way
code mirror and continues to host public releases and the GHCR container image.
Maintainers push changes and version tags to GitLab; direct edits to the GitHub
mirror can stop synchronization because divergent refs are preserved.

Python 3.13 is the reference runtime. Create a virtual environment and run:

```text
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m compileall -q collector tests
```

Tests use synthetic fixtures; their sample names are not promised Infoblox metric
names. With Telegraf installed, run `python tests/telegraf_smoke.py` with the
project root on `PYTHONPATH`. GitLab CI runs Linux unit tests and the same smoke
test inside AMD64 and ARM64 images (ARM64 uses QEMU on the AMD64 runner). It checks real
exec parsing and HTTP output against a local receiver using fake credentials.

To build from source, download or clone the repository and explicitly use the
development override:

```text
docker compose -f compose.yaml -f compose.build.yaml build
docker compose -f compose.yaml -f compose.build.yaml run --rm setup
docker compose -f compose.yaml -f compose.build.yaml up -d collector
```

The included MIT license permits public reuse. Keep the community-project
disclaimer when publishing. Forks should update the release links and default
image in `compose.yaml` for their own repository. Never publish `config/`.

GitLab pushes trigger CI. A protected version tag such as `v0.1.9`
publishes `ghcr.io/wernergrillmeier/infoblox-kentik-collector:0.1.9` only after
all test/container jobs pass. The workflow checks the tag against the Python
version, waits for the exact tag commit to reach GitHub, and attaches a
ready-to-use `compose.yaml` to the GitHub release. Existing image versions and
installation assets are preserved when retrying a release. Set GHCR package visibility
to public after the initial publication. Releases use explicit version tags;
there is no moving `latest` tag. To upgrade, read the release notes, replace
`compose.yaml` with the new release's file, run `docker compose --profile tools pull`,
then `docker compose up -d collector`. Preserve your private `config/` directory.

Maintainer setup: assign a Docker-capable GitLab runner with the `collector` tag
and AMD64/ARM64 execution support. Protect `v*` tags. Add `GITHUB_RELEASE_TOKEN`
as a **protected, masked and hidden** CI/CD variable with variable expansion
disabled. Use a GitHub classic PAT with `write:packages` (which includes reading
packages) and `public_repo` for the public release/asset API; do not grant private
repository access or package deletion. Store the token only in GitLab's CI/CD
settings. Protected default-branch pipelines check GitHub account/repository access
and GHCR authentication without publishing anything. GitHub Actions should be
disabled after this pipeline is configured.
Forks must update the fixed owner/repository in both `ci/publish.sh` and
`ci/github-release.py`. The release scripts never need Infoblox or Kentik tokens.

Update the version in `collector/__init__.py`, `Dockerfile` and `compose.yaml`
together. Base runtime uses Python 3.13 on Debian Bookworm; Telegraf is pinned to
1.40.4 and the parser to 0.26.0. Review and rebuild for dependency updates.

## API references

- [Infoblox Metrics Endpoint OpenAPI](https://csp.infoblox.com/apidoc/docs/CustomerMetrics)
- [Infoblox Infrastructure Management OpenAPI](https://csp.infoblox.com/apidoc/docs/Infrastructure)
- [Infoblox DNS Events OpenAPI](https://csp.infoblox.com/apidoc/docs/DNSEvents)
- [Kentik NMS custom metrics and authentication](https://kb.kentik.com/v1/docs/kentik-nms-configuration)
- [Kentik's Telegraf integration example](https://www.kentik.com/blog/using-telegraf-to-feed-api-json-data-into-kentik-nms/)

Schema review date: 2026-12-01. Public API documentation is evidence of the
contract, not proof of access or available measurements in a particular tenant.
