Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

Version 0.1.5 adds optional OPHID-to-Kentik-device mapping during interactive setup.
After token entry and host selection, setup reads existing Kentik devices, suggests
exact name/IP matches, and lets you confirm, manually choose, or leave each host
unmapped. Confirmed device IDs and names are saved in local configuration.

The Kentik token needs `admin.device:read` for this optional inventory read.
Setup does not create or update Kentik devices. This release only stores the
associations: metric output, device labels, schemas and dashboards are unchanged.

Existing configurations work without rerunning setup. To use mapping, stop the
collector and rerun setup after upgrading. Blank credential prompts reuse saved
credentials. Cancellation or an API failure preserves the previous configuration.
Keep a protected backup of the previous config directory before rerunning setup:
older releases do not recognize the new `device_mappings` configuration key.

To upgrade, replace your existing `compose.yaml` with the attached file, preserve
your local `config/` directory, and run:

```text
docker compose stop collector
docker compose --profile tools pull
docker compose run --rm setup
docker compose run --rm collector check
docker compose up -d collector
```

For a fresh installation, download the attached compose.yaml into an empty
directory and run the same commands, omitting the initial stop command. No Git,
Python installation or local image build is required. Tokens stay in local
configuration; do not upload the config directory.

Validation includes 88 unit tests and container checks on both architectures.
Live device discovery and matching should be verified with your tenant.
All existing collection behavior, including ACK-based DHCP leases per second,
is preserved. This is an independent community integration.
