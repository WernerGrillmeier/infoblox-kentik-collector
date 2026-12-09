Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

Version 0.1.8 fixes native conversion for Infoblox host metrics containing
`host_id` and `pool_id` metadata. Version 0.1.7 incorrectly rejected these labels,
even with one valid CPU sample per host. The fix accepts these labels while
retaining checks for multiple source series, stale timestamps, invalid values,
and mismatched memory pairs.

Native measurements remain available for mapped Infoblox hosts:

- CPU: `/system/cpus/summary` and `/devices/infoblox/system`.
- Memory percentage: `/devices/infoblox/system`.
- DNS QPS: `/devices/infoblox/dns`.
- DHCPv4 discovers, offers, requests and ACK counters, plus fractional ACKs/second:
  `/devices/infoblox/dhcp/ipv4`.
- Last-known service lifecycle state as Kentik enums:
  `/devices/infoblox/member/node/service`.

Every native record includes the confirmed `device_id`, `device_name`, and
`origin=infoblox-api`. Existing source measurements and dashboards remain available.
The saved device mappings are reused; no token re-entry or setup reset is needed.
Native integer fields use the schema's types, while ACK rates retain fractional
precision. Ambiguous source dimensions, invalid values and stale source samples
are omitted from native aliases and reported through collector diagnostics.

DNS result counters, total DDNS updates and other metrics without a verified
equivalent retain their existing measurements. Native paths do not change Kentik
device onboarding: the tested ICMP-only device still had no CPU in its overview,
although native CPU samples were visible in Metrics Explorer.

To upgrade, preserve config/ and replace compose.yaml with the attached file:

```bash
cd ~/infoblox-kentik
curl -fL -o compose.yaml.new https://github.com/WernerGrillmeier/infoblox-kentik-collector/releases/download/v0.1.8/compose.yaml && mv compose.yaml.new compose.yaml
sudo docker compose --profile tools pull
sudo docker compose up -d collector
sudo docker compose exec collector python -m collector native-preview
sudo docker compose logs --since 5m collector
```

The preview performs Infoblox reads but sends nothing and does not change the
DHCP rate baseline. Normal collection emits ACKs/second after two valid samples.
Source timestamps and OPHID/metric filters are preserved. No device creation,
dashboard edits or historical data rewriting occur.

Native aliases default to enabled. Set `"native_metrics": false` in config.json
and restart to disable them. Remove that option before rolling back to an older
image, since older versions reject unknown configuration keys.

Validation covers 106 unit tests and real Telegraf serialization/HTTP smoke checks
in the AMD64 and ARM64 release pipeline. The fixtures now include host_id and
pool_id on CPU, memory, DNS QPS and DHCP counter/rate sources. Native CPU has also been checked live;
the other aliases require tenant verification before using them for alerts.
See docs/NATIVE_METRICS.md for exact mappings, exclusions and diagnostics.

Credentials remain in local configuration; never upload config/.
