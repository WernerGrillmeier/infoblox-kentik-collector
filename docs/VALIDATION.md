# Initial validation record

## Version 0.1.9 protocol service metadata

All 109 local unit tests passed. Regression coverage reproduces the 16 reported
DNS/DHCP source groups with synthetic identities, verifies native conversion and
fractional ACK rates, and retains rejection of multiple services per OPHID. A
service identity change starts a fresh rate baseline. Real Telegraf fixtures now
include service_id on DNS QPS, DHCP ACK counters and derived rates.


## Version 0.1.8 host metadata compatibility

Regression coverage reproduces the reported CPU values/ages and the source-label
shape using synthetic host and pool identities. Tests retain rejection of multiple
series and mismatched memory pairs. Real Telegraf fixtures now include host_id
and pool_id for CPU, memory, DNS QPS and DHCP counters/rates.


## Version 0.1.7 native metric aliases

Date: 2026-12-09. Release validation is recorded in the associated GitLab pipelines.

- 104 offline unit tests passed on Python 3.13, covering schema types, service
  enums, OPHID/source filtering, ambiguous dimensions, memory pairing, timestamp
  freshness, counter precision, compatibility mode and read-only previews.
- Expanded real-Telegraf CI coverage to include native INT CPU/memory/QPS,
  integer DHCP counters, fractional ACK rates and service states alongside the
  original output. Both AMD64 and ARM64 container jobs exercise that smoke test.
- Contracts use the 2026-12-08 Kentik schema export and 2026-12-09 live CPU probe.
  The probe verified native CPU ingestion and Metrics Explorer visibility;
  the ICMP-only device overview remained blank.
- Other native aliases still require live tenant verification. See
  [native mappings and limitations](NATIVE_METRICS.md).

## Version 0.1.3 timestamp correction

All 60 local unit tests pass. The reported scientific timestamp
`1.796134839e+09` reproduces the pinned parser's incorrect 1796134839-nanosecond
result. Normalization now preserves 1796134839000000000 nanoseconds, including
fractional precision, quoted labels and sample exemplars. Regression coverage
checks bounded exponents, old-state invalidation and a two-ACK increase over
30 seconds producing 0.06666666666666667 ACK/s in `leases_per_second`.
The real Telegraf container fixture uses the same scientific-timestamp path.
CI results and live tenant verification remain separate from local unit tests.

## Version 0.1.2 DHCP ACK rate

All 55 local unit tests pass. New coverage checks the elapsed-time rate, zero
activity, resets, outages, missing series, duplicate/out-of-order timestamps,
separate hosts/services, persisted/corrupt state, tenant isolation, concurrent
writers, OPHID filtering and read-only checks preserving the baseline.
The Telegraf container smoke test now asserts delivery of a derived 2.5 ACK/s
point as part of its eight-point synthetic batch. CI and live validation are
recorded separately; local unit tests alone do not prove tenant delivery.

## Version 0.1.1 pagination correction

The first EU tenant diagnostic on ARM64 returned 44 dictionary rows in `results`,
without page metadata, followed by a JSON object with neither `results` nor page
metadata. Version 0.1.0 rejected that final response. Version 0.1.1 accepts an
empty inventory envelope with omitted `results`; malformed and error envelopes
still reject the collection rather than exporting partial inventory.

All 46 local unit tests pass, including the 44-host pagination regression,
empty first-page variants, and malformed/error responses after a valid page.
This verifies the reported response structure with synthetic data. Live setup,
metric discovery and Kentik delivery still require a tenant-side retry.

## Initial version 0.1.0 checks

Date: 2026-12-01. Version: 0.1.0.

Completed locally on Windows with Python 3.13:

- 43 offline unit tests, including interactive setup with simulated input,
  credential rotation, exact OPHID selection, paginated inventory, redirects,
  bounded retries and cross-poll rate-limit cooldown, parser errors, histograms,
  nanosecond timestamps, missing data and generated Telegraf TOML.
- Python compilation and CLI help/version checks.
- Compose and GitHub Actions YAML parsing and version consistency checks.
- Review of the public Infoblox Metrics Endpoint and Infrastructure schemas.
- Confirmation that the selected Python and Telegraf Docker tags have Linux
  AMD64 and ARM64 images.

Completed in [GitHub Actions run 46636568055](https://github.com/WernerGrillmeier/infoblox-kentik-collector/actions/runs/46636568055):

- Windows and Linux unit-test jobs.
- Native Linux AMD64 and ARM64 Docker builds, container ownership and runtime
  checks, and real Telegraf exec-to-HTTP smoke tests with synthetic credentials.

Not yet completed:

- Live Infoblox authentication, tenant-specific label discovery and metric
  availability: no customer token was supplied or read from unrelated systems.
- Live Kentik ingestion and Metrics Explorer verification: no customer account
  was used.

Before production use, run the README quick start against a test tenant,
select one OPHID, compare its source values with Kentik, then exercise all-host
mode and a token rotation. Offline fixture results do not establish live API
compatibility or delivery.
