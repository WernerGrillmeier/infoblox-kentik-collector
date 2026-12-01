# Initial validation record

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
