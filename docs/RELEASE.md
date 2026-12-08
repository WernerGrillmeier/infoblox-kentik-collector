Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

Version 0.1.6 activates the device mappings saved during setup. Every mapped
host's source metrics, host/service status and DHCP LPS now include device_id and
device_name as Influx tags. Existing 0.1.5 mappings are used automatically after
upgrade. Unmapped hosts and collector-wide health retain their previous output.

Measurement names, numerical fields, selection and rate calculations are unchanged.
Device metadata is added after rate calculation, so mapping changes do not reset
its source baseline. No runtime inventory calls, device creation, schema migration
or dashboard edits are introduced.

New tags apply only to new samples and introduce new time-series identities.
Historical samples are not relabeled. Verify recent samples in Metrics Explorer
using the mapped device_id, ophid and device_name. Built-in NMS device panels
may require compatible measurement schemas or templates; labels alone do not
convert custom measurements into built-in SNMP metrics.

To upgrade, preserve config/ and replace compose.yaml with the attached file:

```text
docker compose --profile tools pull
docker compose up -d collector
```

If mappings are not configured, stop the collector, run
`docker compose run --rm setup`, then start it again. Device discovery requires
admin.device:read on the Kentik token. Blank token prompts reuse saved credentials.
Rerun setup to refresh device names or change mappings, then restart collection.
Container restarts require two fresh samples for DHCP LPS.

For a fresh installation, download the attached compose.yaml to an empty directory,
pull the images, run setup, run `docker compose run --rm collector check`, and start
the collector. No Git, Python installation or local build is needed.

Validation: 92 unit tests and real Telegraf serialization/HTTP smoke checks for
AMD64 and ARM64, including device-name escaping and labels on derived DHCP LPS.
Live device attribution in your Kentik tenant still needs verification after upgrade.
Credentials remain in local configuration; never upload config/.
