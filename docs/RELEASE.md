Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

Version 0.1.1 fixes host discovery when Infoblox omits `results` on an empty
final inventory page. Previously, a valid host list followed by that page failed
with `Unexpected Infoblox host-list response.` Regression coverage reproduces
44 hosts followed by the empty response. Invalid/error envelopes still fail.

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
