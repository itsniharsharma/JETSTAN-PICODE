# jetstan_ev_software — Release Notes

A plain-language history of each vehicle software release. For how a
release reaches a vehicle, see [README.md](README.md).

## 0.1.23

- Added this release-notes file so every version has a short, readable
  summary of what changed.
- No changes to vehicle behavior: motor control, telemetry, SOC/SOH
  prediction, and Arduino flashing all work exactly as in 0.1.22.

## 0.1.22

- Dashboard: live RPM gauge and motor control, plus SOC/SOH tiles.

## 0.1.21

- Self-healing startup: the vehicle comes up cleanly even when it is
  offline, and finishes setup in the background.

## 0.1.20

- The motor runs automatically at 70% after a deploy.
