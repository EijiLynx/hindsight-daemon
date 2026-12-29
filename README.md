# hindsight-daemon

A Hermes plugin that runs the [Hindsight](https://github.com/vectorize-io/hindsight) memory daemon from an **isolated Python environment**, keeps the daemon's LLM in sync with the model Hermes is using, and adds a full management UI to Hermes Desktop.

The current version is defined in [plugin.yaml](plugin.yaml) and is used by the backend and installed desktop plugin.

---

## Why This Plugin Exists

This plugin started from a simple goal: run Hermes and its memory system entirely on local models, with no cloud LLM calls.

My machine has a 12 GB VRAM GPU, which is not a lot to begin with. Running Hermes and Hindsight as two separate LLM clients meant two models competing for the same VRAM — and in practice I could not keep two models loaded at once. Starting memory work caused one model to be offloaded while the other loaded; switching back caused another round of unload/reload. Even using the same model on both sides could trigger the same problem when the two clients used different context lengths, because the runtime kept them as separate loaded instances. Every switch added latency, thrashed GPU memory, and made the local setup unreliable for day-to-day use.

`hindsight-daemon` exists to fix that: Hermes and Hindsight share one uniform local model. The plugin keeps Hindsight's LLM in sync with whichever model Hermes is using, so memory extraction, recall and consolidation run against the model that is already loaded instead of demanding a second resident model. On a tight consumer GPU that is the difference between a local memory system that constantly stalls and one that stays practical.

Sharing one model across an agent and its memory service is useful on any memory-constrained machine, so I am sharing this in the hope it helps others working with similar hardware — and anyone else running Hermes and Hindsight locally.

---

## Features

- **Isolated Hindsight runtime** — the daemon and its packages (`hindsight-all` / `hindsight-embed` / `fastmcp`) live in a separate virtualenv, never in the Hermes venv. Hermes talks to the daemon over HTTP only, so Hermes updates and Hindsight installs cannot break each other.
- **Follows the Hermes model** — every Hermes API call records the active model/provider/base URL; by default Hindsight uses that same model, and a `/model` switch in chat reaches Hindsight within about a minute. You can also pin a specific provider/model instead of following Hermes.
- **Many LLM backends** — follow Hermes, Ollama, Unsloth Studio, LM Studio, llama.cpp, LiteLLM, custom OpenAI-compatible endpoints, OpenAI (Chat Completions and Responses), Anthropic Claude, Claude Code, OpenAI Codex, Antigravity, AWS Bedrock and Google Vertex AI.
- **Failover and per-task models** — an ordered multi-LLM failover chain with cooldowns, plus separate model pinning per memory operation.
- **Daemon lifecycle management** — auto-start, manual start/stop/restart, idle shutdown (default 60 minutes), a watcher process that stops the daemon when Hermes exits, log rotation, version snapshots, upgrades and rollback, and environment repair.
- **Memory and bank controls** — memory health/insights, retry failed background jobs, bank behavior, extraction rules, sensitive-data "Memory Defense" (`off` / `redact` / `block`), scoped reflect directives, dry-run extraction, re-embedding, and memory status/retain/recall tools.
- **Usage, traces and logs** — LLM usage panels, per-call LLM traces, daemon/UI logs with clear-log actions.
- **Embedded Hindsight Control Plane UI** — starts/stops the Hindsight web UI from the plugin when `hindsight-embed[server]` is available.
- **Hermes Desktop integration** — sidebar page and settings pages, command-palette actions, a composer context-menu item ("Remember this in Hindsight" / "Search Hindsight for this"), and a composer memory bar.
- **Local-first privacy** — local embeddings, local reranking and a local pg0 database by default. Cloud providers are optional. Subscription-auth files (Codex/ChatGPT/xAI) are kept in an isolated auth directory so interactive CLI logins cannot rotate the daemon's tokens.

---

## How it works

```
Hermes Desktop (desktop/plugin.js)
        │  REST calls via @hermes/plugin-sdk / ctx.rest
        ▼
Hermes dashboard API  ──  /api/plugins/hindsight-daemon/  ──►  dashboard/plugin_api.py
                                                                    │
                                                                    │ HTTP
                                                                    ▼
                                              hindsight-embed daemon (127.0.0.1:9177)
                                                                    │
                                                                    ▼
                                              pg0 database (~/.pg0/instances/hindsight-embed-<profile>)

Hermes agent hooks (__init__.py)
  on_session_start / pre_llm_call  ──► wake or kick the daemon
  pre_api_request                  ──► write plugin-data/hindsight-daemon/active-model.json

Hermes agent memory provider (hindsight)
  mode: local_external             ──► http://127.0.0.1:9177
```

### Repository layout

```
hindsight-daemon/
├── plugin.yaml              Hermes plugin manifest (hooks, version)
├── __init__.py              Hermes agent-side hooks (wake, model sync)
├── dashboard/
│   ├── manifest.json        Dashboard plugin manifest (mounts plugin_api.py)
│   ├── plugin_api.py        FastAPI backend mounted at /api/plugins/hindsight-daemon/
│   └── dist/index.js        Empty web-dashboard stub (UI lives in Desktop)
├── desktop/
│   └── plugin.js            Hermes Desktop UI (imports @hermes/plugin-sdk)
├── install.py               Install / status / uninstall helper for a Hermes home
├── README.md
├── CHANGELOG.md
├── LICENSE
└── .gitignore
```

This repository is the **development source of truth**. The copies under a Hermes home (`plugins/hindsight-daemon/` and `desktop-plugins/hindsight-daemon/`) are installed copies managed by `install.py` / Hermes.

---

## Requirements

- Hermes Agent / Hermes Desktop with plugin support (the desktop half imports `@hermes/plugin-sdk` provided by Hermes Desktop).
- Python 3.9+ to run `install.py` (standard library only).
- `uv` is optional but recommended — the plugin uses `uv` when available and falls back to `python -m venv`.
- The isolated Hindsight environment is managed by the plugin from the Desktop UI (**Environment & Upgrades** → create/update environment). No manual `pip install` is required for the plugin itself.
- Hermes memory provider should be set to `hindsight` for the agent to use the daemon (the plugin status panel warns when it is not).

---

## Installation

From this repository root:

```powershell
python install.py
```

This copies the runtime payload into the Hermes home:

| What | Where |
| --- | --- |
| Agent half (`plugin.yaml`, `__init__.py`, `dashboard/`, `desktop/`) | `<hermes-home>/plugins/hindsight-daemon/` |
| Desktop half (`plugin.js` + `.hermes-package.json`) | `<hermes-home>/desktop-plugins/hindsight-daemon/` |

The Hermes home is resolved in this order:

1. `--hermes-home PATH`
2. `HERMES_HOME` environment variable
3. Platform default: `%LOCALAPPDATA%\hermes` on Windows, `~/.hermes` elsewhere

**Runtime data is never overwritten by `install.py`:**

- `<hermes-home>/plugin-data/hindsight-daemon/settings.json` — plugin settings
- `<hermes-home>/hindsight/config.json` — Hindsight runtime config

After installing, enable the plugin (if not already enabled):

- Hermes Desktop → Settings → Plugins → enable **Hindsight Daemon**, or
- `hermes plugins enable hindsight-daemon`, or
- `python install.py --enable`

`install.py` also reloads the running Hermes backend, restarting the gateway when the gateway serves the plugin API. Hermes refuses that restart while chats or jobs are running. If the installer prints `Backend not reloaded`, run `hermes gateway restart` when they finish: the gateway keeps running after Hermes Desktop closes, so reopening the app alone leaves the old backend in place. Then restart Hermes Desktop to load the new page. Close Hermes Desktop before re-installing if Windows reports that a plugin file is in use.

### `install.py` options

| Command | Purpose |
| --- | --- |
| `python install.py` | Install / update both halves from this checkout |
| `python install.py --status` | Show installed versions and whether installed files match this checkout |
| `python install.py --uninstall` | Remove the installed agent and desktop halves |
| `python install.py --uninstall --purge-data` | Also delete `<hermes-home>/plugin-data/hindsight-daemon/` |
| `python install.py --enable` | After install, run `hermes plugins enable hindsight-daemon` |
| `python install.py --no-desktop` | Update only the agent half (skip the Desktop copy) |
| `python install.py --no-reload` | Do not reload the running Hermes backend or restart its gateway |
| `python install.py --dry-run` | Print target paths without changing files |
| `python install.py --hermes-home PATH` | Target a non-default Hermes home |

Uninstalling does **not** remove the isolated Hindsight virtualenv, the pg0 database (`~/.pg0/instances/hindsight-embed-<profile>`) or `hindsight/config.json` unless you remove them yourself.

---

## Development workflow

1. Edit the files in this repository.
2. Run `python install.py` to refresh the Hermes copies and reload the running backend.
3. Restart Hermes Desktop to load the new desktop plugin.
4. Check with `python install.py --status`.

Notes:

- Hermes Desktop publishes the `desktop/` half into `desktop-plugins/<name>/`. Editing the installed copy directly is wasted work; always edit `desktop/plugin.js` here and reinstall.
- The web dashboard only mounts `dashboard/plugin_api.py` through the stub `dashboard/dist/index.js`; the real UI is the Desktop plugin.
- Optional sanity check from Hermes' own tooling:

  ```powershell
  hermes plugins doctor .
  ```

---

## Configuration

### Plugin settings

Stored at:

```
<hermes-home>/plugin-data/hindsight-daemon/settings.json
```

Common keys (defaults are defined in `DEFAULT_SETTINGS` in `dashboard/plugin_api.py`):

| Key | Default | Meaning |
| --- | --- | --- |
| `auto_configure` | `true` | Manage `hindsight/config.json` (mode, API URL, LLM fields) automatically |
| `auto_start` | `true` | Start the daemon when Hermes starts |
| `follow_hermes_model` | `true` | Use the model Hermes last called |
| `override` | `null` | Pinned `{preset, model, base_url}` when not following Hermes |
| `daemon_port` | `9177` for the default profile; a stable separate port for a new named profile | Local daemon port |
| `profile` | Active Hermes profile name (`hermes` for the default profile) | Hindsight profile name (also names the pg0 instance) |
| `hindsight_env` | `null` | Isolated venv path; falls back to `HINDSIGHT_EMBED_VENV` then the platform default |
| `packages` | `["hindsight-all", "hindsight-embed", "fastmcp"]` | Packages installed into the isolated environment |
| `config_mode` | `managed_external` | Avoids Hermes launching Hindsight from its own venv |
| `allow_hermes_venv` | `false` | Guard against installing Hindsight into Hermes' venv |
| `stop_with_hermes` | `true` | Stop the daemon (and pg0 if the daemon is gone) when Hermes exits |
| `idle_shutdown_minutes` | `60` | Stop after this long without memory traffic (`0` disables) |
| `llm_max_concurrent` | `2` | Concurrency cap for local model servers |
| `llm_timeout_seconds` | `300` | Timeout for slow local extraction calls |
| `install_profile` | `full` | `full` (`hindsight-all`) or `slim` (`hindsight-api-slim`) |
| `auth_isolation` | `true` | Keep subscription auth homes under plugin data |

Additional advanced settings cover embeddings, reranking, decision models, per-task LLMs, failover chains, token budgets, recency decay, HTTP cache affinity and more. See `DEFAULT_SETTINGS` and the Desktop UI's settings pages.

`HINDSIGHT_EMBED_VENV` can override the default isolated environment location when `hindsight_env` is unset. Default location: `%LOCALAPPDATA%\hermes-hindsight\venv` on Windows, `~/.local/share/hermes-hindsight/venv` elsewhere.

### Hindsight runtime config

```
<hermes-home>/hindsight/config.json
```

The plugin keeps this in managed `local_external` mode, pointing Hermes at `http://127.0.0.1:<daemon_port>` and syncing `llm_provider`, `llm_model` and `llm_base_url` with the selected model. `hindsight/config.json` is backed up before changes.

### Control Plane UI

Use **Hindsight → Control Plane → Start & show in Hermes** to start the UI against the daemon for the active Hermes profile and open it in the Hermes Browser pane. **Open in browser** opens it in the system browser instead. The UI URL shown in the card is the address discovered from the running UI, not an assumed port.

The standalone npm Control Plane does not require a global install: `npx` downloads/runs the UI package. It does **not** install or start the Hindsight API. Start the plugin-managed daemon first, then point the standalone UI at the `api_url` in the active profile's `hindsight/config.json` (normally the daemon's `http://127.0.0.1:<daemon_port>` URL):

