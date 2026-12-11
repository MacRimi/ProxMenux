# Silux

Hardware details in the Hardware page of ProxMenux Monitor, from [Silux](https://github.com/rcv11x/silux) by rcv11x: processor clocks and power limits, memory modules, firmware and platform, and sensors with their limits.

Installing downloads the latest Silux release, checks it against the `SHA256SUMS` of the release and extracts the AppImage in `/opt/silux`. Updating does the same with the newest release. Uninstalling removes `/opt/silux`.

Every two minutes the Monitor runs the collector (`collector/run.py`), which runs `silux --json` and keeps what the blocks show. It runs as root because the memory modules are read from the SMBIOS table, in a read-only system, without network and with limits of memory, CPU and time.
