# Changelog

All notable changes to this project are documented here. The format loosely follows [Keep a Changelog](https://keepachangelog.com/).

## [0.11.3] - 2026-12-29

- `install.py` reloads the running Hermes backend, or restarts its gateway when idle, instead of leaving the previous `plugin_api.py` in service; skip with `--no-reload`.
- Open the Control Plane in the Hermes Browser pane. The sandboxed frame blocked its storage and API requests.
- Warn when the running backend and the Desktop page are different versions.
- Open the Hindsight changelog through Hermes, which blocks `window.open`.

## [0.11.2] - 2026-12-29

- Match Hindsight profiles to the active Hermes profile, using an existing profile port or a profile-specific default.
- Add controls to start, stop, embed and open the Hindsight Control Plane UI.
- Support bank discovery and selection, and improve failed-job reporting with local dismiss and restore controls.
- Preserve the selected full or slim install profile during environment upgrades.
- Allow blank optional settings, including reranking, to reset to Hindsight defaults.
- Derive the backend and installed UI version from `plugin.yaml`.

## [0.11.1] - 2026-12-29

- Preserve the configured model API-key environment variable when Hermes records an active model for the same endpoint.
- Do not forward stale static API keys to subscription-authenticated providers.

## [0.11.0] - 2026-12-19

- Initial public repository snapshot of the `hindsight-daemon` Hermes plugin.
- Isolated Hindsight environment management (full and slim install profiles, snapshots, upgrade and rollback).
- Model synchronization with Hermes, provider presets, failover chains and per-task LLMs.
- Hermes Desktop UI: dashboard tabs, settings pages, command palette actions, composer memory bar and context-menu memory actions.
- Memory bank, Memory Defense, insights, usage, LLM traces and logs.
- Added portable `install.py` and made the default isolated environment path machine-independent.
