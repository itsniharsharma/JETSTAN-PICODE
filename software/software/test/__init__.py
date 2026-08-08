"""A small local API exposing processed telemetry, meant to be tunneled
out via ngrok so the frontend can reach it from anywhere.

Run it standalone by hand for quick local testing, or install it as a
proper systemd service that restarts automatically on every OTA update -
see README.md in this directory for both.
"""
