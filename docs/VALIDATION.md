# Initial validation record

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

Not yet completed:

- Docker image build/run and container ownership smoke tests: Docker is not
  installed on the development workstation.
- The real Telegraf exec-to-HTTP smoke test: downloading the official Windows
  binary returned HTTP 403. The test is included and runs in container CI.
- Live Infoblox authentication, tenant-specific label discovery and metric
  availability: no customer token was supplied or read from unrelated systems.
- Live Kentik ingestion and Metrics Explorer verification: no customer account
  was used.
- GitHub Actions and image publication: these run after the project is uploaded
  to its own GitHub repository. No remote repository is configured in this copy.

Before a public release, run CI and the README quick start against a test tenant,
select one OPHID, compare its source values with Kentik, then exercise all-host
mode and a token rotation. Offline fixture results do not establish live API
compatibility or delivery.