```powershell
npx @vectorize-io/hindsight-control-plane --api-url http://127.0.0.1:9177
```

Replace `9177` with the active profile's `daemon_port` if it differs from the default. The npm UI's own port (default `9999`) is only where the web page listens; do not use it as `--api-url`. Using the active Hermes profile's API URL is what makes that UI show the banks belonging to the daemon started by Hermes.

### Hermes profiles and existing memory

Each Hermes profile has its own Hermes home, plugin settings, and `hindsight/config.json`. Enable the plugin in every Hermes profile where you want to use it. On first start, a new Hermes profile gets a matching Hindsight profile and its own managed daemon port; an existing Hindsight profile environment and any explicit saved `profile` or `daemon_port` are preserved. **Full/Slim** in Environment & Upgrades is only the Python package bundle, not a Hermes or Hindsight data profile.

If memory appears missing after switching profiles, check the old Hermes profile's `hindsight/config.json` for its Hindsight `profile` and `bank_id`. Hindsight's embedded database is separate from the Hermes home, under `%USERPROFILE%\.pg0\instances\hindsight-embed-<profile>` on Windows (and `~/.pg0/instances/hindsight-embed-<profile>` elsewhere); profile environment files are under `%USERPROFILE%\.hindsight\profiles\<profile>.env`. Reinstalling or changing Full/Slim does not move or delete this data. The Memory Health and Bank Settings selectors list discovered banks and fall back to an existing bank if the configured bank ID is absent. If the new Hermes profile should use the old memory, copy the old plugin's `profile` and `daemon_port` values from its `plugin-data/hindsight-daemon/settings.json` into the new profile's settings; otherwise, leave the new profile isolated.

