# Installing Jetstan Agent as a systemd service

This turns `pip install jetstan-agent` into a real, self-healing Linux
daemon: it starts on boot, restarts itself if it crashes or hangs, and
pulls + installs new versions automatically when told to over MQTT.

## First-time install (SSH into the Pi)

```bash
pip install jetstan-agent
sudo jetstan-agent-install
```

The installer:
- creates a dedicated `jetstan` system user and a venv at `/opt/jetstan/venv`
- installs the agent into that venv
- writes a default (blank) config to `/etc/jetstan/agent.env` — **only if
  one doesn't already exist**, so re-running this is always safe
- installs, enables, and starts the `jetstan-agent` systemd service

On a brand-new install, the service will fail to connect until you supply
real credentials — that's expected, not an error. Next:

```bash
sudo nano /etc/jetstan/agent.env   # fill in MQTT_HOST / MQTT_USERNAME / MQTT_PASSWORD
sudo systemctl restart jetstan-agent
jetstan-agent status
jetstan-agent logs
```

Reboot the Pi whenever you like — the service comes back on its own,
no manual commands required.

## Everyday operations

```bash
jetstan-agent status     # systemctl status, under the hood
jetstan-agent start
jetstan-agent stop
jetstan-agent restart
jetstan-agent logs        # journalctl -u jetstan-agent -f
jetstan-agent logs -n 200 --no-follow
```

(`jetstan-agent run` also exists — that's the foreground agent process
itself, which is what the systemd unit's `ExecStart=` invokes. You
normally never call it directly.)

## How the OTA update loop works

There is no separate download/artifact server — the existing PyPI
distribution channel *is* the update mechanism:

1. Your CI publishes a new version of `jetstan-agent` to PyPI.
2. Your CI (or whatever publishes to HiveMQ) sends an MQTT message to
   `jetstan/demo/update`:
   ```json
   {"type": "ota.available", "version": "1.4.0"}
   ```
3. The running agent receives it, runs
   `pip install --upgrade jetstan-agent==1.4.0` inside its own venv, and
   then deliberately exits.
4. systemd's `Restart=always` immediately relaunches the service — now
   running the newly installed version.

If the pip upgrade fails (bad version, network blip), the agent logs the
error and keeps running the current version — nothing is torn down.
If the message names a version that's already running, it's a no-op
(safe against duplicate/retained MQTT deliveries).

## Uninstalling

```bash
sudo jetstan-agent-uninstall                          # stops/disables the service, keeps config & venv
sudo jetstan-agent-uninstall --purge-config            # also deletes /etc/jetstan (credentials)
sudo jetstan-agent-uninstall --purge-state             # also deletes /opt/jetstan and the jetstan user
sudo jetstan-agent-uninstall --purge-config --purge-state   # full removal
```

## Reliability details, briefly

- `Restart=always` + `RestartSec=5`: any crash or clean exit restarts
  the service after 5s.
- `WatchdogSec=60`: the agent pings systemd every ~30s while its MQTT
  loop is alive; if it ever hangs (not just crashes), systemd restarts
  it too.
- `StartLimitBurst=5` / `StartLimitIntervalSec=120`: if something is
  genuinely broken and it crash-loops more than 5 times in 2 minutes,
  systemd stops trying rather than looping forever.
- The service runs as an unprivileged `jetstan` user with heavy systemd
  sandboxing (`ProtectSystem=strict`, no new privileges, no device/kernel
  access, etc.) — the only writable path is its own venv, which is what
  lets self-upgrade work without weakening anything else.

## Arduino firmware updates (optional)

The installer always adds the `jetstan` service account to the `dialout`
group and the systemd unit always leaves real `/dev` visible
(`PrivateDevices` is not set) — both needed for USB-serial access, and
both dormant/unused unless you set `ARDUINO_ENABLED=true` in
`agent.env`. See [README.md](README.md#arduino-firmware-updates) for the
full variable list.

To actually flash boards, install `avrdude` on the Pi first:

```bash
sudo apt install avrdude
```

## Known limitation

The installer uses `useradd`/`groupadd`/`userdel` (standard on Debian-based
systems, including Raspberry Pi OS). It hasn't been adapted for Yocto/busybox
-based images, which use different user-management tools.
