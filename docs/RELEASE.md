Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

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