**Dismiss failed jobs** hides the currently failed operation entries from Memory Health in that Hermes profile and selected bank; it does not delete Hindsight operation records or any memories. New or retried failures remain visible. **Restore dismissed jobs** brings the hidden entries back. The Hindsight operations API cannot immediately delete terminal failed records; to prune old records automatically, set `HINDSIGHT_API_OPERATION_RETENTION_DAYS` to a positive number in the Hindsight profile/daemon environment and restart the daemon. This is age-based cleanup, not an immediate clear.

### Runtime files under `plugin-data/hindsight-daemon/`

- `settings.json` — plugin settings
- `active-model.json` — last model/provider/base URL Hermes called
- `watcher.py` — generated helper that stops the daemon when Hermes exits
- idle/manual stop markers
- `auth/` — isolated subscription-auth homes (Codex, ChatGPT, xAI)
- `env-snapshots/` — package snapshots used for rollback

LLM API keys are read from `<hermes-home>/.env`; they are not stored in this repository or in `settings.json`.
Subscription-authenticated providers such as OpenAI Codex and Claude Code use their isolated login instead of a static API key, so stale keys from a previously selected provider are not forwarded.

### REST API

Base path: `/api/plugins/hindsight-daemon/`

| Group | Routes |
| --- | --- |
| Lifecycle | `/status`, `/ensure`, `/daemon/{action}`, `/ui/start`, `/ui/stop` |
| Models | `/models`, `/model/smoke`, `/model/apply`, `/failover`, `/tasks` |
| Memory | `/bank`, `/bank/dry-run`, `/bank/directives/{action}`, `/memory/status`, `/memory/retain`, `/memory/recall` |
| Observability | `/insights`, `/insights/{kind}`, `/insights/failed/dismiss`, `/insights/failed/restore`, `/usage`, `/traces`, `/logs`, `/logs/clear` |
| Environment | `/env`, `/env/create`, `/deps/repair`, `/reembed`, `/versions`, `/versions/diff`, `/versions/{action}` |
| Settings | `/settings` |

---

## Security and privacy

- Local-first defaults: embeddings, reranker and the pg0 database run on the machine; cloud providers are opt-in.
- Do not commit `settings.json`, `hindsight/config.json`, `.env`, `plugin-data/`, the isolated virtualenv or the pg0 database. `.gitignore` covers common runtime/secret artifacts.
- `auth_isolation` separates subscription-auth homes from your interactive CLI logins.
- The daemon binds to localhost. Exposing its port or the Hindsight UI beyond the machine is not recommended.

---

## Limitations

- Developed and tested primarily on Windows; POSIX paths exist in the watcher and environment handling but are less exercised.
- The full UI requires Hermes Desktop; the Hermes web dashboard only hosts the backend API.
- Hindsight is a separate project with its own license; this plugin is not affiliated with Nous Research or Vectorize AI.
- Breaking changes in Hermes plugin APIs or Hindsight releases may require updates to `desktop/plugin.js` or the backend accordingly.

---

## License

MIT — see [LICENSE](LICENSE).
