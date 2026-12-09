Prebuilt Linux container for AMD64 and ARM64, including Python and Telegraf.

Version 0.1.7 adds reviewed Kentik native measurements for mapped Infoblox hosts:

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
curl -fL -o compose.yaml.new https://github.com/WernerGrillmeier/infoblox-kentik-collector/releases/download/v0.1.7/compose.yaml && mv compose.yaml.new compose.yaml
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

Validation covers 104 unit tests and real Telegraf serialization/HTTP smoke checks
in the AMD64 and ARM64 release pipeline. Native CPU has also been checked live;
the other aliases require tenant verification before using them for alerts.
See docs/NATIVE_METRICS.md for exact mappings, exclusions and diagnostics.

Credentials remain in local configuration; never upload config/.
