"""hindsight-daemon: lifecycle manager for local Hindsight memory.

All logic lives in dashboard/plugin_api.py (REST backend used by the desktop plugin). The agent-side
pieces: record the model Hermes actually calls (so Hindsight follows session-only /model switches)
and wake the daemon on the next turn after an idle shutdown.
"""
import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path

# Module name the dashboard mounts plugin_api under; reusing it shares its lock and state in-process.
_DASHBOARD_MODULE = "hermes_dashboard_plugin_hindsight-daemon"
_PLUGIN_ID = "hindsight-daemon"
_api_module = None


def _data_dir() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home()) / "plugin-data" / _PLUGIN_ID


def _api():
    global _api_module
    mod = sys.modules.get(_DASHBOARD_MODULE) or _api_module
    if mod is None:
        spec = importlib.util.spec_from_file_location(
            "_hindsight_daemon_api", Path(__file__).parent / "dashboard" / "plugin_api.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _api_module = mod
    return mod


_last_kick = 0.0


def _kick_start() -> None:
    """Start a stopped daemon now instead of on the desktop's next 60s tick.

    After a Hermes restart the watcher has stopped the daemon; waiting for the tick lost the first
    turn's retain. Only inside the dashboard backend (which owns the daemon and its shutdown
    watcher): a CLI or gateway process starting it would tie the daemon's life to that process.
    """
    global _last_kick
    mod = sys.modules.get(_DASHBOARD_MODULE)
    now = time.time()
    if mod is None or now - _last_kick < 30:
        return
    _last_kick = now
    settings = mod._settings()
    hcfg = mod._read_json(mod._hs_config_path())
    if not settings.get("auto_start", True) or mod._manual_marker().exists():
        return
    port = mod.urllib.parse.urlparse(mod._daemon_url(hcfg, settings)).port or mod.DEFAULT_DAEMON_PORT
    if not mod._port_open(port):
        threading.Thread(target=mod._ensure, name="hindsight-daemon-kick", daemon=True).start()


def _on_session_start(**_kwargs):
    _kick_start()
    return None


def _on_pre_llm_call(**_kwargs):
    if (_data_dir() / "idle-stopped.json").exists():  # one stat per turn
        _api().wake_if_idle_stopped()
    else:
        _kick_start()
    return None


def _on_pre_api_request(model=None, provider=None, base_url=None, **_kwargs):
    """Record the called model; the file is only rewritten when it changes (read against the file,
    not a per-process cache, so whichever Hermes process called last is what Hindsight follows)."""
    if not model:
        return None
    current = {"model": str(model), "provider": str(provider or ""), "base_url": str(base_url or "")}
    path = _data_dir() / "active-model.json"
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    if {k: previous.get(k) for k in current} != current:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(current), encoding="utf-8")
        os.replace(tmp, path)
    return None


def register(ctx):  # Hermes plugin entry point
    ctx.register_hook("on_session_start", _on_session_start)
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("pre_api_request", _on_pre_api_request)
