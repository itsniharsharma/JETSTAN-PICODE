# software/test — the EV telemetry dashboard

`server.py` serves the dashboard page (`software/frontend/index.html`)
and its supporting API (`/telemetry`, `/motor/speed`, and — since
`software/soc/`'s router is mounted in — `/soc`). It's optional demo/
diagnostic tooling, unrelated to `jetstan_agent`'s own OTA/MQTT loop
(see `TECHNICAL.md` Sec 3.4) — nothing here is required for
`jetstan-agent.service` to work.

## Running it

### Quick, one-off (manual)

```bash
/opt/jetstan/venv/bin/python -m uvicorn software.test.server:app --host 0.0.0.0 --port 8000
```

Fine for a quick check, but has one real gotcha worth knowing: this
process caches its dashboard HTML and reads code into memory once, at
startup, same as everything else in this project. An OTA update
(`pip install --upgrade jetstan-agent`) updates the files on disk in the
venv, but does **not** restart this process — it'll keep serving
whatever it loaded when it started, silently stale, until you kill and
relaunch it by hand.

### Recommended: install as a systemd service

`jetstan-dashboard.service` (in this directory) installs the dashboard
as a proper systemd unit that starts on boot and — via `PartOf=jetstan-agent.service`
— **restarts automatically every time `jetstan-agent.service` does**,
which includes every OTA update. No more manual kill+relaunch after a
deploy.

One-time setup, over SSH:

```bash
sudo cp /opt/jetstan/venv/lib/python*/site-packages/software/test/jetstan-dashboard.service \
  /etc/systemd/system/jetstan-dashboard.service
sudo systemctl daemon-reload
sudo systemctl enable --now jetstan-dashboard.service
```

(If running from a git checkout rather than an installed package, copy
directly from `software/test/jetstan-dashboard.service` in the repo
instead of the venv's site-packages path.)

Check it's up:

```bash
sudo systemctl status jetstan-dashboard.service
curl -s http://localhost:8000/soc/status
```

It runs as the same `jetstan` user `jetstan-agent.service` already
runs as (not `pi`, not root) — sandboxed with the same systemd
hardening directives as the agent itself (see `TECHNICAL.md` Sec 6.1
for what each one does), since this is the one process on the device
actually reachable from the public internet via ngrok.

**To verify the auto-restart actually works**: trigger a normal OTA
update (`python -m jetstan_cli.jetstan_deploy`) and confirm the dashboard's
PID changed afterward (`systemctl status jetstan-dashboard.service`
shows a new `Main PID`, or `journalctl -u jetstan-dashboard -n 20`
shows a fresh startup line right after the agent's own restart).

## ngrok

Still entirely manual, by design — see the root `TECHNICAL.md` Sec 6.5
for why this project never auto-installs or auto-runs external tools
over the OTA channel. Once the dashboard is up (either way above):

```bash
ngrok http 8000
```
