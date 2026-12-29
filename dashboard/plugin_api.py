"""hindsight-daemon backend, mounted at /api/plugins/hindsight-daemon/.

The Hindsight daemon and UI run from an ISOLATED Python environment, never from the
Hermes venv. Hermes talks to the daemon over HTTP only (hindsight/config.json ->
mode local_external -> http://127.0.0.1:<port>), so Hermes updates cannot break
Hindsight and Hindsight installs cannot break Hermes.

Endpoints are plain `def` so FastAPI runs them in a threadpool (subprocess calls block).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from fastapi import APIRouter, Body, Query
except Exception:  # local import tests outside the dashboard
    class APIRouter:  # type: ignore
        def api_route(self, *_a, **_k):
            return lambda fn: fn

    def Query(default=None, **_k):  # type: ignore
        return default

    def Body(default=None, **_k):  # type: ignore
        return default

router = APIRouter()

_PLUGIN_MANIFEST = Path(__file__).resolve().parent.parent / "plugin.yaml"
_VERSION_MATCH = re.search(
    r"^version:\s*[\"']?([^\"'\s#]+)",
    _PLUGIN_MANIFEST.read_text(encoding="utf-8"),
    re.MULTILINE,
)
if not _VERSION_MATCH:
    raise RuntimeError(f"Plugin version is missing from {_PLUGIN_MANIFEST}")
VERSION = _VERSION_MATCH.group(1)
PLUGIN_ID = "hindsight-daemon"
DEFAULT_DAEMON_PORT = 9177
UI_PORT_OFFSET = 10000
IS_WINDOWS = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# DEFAULT_ENV_DIR = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")) / "hermes-hindsight" / "venv"
DEFAULT_ENV_DIR = (Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share"))
                   / "hermes-hindsight" / "venv")
DEFAULT_PACKAGES = ["hindsight-all", "hindsight-embed", "fastmcp"]
# Variables that would leak the Hermes interpreter/site-packages into child processes.
STRIP_ENV = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONEXECUTABLE", "VIRTUAL_ENV",
             "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "UV_PROJECT_ENVIRONMENT", "PIP_TARGET", "PIP_PREFIX")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "auto_configure": True,
    "auto_start": True,
    "follow_hermes_model": True,
    "override": None,
    "daemon_port": DEFAULT_DAEMON_PORT,
    "profile": "hermes",
    "hindsight_env": None,              # None -> HINDSIGHT_EMBED_VENV env var -> DEFAULT_ENV_DIR
    "python_version": "3.12",
    "packages": DEFAULT_PACKAGES,
    "config_mode": "managed_external",  # or "local_embedded" (lets Hermes spawn the daemon itself)
    "allow_hermes_venv": False,
    "stop_with_hermes": True,           # stop the daemon when the Hermes backend process exits
    "idle_shutdown_minutes": 60,        # stop after this long without memory traffic; 0 disables
    "llm_trace_retention_days": 7,      # Hindsight keeps per-call LLM history 1 day by default; the
                                        # memory-health panel reports a 7-day window
    "log_max_mb": 10,                   # daemon log rotation (checked by hindsight-embed at start)
    "log_backups": 3,
    # Concurrency caps for the model gateway. Hindsight defaults (32 parallel LLM calls) suit a
    # hosted provider; a local Studio/llama.cpp/Ollama server serving ONE model chokes on that —
    # requests time out and the server crashes (502 "Lost connection to the model server").
    "llm_max_concurrent": 2,
    "llm_timeout_seconds": 300,         # one extraction call against a slow local model can take minutes
    # Backend prompt-cache pinning: "auto" mirrors hindsight's resolution (x.ai -> xAI conv id,
    # openai.com/natives -> openai prompt cache key, anything else -> none).
    "llm_cache_affinity": "auto",
    # None = hindsight's own default; True/False force grammar-enforced structured output.
    "llm_strict_schema": None,
    # Cloud lanes (#4): AWS Bedrock (auth = boto3 credential chain, no static key) and
    # Google Vertex AI (auth = ADC or a service-account key). Read at daemon start.
    "bedrock_service_tier": None,          # None | flex | priority | reserved
    "vertexai_project_id": None,           # required for the Vertex AI lane
    "vertexai_region": None,               # hindsight default: us-central1
    "vertexai_service_account_key": None,  # path to a service-account JSON; empty = ADC
    # Memory engines (#12): None keeps hindsight defaults (local BAAI/bge-small-en-v1.5
    # embeddings, local hindsight-ai/hs-rerank-1 cross-encoder reranker, reranking enabled).
    "embedding_provider": None,         # local | onnx | openai | litellm | tei
    "embedding_model": None,
    "embedding_base_url": None,         # openai/litellm/tei lanes
    "embedding_key_env": None,          # name of a $HERMES_HOME/.env credential for openai/litellm
    "reranker_provider": None,          # local | onnx | litellm | tei | flashrank | cohere
    "reranker_model": None,             # local/onnx lane model id
    "enable_reranking": None,           # None = provider default (True); False = skip rerank
    "query_analyzer": None,             # None | text2date (hs-date-1, 1.3.1 default) | dateparser
    # Recall (#13): bias recall output toward extracted observations.
    "recall_prefer_observations": False,  # hindsight default: False
    # Decision model (#14): small model (hs-decide-1-flash / System One / Decisions API) for
    # consolidation, reflect & recall pruning/dedup decisions.
    "decision_provider": None,          # none | hindsight | typesafe | cloudflare | openai
    "decision_model": None,
    "decision_base_url": None,
    "decision_key_env": None,
    # Multi-LLM failover chain (#7): local-first fallback members tried in order when the
    # primary LLM is down or overloaded, cooling down failed members for `llm_failover_cooldown_seconds`.
    "llm_fallbacks": [],                # [{"preset": "ollama", "model": "...", "base_url": "..."}]
    "llm_strategy_mode": "failover",    # failover | round-robin
    "llm_failover_cooldown_seconds": 30,
    # Install profile (#16): "full" (hindsight-all: local embeddings/reranker/pg0) or "slim" (hindsight-api-slim).
    "install_profile": "full",
    # Per-operation token budgets (#10): None keeps Hindsight defaults (64000 for retain, 4096 for consolidation).
    "retain_max_completion_tokens": None,
    "consolidation_max_tokens": None,
    # Group C (1.3.0-1.3.2): per-operation concurrency caps, recall recency curve, chunk context & KB reranking.
    "retain_llm_max_concurrent": None,
    "reflect_llm_max_concurrent": None,
    "consolidation_llm_max_concurrent": None,
    "mental_model_refresh_llm_max_concurrent": None,
    "recency_alpha": None,                     # 0.0-1.0, Hindsight default: 0.2
    "recency_decay_function": None,            # linear | exponential, Hindsight default: linear
    "recency_decay_halflife_days": None,       # float > 0, Hindsight default: 90.0
    "recency_decay_linear_window_days": None,  # float > 0, Hindsight default: 365.0
    "retain_chunk_context_tokens": None,       # int >= 0, Hindsight default: 0
    "kb_enable_reranking": None,               # None/True = enabled (1.3.0 default), False = disabled
    # Per-task memory LLMs: {"mode": "follow"} uses the main (chat-following) model; {"mode": "pinned",
    # "preset", "model", "base_url"} fixes one. Missing tasks follow.
    "task_llms": {},
    # Isolate subscription-auth homes (Codex OAuth, ChatGPT sign-in, xAI device flow) under the
    # plugin data dir so a daemon's refresh token cannot be rotated out by an interactive CLI login.
    "auth_isolation": True,
}

_lock = threading.RLock()
_state: Dict[str, Any] = {"last_error": None, "ui_proc": None, "deps": None, "deps_at": 0.0}


# ───────────────────────── basic helpers ─────────────────────────

def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home()).expanduser()
    except Exception:
        return Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()


def _read_yaml(path: Path) -> Dict[str, Any]:
    # Hermes on Python 3.14 ships ruamel (via hermes_yaml), not PyYAML; a bare `import yaml` there
    # failed silently and made every config.yaml read look empty.
    try:
        from hermes_yaml import safe_load  # type: ignore
    except ImportError:
        try:
            from yaml import safe_load  # type: ignore
        except ImportError:
            _state["config_error"] = "No YAML parser available to read config.yaml."
            return {}
    try:
        data = safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        _state["config_error"] = f"Could not parse {path.name}: {exc}"[:300]
        return {}
    _state.pop("config_error", None)
    return data if isinstance(data, dict) else {}


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _env(key: str, default: str = "") -> str:
    value = os.environ.get(key)
    if value:
        return value
    try:
        for line in (_hermes_home() / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
    except Exception:
        pass
    return default


def _safe(text: Any) -> str:
    s = str(text or "")
    s = re.sub(r"(sk-[A-Za-z0-9_\-]{8})[A-Za-z0-9_\-]+", r"\1…", s)
    s = re.sub(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*\S+", r"\1=[REDACTED]", s)
    return s[-4000:]


def _norm(path: Any) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except Exception:
        return str(path)


def _data_dir() -> Path:
    path = _hermes_home() / "plugin-data" / PLUGIN_ID
    path.mkdir(parents=True, exist_ok=True)
    return path


def _hindsight_profile_env(profile: str) -> Path:
    root = Path(os.environ.get("HINDSIGHT_HOME") or (Path.home() / ".hindsight")).expanduser()
    return root / "profiles" / f"{profile}.env"


def _hindsight_profile_port(profile: str) -> Optional[int]:
    try:
        for line in _hindsight_profile_env(profile).read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if not sep or key.strip() != "HINDSIGHT_API_PORT":
                continue
            port = int(value.split("#", 1)[0].strip().strip('"').strip("'"))
            return port if 1 <= port <= 65535 else None
    except (OSError, UnicodeError, ValueError):
        pass
    return None


def _hermes_profile_name() -> str:
    home = _hermes_home()
    return home.name if home.parent.name.casefold() == "profiles" and home.name else "hermes"


def _default_daemon_port(profile: str) -> int:
    if profile == "hermes":
        return DEFAULT_DAEMON_PORT
    return 20000 + zlib.crc32(profile.casefold().encode("utf-8")) % 30000


def _settings() -> Dict[str, Any]:
    saved = _read_json(_data_dir() / "settings.json")
    settings = {**DEFAULT_SETTINGS, **saved}
    profile = str(saved.get("profile") or _hermes_profile_name())
    if not saved.get("profile"):
        settings["profile"] = profile
    if not saved.get("daemon_port"):
        settings["daemon_port"] = _hindsight_profile_port(profile) or _default_daemon_port(profile)
    return settings


def _save_settings(settings: Dict[str, Any]) -> None:
    _write_json(_data_dir() / "settings.json", settings)


def _hs_config_path() -> Path:
    return _hermes_home() / "hindsight" / "config.json"


def _hermes_config() -> Dict[str, Any]:
    return _read_yaml(_hermes_home() / "config.yaml")


# Provider names a preset may map to in Hermes' config.yaml providers map.
_KEY_PROVIDER_ALIASES = {
    "claude": ("claude", "anthropic"),
    "claude-code": ("claude", "anthropic"),
    "anthropic": ("claude", "anthropic"),
    "gemini": ("gemini", "google"),
    "google": ("gemini", "google"),
}


# ───────────────────────── isolated environment ─────────────────────────

def _scripts(venv: Path) -> Path:
    return venv / ("Scripts" if IS_WINDOWS else "bin")


def _hermes_venv() -> Path:
    return _hermes_home() / "hermes-agent" / "venv"


def _hermes_bin_dirs() -> List[str]:
    """Folders that belong to the Hermes interpreter; removed from child PATH."""
    dirs = {_norm(_scripts(_hermes_venv())), _norm(Path(sys.executable).parent), _norm(_scripts(Path(sys.prefix)))}
    return sorted(dirs)


def _python_in(venv: Path) -> Optional[Path]:
    names = ["python.exe"] if IS_WINDOWS else ["python3", "python"]
    for folder in (_scripts(venv), venv):  # venv layout, then conda layout on Windows
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return candidate
    return None


def _env_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    settings = settings or _settings()
    raw = settings.get("hindsight_env") or _env("HINDSIGHT_EMBED_VENV") or str(DEFAULT_ENV_DIR)
    path = Path(os.path.expandvars(str(raw).strip().strip('"'))).expanduser()
    if path.is_file():  # user pasted python.exe
        path = path.parent.parent if path.parent.name.lower() in {"scripts", "bin"} else path.parent
    return path


def _is_hermes_env(venv: Path) -> bool:
    return _norm(venv) in {_norm(_hermes_venv()), _norm(sys.prefix)}


def _env_info(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = settings or _settings()
    venv = _env_dir(settings)
    py = _python_in(venv)
    hermes = _is_hermes_env(venv)
    return {
        "path": str(venv),
        "python": str(py) if py else None,
        "exists": py is not None,
        "is_hermes_env": hermes,
        "usable": py is not None and (not hermes or bool(settings.get("allow_hermes_venv"))),
    }


def _find_exe(name: str) -> Optional[str]:
    """Look ONLY inside the isolated env. No PATH fallback: PATH may point at the Hermes venv."""
    venv = _env_dir()
    names = [f"{name}.exe", f"{name}.cmd", name] if IS_WINDOWS else [name]
    for folder in (_scripts(venv), venv):
        for n in names:
            candidate = folder / n
            if candidate.is_file():
                return str(candidate)
    return None


def _base_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = os.environ.copy()
    for key in STRIP_ENV:
        env.pop(key, None)
    venv = _env_dir()
    blocked = set(_hermes_bin_dirs())
    path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p and _norm(p) not in blocked]
    env["PATH"] = os.pathsep.join([str(_scripts(venv)), str(venv), *path_parts])
    env["VIRTUAL_ENV"] = str(venv)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HERMES_HOME"] = str(_hermes_home())
    if IS_WINDOWS:
        # hindsight-embed launches the daemon with uv's base pythonw + PYTHONPATH=<venv site-packages>,
        # which skips .pth files, so pywin32.pth never adds win32/win32\lib and `mcp` fails on
        # `import pywintypes` (surfacing as "FastMCP server support is not installed").
        site = venv / "Lib" / "site-packages"
        win32_dirs = [str(p) for p in (site / "win32", site / "win32" / "lib") if p.is_dir()]
        if win32_dirs:
            env["PYTHONPATH"] = os.pathsep.join(win32_dirs)
    for k, v in (extra or {}).items():
        # An explicit "" is kept: hindsight-embed forwards it to clear a value inherited from the
        # profile .env (how a following per-task LLM overrides a stale per-task setting there).
        if v is not None:
            env[k] = str(v)
    return env


def _run(cmd: List[str], timeout: int = 60, extra_env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    try:
        r = subprocess.run(
            cmd, env=_base_env(extra_env), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW,
        )
        return r.returncode, r.stdout or "", r.stderr or ""
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s: {' '.join(cmd)}"


def _base_python() -> str:
    """Interpreter used to bootstrap a venv when uv is unavailable (packages are not inherited)."""
    return getattr(sys, "_base_executable", None) or sys.executable


# ───────────────────────── network probes ─────────────────────────

def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http(url: str, timeout: float = 2.0, headers: Optional[Dict[str, str]] = None) -> Tuple[int, Any]:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(262144).decode("utf-8", "replace")
            try:
                return resp.status, json.loads(body)
            except Exception:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except Exception:
        return 0, None


def _probe_hindsight(base_url: str) -> Dict[str, Any]:
    base = base_url.rstrip("/")
    parsed = urllib.parse.urlparse(base)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not _port_open(port, parsed.hostname or "127.0.0.1"):
        return {"url": base, "listening": False, "healthy": False, "is_hindsight": False}
    health_code, _ = _http(f"{base}/health")
    banks_code, _ = _http(f"{base}/v1/default/banks")
    is_hindsight = 200 <= banks_code < 300
    if not is_hindsight:
        code, spec = _http(f"{base}/openapi.json")
        if code == 200 and isinstance(spec, dict):
            is_hindsight = "hindsight" in str(spec.get("info", {}).get("title", "")).lower()
    return {"url": base, "listening": True, "healthy": 200 <= health_code < 300 or is_hindsight,
            "is_hindsight": is_hindsight}


def _provider_ports() -> Dict[int, str]:
    cfg = _hermes_config()
    ports: Dict[int, str] = {}

    def add(url: Any, name: str) -> None:
        try:
            p = urllib.parse.urlparse(str(url or ""))
            if p.hostname in LOCAL_HOSTS and p.port:
                ports.setdefault(p.port, name)
        except Exception:
            pass

    model = cfg.get("model") if isinstance(cfg.get("model"), dict) else {}
    add(model.get("base_url"), f"model ({model.get('provider', 'default')})")
    for name, entry in (cfg.get("providers") or {}).items():
        if isinstance(entry, dict):
            add(entry.get("base_url"), f"provider '{name}'")
    for entry in cfg.get("custom_providers") or []:
        if isinstance(entry, dict):
            add(entry.get("base_url"), f"custom provider '{entry.get('name', '?')}'")
    return ports


# ───────────────────────── model resolution ─────────────────────────

def _v1(url: str) -> str:
    url = (url or "").rstrip("/")
    return url if not url or url.endswith("/v1") else f"{url}/v1"


def _active_model_path() -> Path:
    """Written by the agent-side pre_api_request hook: the model Hermes last actually called."""
    return _data_dir() / "active-model.json"


def _hermes_model() -> Dict[str, Any]:
    """The model Hermes is using: the last one it called (a /model or picker switch is session-only
    and never reaches config.yaml), falling back to the config.yaml default. Changing that default
    wins until Hermes next calls a model."""
    cfg = _hermes_config()
    model = cfg.get("model")
    if isinstance(model, str):
        model = {"default": model}
    model = model if isinstance(model, dict) else {}
    default = {"provider": str(model.get("provider") or ""),
               "model": str(model.get("default") or model.get("model") or ""),
               "base_url": str(model.get("base_url") or "")}
    seen_path = _data_dir() / "default-model.json"
    if _read_json(seen_path) != default:
        _write_json(seen_path, default)
        _active_model_path().unlink(missing_ok=True)
    active = _read_json(_active_model_path())
    current = ({k: str(active.get(k) or "") for k in default} if active.get("model") else dict(default))
    key_env = None
    entry = (cfg.get("providers") or {}).get(current["provider"])
    if isinstance(entry, dict):
        current["base_url"] = current["base_url"] or str(entry.get("base_url") or "")
        key_env = entry.get("key_env") or entry.get("api_key_env")
    if not key_env:
        key_env = _key_env_for(current["provider"], current["base_url"])
    if not key_env and model.get("key_env"):
        same_endpoint = (bool(default["base_url"]) and
                         _norm_endpoint(current["base_url"]) == _norm_endpoint(default["base_url"]))
        if current == default or same_endpoint:
            key_env = model["key_env"]
    return {**current, "key_env": key_env, "origin": "last_used" if active.get("model") else "default"}


def _norm_endpoint(base_url: str) -> Tuple[str, int]:
    """(host, port) with local names unified, for base_url matching against Hermes provider entries."""
    try:
        p = urllib.parse.urlparse((base_url or "").strip())
    except ValueError:
        return ("", 0)
    host = "127.0.0.1" if (p.hostname or "") in LOCAL_HOSTS else (p.hostname or "")
    return (host, p.port or (443 if p.scheme == "https" else 80))


def _entry_key_env(entry: Any) -> Optional[str]:
    if not isinstance(entry, dict):
        return None
    env = entry.get("key_env") or entry.get("api_key_env")
    return str(env) if env else None


def _key_env_for(provider: str, base_url: str = "") -> Optional[str]:
    """Hermes-side credential for a selection: the key_env of the matching config.yaml provider.

    Named first (with aliases), then custom providers, then any provider entry whose base_url
    matches this selection's endpoint — so a preset never points hindsight at a server that
    needs a key the plugin doesn't know how to find.
    """
    cfg = _hermes_config()
    providers = cfg.get("providers") or {}
    if not isinstance(providers, dict):
        providers = {}
    for name in (provider, *_KEY_PROVIDER_ALIASES.get(provider or "", ())):
        if name:
            found = _entry_key_env(providers.get(name))
            if found:
                return found
    want = _norm_endpoint(base_url)
    if want != ("", 0):
        for entry in cfg.get("custom_providers") or []:
            if _norm_endpoint(str(entry.get("base_url") or "")) == want:
                found = _entry_key_env(entry)
                if found:
                    return found
        for entry in providers.values():
            if _norm_endpoint(str(entry.get("base_url") or "")) == want:
                found = _entry_key_env(entry)
                if found:
                    return found
    return None


def _preset_to_selection(override: Dict[str, Any]) -> Dict[str, Any]:
    preset = str(override.get("preset") or "").lower()
    model = str(override.get("model") or "")
    base_url = str(override.get("base_url") or "")
    if preset == "ollama":
        sel = {"provider": "ollama", "model": model, "base_url": base_url or "http://localhost:11434"}
    elif preset == "unsloth":
        entry = (_hermes_config().get("providers") or {}).get("unsloth") or {}
        sel = {"provider": "unsloth", "model": model or entry.get("model", ""),
               "base_url": base_url or entry.get("base_url", "http://localhost:8888/v1")}
    elif preset == "claude":
        sel = {"provider": "claude", "model": model, "base_url": ""}
    elif preset == "claude-code":
        sel = {"provider": "claude-code", "model": model, "base_url": ""}
    elif preset == "openai-codex":
        sel = {"provider": "openai-codex", "model": model or "gpt-5.6-luna", "base_url": ""}
    elif preset in {"antigravity", "agy"}:
        sel = {"provider": "antigravity", "model": model or "gemini-3.8-flash-low", "base_url": ""}
    elif preset == "openai":
        sel = {"provider": "openai", "model": model or "gpt-6-luna", "base_url": base_url}
    elif preset == "openai-responses":
        sel = {"provider": "openai-responses", "model": model or "gpt-6-luna", "base_url": base_url}
    elif preset == "lmstudio":
        sel = {"provider": "lmstudio", "model": model or "local-model", "base_url": base_url or "http://localhost:1234/v1"}
    elif preset in {"llamacpp", "llama.cpp"}:
        sel = {"provider": "llamacpp", "model": model or "gemma-4-e2b-it", "base_url": ""}
    elif preset == "litellm":
        sel = {"provider": "litellm", "model": model or "gpt-6-luna", "base_url": base_url or "http://localhost:4000/v1"}
    elif preset == "bedrock":
        # AWS Bedrock via hindsight's LiteLLM-backed lane: auth is the boto3
        # credential chain, so no key_env is involved.
        sel = {"provider": "bedrock", "model": model, "base_url": ""}
    elif preset == "vertexai":
        # Google Vertex AI via hindsight's native Gemini lane: auth is ADC or the
        # service-account key configured in the daemon settings.
        sel = {"provider": "vertexai", "model": model, "base_url": ""}
    else:
        sel = {"provider": "custom", "model": model, "base_url": base_url}
    sel.setdefault("key_env", _key_env_for(sel["provider"], sel.get("base_url") or ""))
    return sel


def _selection(settings: Dict[str, Any]) -> Dict[str, Any]:
    override = settings.get("override")
    if settings.get("follow_hermes_model", True) or not isinstance(override, dict):
        return {"source": "hermes", **_hermes_model()}
    return {"source": "override", "key_env": None, **_preset_to_selection(override)}


def _map_to_hindsight(sel: Dict[str, Any]) -> Dict[str, Any]:
    provider = str(sel.get("provider") or "").lower()
    model = str(sel.get("model") or "")
    base_url = str(sel.get("base_url") or "")
    port = urllib.parse.urlparse(base_url).port if base_url else None
    out: Dict[str, Any] = {"llm_model": model, "supported": True, "reason": "", "key_env": sel.get("key_env")}
    if not model:
        return {**out, "supported": False, "reason": "No model selected."}
    if provider in {"anthropic", "claude"}:
        return {**out, "llm_provider": "anthropic", "llm_base_url": None, "key_env": out["key_env"] or "ANTHROPIC_API_KEY"}
    if provider == "claude-code":
        return {**out, "llm_provider": "claude-code", "llm_base_url": None}
    if provider == "openai-codex":
        return {**out, "llm_provider": "openai-codex", "llm_base_url": None}
    if provider == "openai-responses":
        return {**out, "llm_provider": "openai-responses", "llm_base_url": _v1(base_url) if base_url else None,
                "key_env": sel.get("key_env") or "OPENAI_API_KEY"}
    if provider in {"antigravity", "agy"}:
        return {**out, "llm_provider": "antigravity", "llm_base_url": None}
    if "ollama" in provider or port == 11434:
        return {**out, "llm_provider": "ollama", "llm_base_url": _v1(base_url or "http://localhost:11434")}
    if provider == "openrouter":
        return {**out, "llm_provider": "openai", "llm_base_url": "https://openrouter.ai/api/v1",
                "key_env": out["key_env"] or "OPENROUTER_API_KEY"}
    if provider == "openai":
        return {**out, "llm_provider": "openai", "llm_base_url": None, "key_env": out["key_env"] or "OPENAI_API_KEY"}
    if provider in {"gemini", "google"}:
        return {**out, "llm_provider": "gemini", "llm_base_url": None, "key_env": out["key_env"] or "GEMINI_API_KEY"}
    if provider == "groq":
        return {**out, "llm_provider": "groq", "llm_base_url": None, "key_env": out["key_env"] or "GROQ_API_KEY"}
    if provider == "lmstudio":
        # Native hindsight lane; its default base URL is http://localhost:1234/v1.
        return {**out, "llm_provider": "lmstudio", "llm_base_url": _v1(base_url or "http://localhost:1234/v1")}
    if provider in {"llamacpp", "llama.cpp"}:
        # Hindsight spawns and manages its own llama.cpp server; base_url does not apply.
        return {**out, "llm_provider": "llamacpp", "llm_base_url": None}
    if provider == "litellm":
        return {**out, "llm_provider": "litellm", "llm_base_url": _v1(base_url or "http://localhost:4000/v1")}
    if provider == "bedrock":
        # Hindsight's first-class bedrock lane (LiteLLM-backed): model ids get the
        # bedrock/ prefix automatically; auth rides the AWS credential chain.
        return {**out, "llm_provider": "bedrock", "llm_base_url": None, "key_env": None}
    if provider == "vertexai":
        # Hindsight's native Vertex AI lane: project/region/SA key come from the
        # plugin's daemon env (HINDSIGHT_API_LLM_VERTEXAI_*), auth is ADC or SA.
        return {**out, "llm_provider": "vertexai", "llm_base_url": None, "key_env": None}
    if base_url:
        return {**out, "llm_provider": "openai", "llm_base_url": _v1(base_url)}
    return {**out, "supported": False,
            "reason": f"Provider '{provider}' has no base_url and no known Hindsight mapping; pick a preset manually."}


# Lanes whose auth is ambient or subscription-based rather than a static API key.
# A stale key from another provider can override or invalidate their own credentials.
_NON_STATIC_AUTH_PROVIDERS = frozenset(
    {"bedrock", "vertexai", "antigravity", "claude-code", "openai-codex"}
)


def _env_key_declared(key: str) -> bool:
    """True when the key line exists in $HERMES_HOME/.env at all (even with an empty value)."""
    try:
        for line in (_hermes_home() / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _ = line.split("=", 1)
                if k.strip() == key:
                    return True
    except Exception:
        pass
    return False


def _llm_api_key(hcfg: Dict[str, Any], desired: Dict[str, Any]) -> str:
    if str(desired.get("llm_provider") or "").lower() in _NON_STATIC_AUTH_PROVIDERS:
        return ""
    # The provider's own key wins over the generic override and any stale
    # llm_api_key from the previously selected provider in the hindsight config.
    if desired.get("key_env"):
        key_env = str(desired["key_env"])
        if _env_key_declared(key_env):
            # A declared-but-empty key means "this provider takes no credentials":
            # send nothing rather than falling back to a stale key from another
            # provider (some local gateways reject a wrong Authorization outright).
            return _env(key_env)
        key = _env(key_env)
        if key:
            return key
    key = hcfg.get("llm_api_key") or hcfg.get("llmApiKey") or _env("HINDSIGHT_LLM_API_KEY")
    base = str(desired.get("llm_base_url") or "")
    if not key and base and urllib.parse.urlparse(base).hostname in LOCAL_HOSTS:
        key = "local"
    return key or ""


def _llm_env(hcfg: Dict[str, Any], desired: Dict[str, Any]) -> Dict[str, str]:
    values = {"PROVIDER": hcfg.get("llm_provider") or "", "MODEL": hcfg.get("llm_model") or "",
              "BASE_URL": hcfg.get("llm_base_url") or "", "API_KEY": _llm_api_key(hcfg, desired)}
    env: Dict[str, str] = {}
    for prefix in ("HINDSIGHT_API_LLM_", "HINDSIGHT_EMBED_LLM_"):
        for k, v in values.items():
            # API_KEY is written even when empty: the daemon falls back to the
            # profile env file whenever the var is absent, so a keyless provider
            # would inherit a stale key from a previously selected provider there.
            if v or k == "API_KEY":
                env[prefix + k] = str(v)
    return env


# ───────────────────────── provider smoke test ─────────────────────────
# A tiny live call before/after applying a model, so a wrong key/base_url/model id (401/403/404)
# is caught in the Model card instead of only appearing as failed retains in the daemon log.

_SMOKE_TIMEOUT = 20.0
_SMOKE_SENTINEL = "hs-smoke"
_SMOKE_HINTS: Dict[int, str] = {
    401: "Key missing or rejected — set/check the provider key ({key_env} in $HERMES_HOME/.env) and re-apply.",
    403: "Key accepted but not allowed for this model or over quota — check the provider account.",
    404: "Model id or endpoint not found — check the model name and base URL.",
    400: "Provider rejected the request — the model id is likely wrong or the endpoint is not OpenAI-compatible.",
    429: "Provider is rate limiting — reachable, but try again or use a smaller model.",
}


def _smoke_transport(url: str, headers: Dict[str, str], payload: Any) -> Tuple[int, Any]:
    req = urllib.request.Request(
        url, method="POST", headers={"Content-Type": "application/json", **headers},
        data=json.dumps(payload).encode("utf-8"))
    try:
        with urllib.request.urlopen(req, timeout=_SMOKE_TIMEOUT) as resp:
            return resp.status, resp.read(131072).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read(131072).decode("utf-8", "replace")
        except Exception:
            return exc.code, ""
    except Exception as exc:
        return 0, str(exc)


def _smoke_test_llm(hcfg: Dict[str, Any], desired: Dict[str, Any]) -> Dict[str, Any]:
    provider = str(desired.get("llm_provider") or "").lower()
    model = str(desired.get("llm_model") or "")
    out = {"provider": provider, "model": model, "status_code": None, "detail": "", "hint": ""}
    if not desired.get("supported") or not model:
        return {**out, "ok": False, "skipped": desired.get("reason") or "No model selected."}
    if provider in {"claude-code", "openai-codex", "github-copilot", "cursor", "chatgpt", "xai-oauth", "nous", "antigravity"}:
        return {**out, "ok": True, "skipped": f"'{provider}' is subscription-authenticated; no static endpoint to test here."}
    if provider == "bedrock":
        return {**out, "ok": True,
                "skipped": "AWS Bedrock authenticates via the boto3 credential chain (env vars, ~/.aws/credentials, or an "
                           "instance role); no static endpoint to test here — check the daemon's LLM health after Apply."}
    if provider == "vertexai":
        return {**out, "ok": True,
                "skipped": "Vertex AI authenticates with Google ADC or the daemon-side service-account key; no static "
                           "endpoint to test here — check the daemon's LLM health after Apply."}
    if provider == "llamacpp":
        return {**out, "ok": True, "skipped": "Hindsight spawns the llama.cpp server itself; verify after Apply."}
    key = _llm_api_key(hcfg, desired)
    detail, status = "", 0
    t0 = time.time()
    if provider == "anthropic":
        url = f"{_v1(desired.get('llm_base_url') or 'https://api.anthropic.com')}/messages"
        headers = {"x-api-key": key or "", "anthropic-version": "2023-06-01"}
        payload = {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": _SMOKE_SENTINEL}]}
        status, detail = _smoke_transport(url, headers, payload)
    elif provider == "gemini":
        base = str(desired.get("llm_base_url") or "https://generativelanguage.googleapis.com/v1beta")
        url = f"{base.rstrip('/')}/models/{urllib.parse.quote(model)}:generateContent"
        status, detail = _smoke_transport(
            url, {"x-goog-api-key": key or ""},
            {"contents": [{"role": "user", "parts": [{"text": _SMOKE_SENTINEL}]}],
             "generationConfig": {"maxOutputTokens": 1}})
    elif provider == "openai-responses":
        base = _v1(desired.get("llm_base_url") or "https://api.openai.com")
        url = f"{base}/responses"
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        status, detail = _smoke_transport(
            url, headers, {"model": model, "max_output_tokens": 16, "input": _SMOKE_SENTINEL})
    else:
        # openai-compatible (openai, ollama /v1, lmstudio, unsloth, custom, ...): knowledge and
        # gateways all serve /v1/chat/completions.
        base = _v1(desired.get("llm_base_url") or "https://api.openai.com")
        url = f"{base}/chat/completions"
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        status, detail = _smoke_transport(
            url, headers, {"model": model, "max_tokens": 1,
                           "messages": [{"role": "user", "content": _SMOKE_SENTINEL}]})
    detail = _safe(detail)[:400]
    latency_ms = int((time.time() - t0) * 1000)
    if status == 200:
        return {**out, "ok": True, "status_code": 200, "latency_ms": latency_ms}
    hint = _SMOKE_HINTS.get(status, "")
    if hint and desired.get("key_env"):
        hint = hint.format(key_env=str(desired["key_env"]))
    elif hint:
        hint = hint.format(key_env="the provider key")
    if "not loaded" in detail:
        hint = "That model is available but not currently loaded, and the gateway will not load it " \
               "on request without an API key. Load it in the provider UI or pick the loaded model."
    if not status:
        hint = "Could not reach the provider endpoint — check the base URL and that the server is running."
    return {**out, "ok": False, "status_code": status or None, "detail": detail, "hint": hint,
            "latency_ms": latency_ms}


# Hindsight per-operation LLMs; an unset one falls back to the main LLM (memory_engine).
TASK_LLMS = {
    "retain": ("HINDSIGHT_API_RETAIN_LLM_", "Fact extraction when a conversation is stored"),
    "consolidation": ("HINDSIGHT_API_CONSOLIDATION_LLM_", "Merging facts into observations in the background"),
    "reflect": ("HINDSIGHT_API_REFLECT_LLM_", "Answering hindsight_reflect questions"),
    "mental_model_refresh": ("HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_", "Refreshing mental models and summaries"),
}


def _task_llm(settings: Dict[str, Any], task: str) -> Dict[str, Any]:
    entry = (settings.get("task_llms") or {}).get(task)
    return entry if isinstance(entry, dict) and entry.get("mode") == "pinned" else {"mode": "follow"}


def _task_llm_env(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, str]:
    """Following tasks get "" (clears any per-task value in the profile .env, so they track the main
    LLM); pinned tasks get their own provider/model/base URL/key."""
    env: Dict[str, str] = {}
    for task, (prefix, _label) in TASK_LLMS.items():
        entry = _task_llm(settings, task)
        values = {"PROVIDER": "", "MODEL": "", "BASE_URL": "", "API_KEY": ""}
        if entry["mode"] == "pinned":
            desired = _map_to_hindsight(_preset_to_selection(entry))
            if desired.get("supported"):
                values = {"PROVIDER": desired.get("llm_provider") or "", "MODEL": desired.get("llm_model") or "",
                          "BASE_URL": desired.get("llm_base_url") or "",
                          "API_KEY": _llm_api_key({}, desired)}
        env.update({prefix + k: v for k, v in values.items()})
    return env


def _task_llm_summary(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Unpinned tasks fall back to Hindsight's main LLM, i.e. whatever the Memory LLM card selects.
    main = f"{hcfg.get('llm_provider') or '—'} · {hcfg.get('llm_model') or '—'}"
    origin = "Hermes model" if settings.get("follow_hermes_model", True) else "manual choice"
    rows = []
    for task, (_prefix, label) in TASK_LLMS.items():
        entry = _task_llm(settings, task)
        if entry["mode"] == "pinned":
            desired = _map_to_hindsight(_preset_to_selection(entry))
            uses = (f"{desired.get('llm_provider')} · {desired.get('llm_model')}" if desired.get("supported")
                    else f"unsupported: {desired.get('reason')}")
        else:
            uses = f"same as Memory LLM — {main} ({origin})"
        rows.append({"task": task, "label": label, **entry, "uses": uses})
    return rows


def _apply_llm(hcfg: Dict[str, Any], desired: Dict[str, Any]) -> bool:
    changed = False
    for key in ("llm_provider", "llm_model", "llm_base_url"):
        value = desired.get(key)
        if value in (None, ""):
            if key in hcfg:
                hcfg.pop(key)
                changed = True
        elif hcfg.get(key) != value:
            hcfg[key] = value
            changed = True
    return changed


# ───────────────────────── config lifecycle ─────────────────────────

def _backup(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    target = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, target)
    return str(target)


def _managed_url(settings: Dict[str, Any]) -> str:
    return f"http://127.0.0.1:{int(settings.get('daemon_port') or DEFAULT_DAEMON_PORT)}"


def _same_url(a: Any, b: Any) -> bool:
    pa, pb = urllib.parse.urlparse(str(a or "")), urllib.parse.urlparse(str(b or ""))
    ha = "127.0.0.1" if pa.hostname in LOCAL_HOSTS else pa.hostname
    hb = "127.0.0.1" if pb.hostname in LOCAL_HOSTS else pb.hostname
    return bool(ha) and (ha, pa.port) == (hb, pb.port)


def _is_managed(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> bool:
    mode = hcfg.get("mode")
    if mode == "local_embedded":
        return settings.get("config_mode") == "local_embedded"
    return mode == "local_external" and _same_url(hcfg.get("api_url"), _managed_url(settings))


def _auto_configure(settings: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], bool]:
    path = _hs_config_path()
    notes: List[str] = []
    managed = _managed_url(settings)
    target_mode = "local_embedded" if settings.get("config_mode") == "local_embedded" else "local_external"
    profile = settings.get("profile") or "hermes"

    if not path.exists():
        hcfg = {"mode": target_mode, "api_url": managed, "profile": profile, "bank_id": "hermes",
                "recall_budget": "mid", "timeout": 120, "idle_timeout": 300}
        notes.append(f"Created Hindsight config ({target_mode} → {managed}).")
        return hcfg, notes, True

    hcfg = _read_json(path)
    mode = "local_embedded" if hcfg.get("mode") == "local" else hcfg.get("mode")
    if mode not in {"local_embedded", "local_external"}:
        return hcfg, notes, False  # cloud or unknown: never touch

    if mode == "local_external" and not _same_url(hcfg.get("api_url"), managed):
        url = str(hcfg.get("api_url") or "http://localhost:8888")
        if _probe_hindsight(url)["is_hindsight"]:
            notes.append(f"Using your own Hindsight server at {url}; no daemon is managed.")
            return hcfg, notes, False
        clash = _provider_ports().get(urllib.parse.urlparse(url).port or 0)
        reason = f"{url} is used by {clash}" if clash else f"no Hindsight server answers at {url}"
        if not settings.get("auto_configure", True):
            notes.append(f"local_external looks broken: {reason}.")
            return hcfg, notes, False
        notes.append(f"Repointed Hindsight to the managed daemon because {reason}.")
    elif mode == "local_embedded" and target_mode == "local_external" and not settings.get("auto_configure", True):
        return hcfg, notes, False

    updates = {"mode": target_mode, "api_url": managed}
    if not hcfg.get("profile"):
        updates["profile"] = profile
    if any(hcfg.get(k) != v for k, v in updates.items()):
        backup = _backup(path)
        if hcfg.get("mode") != target_mode:
            notes.append(f"Mode {hcfg.get('mode')} → {target_mode} (Hermes connects over HTTP only).")
        hcfg.update(updates)
        notes.append(f"Backup: {backup}")
        return hcfg, notes, True
    return hcfg, notes, False


# ───────────────────────── daemon / UI ─────────────────────────

def _profile(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> str:
    return str(hcfg.get("profile") or settings.get("profile") or _hermes_profile_name())


def _daemon_url(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> str:
    if _is_managed(hcfg, settings):
        return _managed_url(settings)
    return str(hcfg.get("api_url") or _managed_url(settings))


def _urls_in(text: str) -> List[str]:
    return list(dict.fromkeys(m.group(0).rstrip("/.,") for m in
                              re.finditer(r"https?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0):\d+", text or "")))


# Subscription-auth isolation: Codex OAuth, ChatGPT sign-in and the xAI device flow all rotate
# their refresh token on every use, and the credentials live under ~/.codex / ~/.hindsight. Any
# other process that uses the same login leaves the daemon holding a stale refresh token and
# reflect starts failing. Giving the daemon its own auth home (the documented pattern for
# long-running services) prevents that; the first copy seeds the isolated home from the user's
# existing CLI login so enabling this later is transparent.

_AUTH_HOMES = (
    # (env var, var holds dir|file, source credentials, destination relative to the auth base)
    ("CODEX_HOME", "dir", ".codex/auth.json", "codex/auth.json"),
    ("HINDSIGHT_API_LLM_CHATGPT_HOME", "dir", ".hindsight/chatgpt/credentials.json",
     "chatgpt/credentials.json"),
    ("HINDSIGHT_API_XAI_OAUTH_TOKEN_PATH", "file", ".hindsight/xai_oauth.json", "xai/xai_oauth.json"),
)


def _auth_isolation_env(settings: Dict[str, Any]) -> Tuple[Dict[str, str], List[str]]:
    """Isolated auth homes for the daemon, seeded from the user's CLI login on first use.

    Returns (env_vars, notes); notes are non-empty only when something was just seeded.
    """
    if not settings.get("auth_isolation", True):
        return {}, []
    base = _data_dir() / "auth"
    env, notes = {}, []
    for var, kind, src_rel, dst_rel in _AUTH_HOMES:
        src = Path.home() / src_rel.replace("/", os.sep)
        dst = base / dst_rel.replace("/", os.sep)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_file() and not dst.exists():
            try:
                shutil.copy2(src, dst)
                notes.append(f"Seeded isolated credentials for {var} from {src}.")
            except OSError as exc:
                notes.append(f"Could not seed isolated credentials for {var}: {exc}.")
        env[var] = str(dst.parent if kind == "dir" else dst)
    return env, notes


def _llm_failover_env(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, str]:
    """Multi-LLM failover chain env vars (HINDSIGHT_API_LLM_1..N_* + HINDSIGHT_API_LLM_STRATEGY).

    Clears slots 1..5 first so removing a fallback never leaves a stale indexed member in the
    profile env file.
    """
    env: Dict[str, str] = {}
    for idx in range(1, 6):
        base = f"HINDSIGHT_API_LLM_{idx}_"
        for k in ("PROVIDER", "MODEL", "BASE_URL", "API_KEY"):
            env[base + k] = ""
    raw_list = settings.get("llm_fallbacks")
    if not isinstance(raw_list, list) or not raw_list:
        env["HINDSIGHT_API_LLM_STRATEGY"] = ""
        return env
    valid_members: List[Dict[str, str]] = []
    for entry in raw_list[:5]:
        if not isinstance(entry, dict):
            continue
        preset = str(entry.get("preset") or "").strip().lower()
        model = str(entry.get("model") or "").strip()
        if not preset or preset == "none" or not model:
            continue
        desired = _map_to_hindsight(_preset_to_selection(entry))
        if not desired.get("supported"):
            continue
        valid_members.append({
            "PROVIDER": str(desired.get("llm_provider") or ""),
            "MODEL": str(desired.get("llm_model") or ""),
            "BASE_URL": str(desired.get("llm_base_url") or ""),
            "API_KEY": _llm_api_key({}, desired),
        })
    if not valid_members:
        env["HINDSIGHT_API_LLM_STRATEGY"] = ""
        return env
    for idx, member in enumerate(valid_members, 1):
        base = f"HINDSIGHT_API_LLM_{idx}_"
        for k, v in member.items():
            env[base + k] = v
    mode = str(settings.get("llm_strategy_mode") or "failover").strip().lower()
    if mode not in {"failover", "round-robin"}:
        mode = "failover"
    try:
        cooldown = max(0, min(3600, int(settings.get("llm_failover_cooldown_seconds") if settings.get("llm_failover_cooldown_seconds") is not None else 30)))
    except (TypeError, ValueError):
        cooldown = 30
    env["HINDSIGHT_API_LLM_STRATEGY"] = json.dumps({"mode": mode, "cooldown_seconds": cooldown})
    return env


def _llm_failover_summary(settings: Dict[str, Any]) -> Dict[str, Any]:
    raw_list = settings.get("llm_fallbacks") if isinstance(settings.get("llm_fallbacks"), list) else []
    members = []
    for entry in raw_list[:5]:
        if not isinstance(entry, dict):
            continue
        preset = str(entry.get("preset") or "").strip().lower()
        model = str(entry.get("model") or "").strip()
        base_url = str(entry.get("base_url") or "").strip()
        if not preset or preset == "none" or not model:
            continue
        desired = _map_to_hindsight(_preset_to_selection(entry))
        members.append({
            "preset": preset,
            "model": model,
            "base_url": base_url,
            "provider": desired.get("llm_provider"),
            "resolved_base_url": desired.get("llm_base_url"),
            "supported": bool(desired.get("supported")),
            "reason": desired.get("reason") or "",
        })
    mode = str(settings.get("llm_strategy_mode") or "failover").strip().lower()
    if mode not in {"failover", "round-robin"}:
        mode = "failover"
    try:
        cooldown = max(0, min(3600, int(settings.get("llm_failover_cooldown_seconds") if settings.get("llm_failover_cooldown_seconds") is not None else 30)))
    except (TypeError, ValueError):
        cooldown = 30
    return {"enabled": bool(members), "mode": mode, "cooldown_seconds": cooldown, "members": members}


def _daemon_env_extra(settings: Dict[str, Any]) -> Dict[str, str]:
    """Concurrency/capability and memory-engine env overrides derived from settings."""
    env: Dict[str, str] = {}
    if settings.get("llm_trace_retention_days") is not None:
        env["HINDSIGHT_API_LLM_TRACE_RETENTION_DAYS"] = str(int(settings["llm_trace_retention_days"]))
    if settings.get("llm_max_concurrent") is not None:
        env["HINDSIGHT_API_LLM_MAX_CONCURRENT"] = str(int(settings["llm_max_concurrent"]))
    if settings.get("llm_timeout_seconds") is not None:
        env["HINDSIGHT_API_LLM_TIMEOUT"] = str(int(settings["llm_timeout_seconds"]))
    if settings.get("llm_cache_affinity"):
        env["HINDSIGHT_API_LLM_CACHE_AFFINITY"] = str(settings["llm_cache_affinity"])
    if settings.get("llm_strict_schema") is not None:
        env["HINDSIGHT_API_LLM_STRICT_SCHEMA"] = "true" if settings["llm_strict_schema"] else "false"
    # Cloud provider lanes; hindsight reads these when the lane is selected.
    if settings.get("bedrock_service_tier"):
        env["HINDSIGHT_API_LLM_BEDROCK_SERVICE_TIER"] = str(settings["bedrock_service_tier"])
    if settings.get("vertexai_project_id"):
        env["HINDSIGHT_API_LLM_VERTEXAI_PROJECT_ID"] = str(settings["vertexai_project_id"])
    if settings.get("vertexai_region"):
        env["HINDSIGHT_API_LLM_VERTEXAI_REGION"] = str(settings["vertexai_region"])
    if settings.get("vertexai_service_account_key"):
        env["HINDSIGHT_API_LLM_VERTEXAI_SERVICE_ACCOUNT_KEY"] = str(settings["vertexai_service_account_key"])
    # Memory-engine lanes.
    _EMB_BASE = {"openai": ("EMBEDDINGS_OPENAI_", "BASE_URL"), "litellm": ("EMBEDDINGS_LITELLM_", "API_BASE"),
                 "tei": ("EMBEDDINGS_TEI_", "URL")}
    emb_p = str(settings.get("embedding_provider") or "").lower()
    if emb_p:
        env["HINDSIGHT_API_EMBEDDINGS_PROVIDER"] = emb_p
        if emb_p in ("local", "onnx") and settings.get("embedding_model"):
            env["HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL"] = str(settings["embedding_model"])
        prefix, base_key = _EMB_BASE.get(emb_p, ("", ""))
        if prefix:
            if settings.get("embedding_model"):
                env[f"HINDSIGHT_API_{prefix}MODEL"] = str(settings["embedding_model"])
            if settings.get("embedding_base_url"):
                env[f"HINDSIGHT_API_{prefix}{base_key}"] = _v1(str(settings["embedding_base_url"])) \
                    if emb_p != "tei" else str(settings["embedding_base_url"])
            emb_key = _env(str(settings.get("embedding_key_env"))) if settings.get("embedding_key_env") else ""
            if emb_key:
                env[f"HINDSIGHT_API_{prefix}API_KEY"] = emb_key
    rr_p = str(settings.get("reranker_provider") or "").lower()
    if rr_p:
        env["HINDSIGHT_API_RERANKER_PROVIDER"] = rr_p
    if settings.get("reranker_model"):
        env["HINDSIGHT_API_RERANKER_LOCAL_MODEL"] = str(settings["reranker_model"])
    if settings.get("enable_reranking") is not None:
        env["HINDSIGHT_API_ENABLE_RERANKING"] = "true" if settings["enable_reranking"] else "false"
    if settings.get("query_analyzer") in {"text2date", "dateparser"}:
        env["HINDSIGHT_API_QUERY_ANALYZER"] = str(settings["query_analyzer"])
    else:
        env["HINDSIGHT_API_QUERY_ANALYZER"] = "text2date"
    # Always explicit so the env can't inherit a stale value from the profile env file.
    env["HINDSIGHT_API_RECALL_PREFER_OBSERVATIONS"] = \
        "true" if settings.get("recall_prefer_observations") else "false"
    dec_p = str(settings.get("decision_provider") or "").strip().lower()
    if dec_p and dec_p != "none":
        # Map legacy local choices cleanly to 'hindsight' (System One protocol for hs-decide-1-flash)
        if dec_p in {"ollama", "lmstudio", "llamacpp", "litellm", "local"}:
            dec_p = "hindsight"
        env["HINDSIGHT_API_DECISION_MODEL_PROVIDER"] = dec_p
        env["HINDSIGHT_API_DECISION_MODEL_MODEL"] = str(settings.get("decision_model") or (
            "hs-decide-1-flash" if dec_p == "hindsight" else "gpt-6-luna" if dec_p == "openai" else ""
        ))
        dec_base = str(settings.get("decision_base_url") or "").strip()
        if dec_base:
            # System One client appends /v1/systemone and OpenAI Decisions appends /v1/decisions,
            # so strip any trailing /v1 rather than adding one.
            clean_base = dec_base.rstrip("/")
            if clean_base.endswith("/v1") and dec_p in {"hindsight", "typesafe", "openai"}:
                clean_base = clean_base[:-3]
            env["HINDSIGHT_API_DECISION_MODEL_BASE_URL"] = clean_base
        else:
            env["HINDSIGHT_API_DECISION_MODEL_BASE_URL"] = ""
        dec_key = _env(str(settings.get("decision_key_env"))) if settings.get("decision_key_env") else ""
        if not dec_key and dec_base and urllib.parse.urlparse(dec_base).hostname in LOCAL_HOSTS:
            dec_key = "local"
        env["HINDSIGHT_API_DECISION_MODEL_API_KEY"] = dec_key
    else:
        env["HINDSIGHT_API_DECISION_MODEL_PROVIDER"] = "none"
        env["HINDSIGHT_API_DECISION_MODEL_MODEL"] = ""
        env["HINDSIGHT_API_DECISION_MODEL_BASE_URL"] = ""
        env["HINDSIGHT_API_DECISION_MODEL_API_KEY"] = ""
    if settings.get("log_max_mb") is not None:
        env["HINDSIGHT_EMBED_DAEMON_LOG_MAX_BYTES"] = str(int(float(settings["log_max_mb"]) * 1024 * 1024))
    if settings.get("log_backups") is not None:
        env["HINDSIGHT_EMBED_DAEMON_LOG_BACKUP_COUNT"] = str(int(settings["log_backups"]))
    if settings.get("retain_max_completion_tokens") is not None and str(settings.get("retain_max_completion_tokens")).strip() != "":
        env["HINDSIGHT_API_RETAIN_MAX_COMPLETION_TOKENS"] = str(int(settings["retain_max_completion_tokens"]))
    else:
        env["HINDSIGHT_API_RETAIN_MAX_COMPLETION_TOKENS"] = "64000"
    if settings.get("consolidation_max_tokens") is not None and str(settings.get("consolidation_max_tokens")).strip() != "":
        env["HINDSIGHT_API_CONSOLIDATION_MAX_TOKENS"] = str(int(settings["consolidation_max_tokens"]))
    else:
        env["HINDSIGHT_API_CONSOLIDATION_MAX_TOKENS"] = "4096"
    # Group C (1.3.0-1.3.2): per-operation concurrency caps (_env_int accepts "" -> None),
    # recall recency weight & decay curve, chunk context carry-over, and KB reranking.
    for op_key, env_key in (
        ("retain_llm_max_concurrent", "HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT"),
        ("reflect_llm_max_concurrent", "HINDSIGHT_API_REFLECT_LLM_MAX_CONCURRENT"),
        ("consolidation_llm_max_concurrent", "HINDSIGHT_API_CONSOLIDATION_LLM_MAX_CONCURRENT"),
        ("mental_model_refresh_llm_max_concurrent", "HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MAX_CONCURRENT"),
    ):
        val = settings.get(op_key)
        env[env_key] = str(int(val)) if val is not None and str(val).strip() != "" else ""
    if settings.get("recency_alpha") is not None and str(settings.get("recency_alpha")).strip() != "":
        env["HINDSIGHT_API_RECENCY_ALPHA"] = str(float(settings["recency_alpha"]))
    else:
        env["HINDSIGHT_API_RECENCY_ALPHA"] = "0.2"
    decay_fn = str(settings.get("recency_decay_function") or "").strip().lower()
    env["HINDSIGHT_API_RECENCY_DECAY_FUNCTION"] = decay_fn if decay_fn in {"linear", "exponential"} else "linear"
    if settings.get("recency_decay_halflife_days") is not None and str(settings.get("recency_decay_halflife_days")).strip() != "":
        env["HINDSIGHT_API_RECENCY_DECAY_HALFLIFE_DAYS"] = str(float(settings["recency_decay_halflife_days"]))
    else:
        env["HINDSIGHT_API_RECENCY_DECAY_HALFLIFE_DAYS"] = "90.0"
    if settings.get("recency_decay_linear_window_days") is not None and str(settings.get("recency_decay_linear_window_days")).strip() != "":
        env["HINDSIGHT_API_RECENCY_DECAY_LINEAR_WINDOW_DAYS"] = str(float(settings["recency_decay_linear_window_days"]))
    else:
        env["HINDSIGHT_API_RECENCY_DECAY_LINEAR_WINDOW_DAYS"] = "365.0"
    if settings.get("retain_chunk_context_tokens") is not None and str(settings.get("retain_chunk_context_tokens")).strip() != "":
        env["HINDSIGHT_API_RETAIN_CHUNK_CONTEXT_TOKENS"] = str(int(settings["retain_chunk_context_tokens"]))
    else:
        env["HINDSIGHT_API_RETAIN_CHUNK_CONTEXT_TOKENS"] = "0"
    env["HINDSIGHT_API_KB_ENABLE_RERANKING"] = \
        "false" if settings.get("kb_enable_reranking") is False else "true"
    return env


def _ensure_hindsight_profile(exe: str, profile: str, port: int,
                              env: Dict[str, str]) -> Dict[str, Any]:
    if not _ID_RE.match(profile):
        return {"ok": False, "error": f"Invalid Hindsight profile name: {profile!r}."}
    if _hindsight_profile_env(profile).is_file():
        return {"ok": True, "created": False}
    code, out, err = _run([exe, "profile", "create", profile, "--port", str(int(port))], 60, env)
    if code != 0:
        return {"ok": False, "error": f"Could not initialize Hindsight profile '{profile}': {_safe(err or out)}"}
    return {"ok": True, "created": True}


def _start_daemon(hcfg: Dict[str, Any], settings: Dict[str, Any], desired: Dict[str, Any],
                  restart: bool = False) -> Dict[str, Any]:
    exe = _find_exe("hindsight-embed")
    if not exe:
        return {"ok": False, "error": f"hindsight-embed not found in isolated env {_env_dir(settings)}."}
    profile = _profile(hcfg, settings)
    env = _llm_env(hcfg, desired)
    env.update(_llm_failover_env(hcfg, settings))
    env.update(_daemon_env_extra(settings))
    env.update(_task_llm_env(hcfg, settings))
    auth_env, auth_notes = _auth_isolation_env(settings)
    env.update(auth_env)
    initialized = _ensure_hindsight_profile(
        exe, profile, int(settings.get("daemon_port") or DEFAULT_DAEMON_PORT), env)
    if not initialized["ok"]:
        return initialized
    if initialized["created"]:
        auth_notes.append(f"Created Hindsight profile '{profile}' on port {settings.get('daemon_port') or DEFAULT_DAEMON_PORT}.")
    if restart:
        _run([exe, "-p", profile, "daemon", "stop"], 60, env)
        time.sleep(1.0)
    code, out, err = _run([exe, "-p", profile, "daemon", "start"], 180, env)
    candidates = _urls_in(out + "\n" + err) + [_daemon_url(hcfg, settings)]
    # 1.1 migrations (e.g. the high-volume memory_units one) run in-process at startup and can take
    # minutes; a hindsight API that is listening but not yet /health-healthy is usually still
    # migrating, so keep waiting (up to 3 min) instead of after 45s telling the user it failed.
    started = time.time()
    migrating = bool(re.search(r"(?i)\bmigrat|alembic|schema (upgrade|out of date)", out + "\n" + err))
    while time.time() - started < 200:
        ok_probe, listening = None, False
        for url in candidates:
            url = url.replace("0.0.0.0", "127.0.0.1")
            probe = _probe_hindsight(url)
            listening = listening or probe["listening"]
            ok_probe = ok_probe or probe["healthy"]
        if ok_probe:
            result = {"ok": True, "url": url.replace("0.0.0.0", "127.0.0.1"), "output": _safe(out),
                      "waited": int(time.time() - started), "auth_notes": auth_notes}
            if migrating or result["waited"] > 60:
                result["migrations"] = True
            return result
        if time.time() - started > 45 and not listening:
            break  # nothing is bound: the daemon died, waiting longer would not help
        time.sleep(1.5)
    _state["last_error"] = _safe(err or out) or f"daemon start exited with {code}"
    hint = "If the error mentions fastmcp, use 'Update environment'."
    if migrating or time.time() - started > 45:
        waited = int(time.time() - started)
        hint = (f"Waited {waited}s. Hindsight may still be running a schema migration at startup "
                "(the 1.1 release migrates high-volume tables); check the daemon log and try "
                "Start again in a minute. " + hint)
    return {"ok": False, "exit_code": code, "error": _state["last_error"], "hint": hint,
            "migrations": migrating, "waited": int(time.time() - started)}


def _pg0_stop_command(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> Optional[List[str]]:
    """Command that stops the daemon's embedded Postgres; None for an external database.

    hindsight-api stops pg0 only on a graceful exit of the process that started it. `daemon stop`
    on Windows is not graceful, and every later daemon adopts the still-running server without
    owning it, so without this the server outlives every stop.
    """
    venv = _env_dir(settings)
    binaries = [venv / "Lib" / "site-packages" / "pg0" / "bin" / "pg0.exe",
                *(venv / "lib").glob("python*/site-packages/pg0/bin/pg0")]
    binary = next((b for b in binaries if b.is_file()), None)
    if binary is None:
        return None
    profile = _profile(hcfg, settings)
    override = os.environ.get("HINDSIGHT_EMBED_API_DATABASE_URL") or ""
    profile_env = _hindsight_profile_env(profile)
    try:
        for line in profile_env.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key.strip() == "HINDSIGHT_EMBED_API_DATABASE_URL":
                override = value.split("#", 1)[0].strip().strip('"').strip("'")
    except OSError:
        pass
    if override in ("", "pg0") or override.startswith("pg0?"):
        name = "hindsight" if override else "hindsight-embed-" + re.sub(r"[^a-zA-Z0-9_-]", "-", profile)
    elif override.startswith("pg0://"):
        name = re.split(r"[:?]", override[6:].rsplit("@", 1)[-1], maxsplit=1)[0] or "hindsight"
    else:
        return None  # external Postgres: not ours to stop
    return [str(binary), "stop", "--name", name]


def _stop_daemon(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    exe = _find_exe("hindsight-embed")
    if not exe:
        return {"ok": False, "error": "hindsight-embed not found in isolated env."}
    code, out, err = _run([exe, "-p", _profile(hcfg, settings), "daemon", "stop"], 60)
    pg0 = _pg0_stop_command(hcfg, settings)
    # Only once the daemon is really gone; stopping its database under it would break it.
    if code == 0 and pg0 and not _probe_hindsight(_daemon_url(hcfg, settings))["listening"]:
        _run(pg0, 60)
    return {"ok": code == 0, "output": _safe(out or err)}


def _ui_port(daemon_url: str, settings: Dict[str, Any]) -> int:
    port = urllib.parse.urlparse(daemon_url).port or int(settings.get("daemon_port") or DEFAULT_DAEMON_PORT)
    return port + UI_PORT_OFFSET


def _local_ui_url(url: str) -> Optional[str]:
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "localhost", "127.0.0.1", "::1", "0.0.0.0", "::"
    } or not port:
        return None
    return f"{parsed.scheme}://127.0.0.1:{port}"


def _start_ui(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    exe = _find_exe("hindsight-embed")
    if not exe:
        return {"ok": False, "error": "hindsight-embed not found in isolated env."}
    profile = _profile(hcfg, settings)
    port = _ui_port(_daemon_url(hcfg, settings), settings)
    url = f"http://127.0.0.1:{port}"
    running_ui = _state.get("ui_url") or {}
    running_url = _local_ui_url(running_ui.get("url")) if running_ui.get("profile") == profile else None
    if running_url and _port_open(urllib.parse.urlparse(running_url).port):
        return {"ok": True, "url": running_url, "already_running": True}
    if _port_open(port):
        _state["ui_url"] = {"profile": profile, "url": url}
        return {"ok": True, "url": url, "already_running": True}
    log_path = _data_dir() / "ui.log"
    log = open(log_path, "ab")
    try:
        proc = subprocess.Popen(
            [exe, "-p", profile, "ui", "start"],
            env=_base_env(), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=(NO_WINDOW | NEW_GROUP) if IS_WINDOWS else 0,
            start_new_session=not IS_WINDOWS,
        )
    finally:
        log.close()
    _state["ui_proc"] = proc
    deadline = time.time() + 30
    while time.time() < deadline:
        if _port_open(port):
            _state["ui_url"] = {"profile": profile, "url": url}
            return {"ok": True, "url": url}
        try:
            for found in _urls_in(log_path.read_text(encoding="utf-8", errors="replace")[-4000:]):
                found_url = _local_ui_url(found)
                found_port = urllib.parse.urlparse(found_url).port if found_url else None
                if found_url and found_port and _port_open(found_port):
                    _state["ui_url"] = {"profile": profile, "url": found_url}
                    return {"ok": True, "url": found_url}
        except Exception:
            pass
        if proc.poll() is not None and proc.returncode not in (0, None):
            break
        time.sleep(1.0)
    tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:] if log_path.exists() else ""
    return {"ok": False, "error": _safe(tail) or "Hindsight UI did not come up.",
            "hint": "The UI needs hindsight-embed[server] in the isolated env."}


def _stop_ui(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    proc = _state.get("ui_proc")
    if proc is not None and proc.poll() is None:
        proc.terminate()
    exe = _find_exe("hindsight-embed")
    if exe:
        _run([exe, "-p", _profile(hcfg, settings), "ui", "stop"], 30)
    _state["ui_proc"] = None
    _state.pop("ui_url", None)
    return {"ok": True}


def _ui_status(hcfg: Dict[str, Any], settings: Dict[str, Any], daemon_url: str) -> Dict[str, Any]:
    default_port = _ui_port(daemon_url, settings)
    default_url = f"http://127.0.0.1:{default_port}"
    profile = _profile(hcfg, settings)
    candidates = []
    running_ui = _state.get("ui_url") or {}
    if running_ui.get("profile") == profile:
        candidates.append(running_ui.get("url"))
    candidates.append(default_url)
    try:
        log_path = _data_dir() / "ui.log"
        if log_path.is_file():
            candidates.extend(_urls_in(log_path.read_text(encoding="utf-8", errors="replace")[-4000:]))
    except OSError:
        pass

    seen = set()
    for candidate in candidates:
        url = _local_ui_url(candidate)
        port = urllib.parse.urlparse(url).port if url else None
        if url and port and port not in seen:
            seen.add(port)
            if _port_open(port):
                _state["ui_url"] = {"profile": profile, "url": url}
                return {"port": port, "url": url, "running": True}
    if (running_ui.get("profile") == profile):
        _state.pop("ui_url", None)
    return {"port": default_port, "url": default_url, "running": False}


# ───────────────────────── lifecycle: idle shutdown + stop with Hermes ─────────────────────────

# Probes from this plugin (incl. the memory-health panel), the desktop tick and client startup
# checks; they must not count as use.
IDLE_IGNORED_ENDPOINTS = {"/", "/health", "/metrics", "/version", "/favicon.ico", "/openapi.json",
                          "/v1/default/banks", "/v1/default/banks/{bank_id}/stats",
                          "/v1/default/banks/{bank_id}/llm-requests",
                          "/v1/default/banks/{bank_id}/llm-requests/stats",
                          "/v1/default/banks/{bank_id}/documents", "/v1/default/banks/{bank_id}/operations",
                          "/v1/default/banks/{bank_id}/config", "/v1/default/banks/{bank_id}/directives"}
_METRIC_RE = re.compile(r"^hindsight_http_requests_(total|in_progress_requests)\{(.*?)\}\s+(\S+)")
_ENDPOINT_RE = re.compile(r'endpoint="([^"]*)"')

# Runs in the isolated env. "spawn" re-launches itself and exits at once: the orphaned watcher is
# outside the Hermes process tree, so the desktop's `taskkill /T` of the backend cannot reap it.
_WATCHER_SCRIPT = r'''
import json, os, socket, subprocess, sys, time
mode, pid, settings_path, port, pg0_cmd, cmd = (sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4]),
                                                json.loads(sys.argv[5]), sys.argv[6:])
win = os.name == "nt"
flags = 0x08000000 | 0x00000200 if win else 0  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if mode == "spawn":
    subprocess.Popen([sys.executable, __file__, "watch", *sys.argv[2:]], creationflags=flags,
                     start_new_session=not win, **quiet)
    sys.exit(0)
if win:
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE; None when already gone
    if handle:
        k32.WaitForSingleObject(handle, 0xFFFFFFFF)
        k32.CloseHandle(handle)
else:
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        except PermissionError:
            pass
        time.sleep(2)
try:
    enabled = json.load(open(settings_path, encoding="utf-8")).get("stop_with_hermes", True)
except Exception:
    enabled = True
if enabled:
    subprocess.run(cmd, creationflags=0x08000000 if win else 0, timeout=120, **quiet)
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        daemon_gone = False
    except OSError:
        daemon_gone = True
    if pg0_cmd and daemon_gone:  # never stop the database under a daemon that is still up
        subprocess.run(pg0_cmd, creationflags=0x08000000 if win else 0, timeout=120, **quiet)
'''


def _idle_marker() -> Path:
    return _data_dir() / "idle-stopped.json"


def _manual_marker() -> Path:
    """Set by the Stop button; holds across Hermes restarts until Start, Restart or opening the UI."""
    return _data_dir() / "manually-stopped.json"


def _idle_stopped() -> bool:
    """True when THIS Hermes process stopped the daemon for idleness; an older run's marker is stale."""
    marker = _read_json(_idle_marker())
    if not marker:
        return False
    if marker.get("backend_pid") == os.getpid():
        return True
    _idle_marker().unlink(missing_ok=True)
    return False


def _daemon_activity(base_url: str) -> Optional[Tuple[float, bool]]:
    """(real requests served so far, any real request in flight) from /metrics; None if unreadable."""
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/metrics", timeout=5.0) as resp:
            lines = resp.read(16 * 1024 * 1024).decode("utf-8", "replace").splitlines()
    except Exception:
        return None
    total, busy, seen = 0.0, False, False
    for line in lines:
        m = _METRIC_RE.match(line)
        if not m:
            continue
        seen = True
        endpoint = _ENDPOINT_RE.search(m.group(2))
        if endpoint is None or endpoint.group(1) in IDLE_IGNORED_ENDPOINTS:
            continue
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        if m.group(1) == "total":
            total += value
        elif value > 0:
            busy = True
    return (total, busy) if seen else None


def _idle_expired(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> bool:
    """Called on every desktop tick (~60s); the idle clock restarts whenever the request count moves."""
    minutes = float(settings.get("idle_shutdown_minutes") or 0)
    if minutes <= 0:
        return False
    activity = _daemon_activity(_daemon_url(hcfg, settings))
    if activity is None:  # can't measure use -> never stop
        return False
    total, busy = activity
    now = time.time()
    seen = _state.get("idle")
    if busy or seen is None or total != seen["total"]:
        _state["idle"] = {"total": total, "since": now}
        return False
    return now - seen["since"] >= minutes * 60


def _ensure_watcher(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> None:
    """Once per Hermes process: a detached watcher that stops the daemon when this process exits."""
    if not settings.get("stop_with_hermes", True) or _state.get("watcher_for") == os.getpid():
        return
    exe = _find_exe("hindsight-embed")
    py = _env_info(settings)["python"]
    if not exe or not py:
        return
    script = _data_dir() / "watcher.py"
    script.write_text(_WATCHER_SCRIPT, encoding="utf-8")
    port = urllib.parse.urlparse(_daemon_url(hcfg, settings)).port or DEFAULT_DAEMON_PORT
    subprocess.Popen(
        [py, str(script), "spawn", str(os.getpid()), str(_data_dir() / "settings.json"), str(port),
         json.dumps(_pg0_stop_command(hcfg, settings) or []),
         exe, "-p", _profile(hcfg, settings), "daemon", "stop"],
        env=_base_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=(NO_WINDOW | NEW_GROUP) if IS_WINDOWS else 0, start_new_session=not IS_WINDOWS,
    ).wait(30)
    _state["watcher_for"] = os.getpid()


def wake_if_idle_stopped() -> None:
    """Agent-side (pre_llm_call): a new turn after an idle shutdown brings the daemon back.

    Only the Hermes process that stopped it restarts it here; any other process just clears the
    marker and leaves the restart to that backend's next ensure tick.
    """
    marker = _read_json(_idle_marker())
    if not marker:
        return
    _idle_marker().unlink(missing_ok=True)
    if marker.get("backend_pid") == os.getpid():
        threading.Thread(target=_ensure, name="hindsight-daemon-wake", daemon=True).start()


# ───────────────────────── memory health ─────────────────────────

INSIGHTS_TTL = 60.0
LLM_TRACE_SAMPLE = 200       # per-model breakdown; traces carry full prompts, so keep the page small
DOCUMENT_SAMPLE = 200
_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,200}$")


def _hs_json(url: str, method: str = "GET", timeout: float = 20.0) -> Tuple[int, Any]:
    """Like _http, but for API reads: no body cap (LLM traces exceed it) and POST support."""
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace") or "null")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return exc.code, None
    except Exception:
        return 0, None


def _dir_size(path: Path) -> Optional[int]:
    if not path.is_dir():
        return None
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _llm_usage(api: str, since_iso: str, window_days: int) -> Dict[str, Any]:
    """Window totals from the stats endpoint (exact); per-model split from the latest traces (sampled)."""
    period = "1d" if window_days <= 1 else "7d"
    _, stats = _hs_json(f"{api}/llm-requests/stats?period={period}")
    totals = {"calls": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0}
    for bucket in (stats or {}).get("buckets") or []:
        totals["calls"] += int(bucket.get("total") or 0)
        totals["errors"] += int((bucket.get("statuses") or {}).get("error") or 0)
        totals["input_tokens"] += int((bucket.get("tokens") or {}).get("input") or 0)
        totals["output_tokens"] += int((bucket.get("tokens") or {}).get("output") or 0)
    query = urllib.parse.urlencode({"start_date": since_iso, "limit": LLM_TRACE_SAMPLE})
    _, traces = _hs_json(f"{api}/llm-requests?{query}", timeout=30.0)
    models: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item in (traces or {}).get("items") or []:
        key = (str(item.get("provider") or "?"), str(item.get("model") or "?"))
        row = models.setdefault(key, {"provider": key[0], "model": key[1], "calls": 0, "errors": 0,
                                      "input_tokens": 0, "output_tokens": 0, "duration_ms": 0,
                                      "operations": {}, "last_used": None})
        row["calls"] += 1
        row["errors"] += item.get("status") != "success"
        row["input_tokens"] += int(item.get("input_tokens") or 0)
        row["output_tokens"] += int(item.get("output_tokens") or 0)
        row["duration_ms"] += int(item.get("duration_ms") or 0)
        op = str(item.get("operation") or "other")
        row["operations"][op] = row["operations"].get(op, 0) + 1
        row["last_used"] = max(filter(None, [row["last_used"], item.get("started_at")]), default=None)
    by_model = sorted(models.values(), key=lambda r: r["calls"], reverse=True)
    for row in by_model:
        row["avg_seconds"] = round(row.pop("duration_ms") / row["calls"] / 1000, 1)
    sampled = int((traces or {}).get("total") or 0)
    return {**totals, "by_model": by_model, "window_days": window_days,
            "sample": {"used": sum(r["calls"] for r in by_model), "total": sampled}}


def _failed_dismissal_store() -> Dict[str, Any]:
    stored = _read_json(_data_dir() / "failed-operation-dismissals.json")
    return stored if isinstance(stored, dict) else {}


def _failed_dismissal_entries(profile: str, bank_id: str) -> Dict[str, str]:
    stored = _failed_dismissal_store()
    profile_entries = stored.get(profile)
    bank_entries = profile_entries.get(bank_id) if isinstance(profile_entries, dict) else None
    return bank_entries if isinstance(bank_entries, dict) else {}


def _visible_failed_operations(profile: str, bank_id: str,
                               operations: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    dismissed = _failed_dismissal_entries(profile, bank_id)
    visible = []
    hidden = 0
    for operation in operations:
        operation_id = str(operation.get("id") or "")
        updated_at = str(operation.get("updated_at") or "")
        if operation_id and operation_id in dismissed and str(dismissed[operation_id] or "") == updated_at:
            hidden += 1
        else:
            visible.append(operation)
    return visible, hidden


def _fetch_failed_operations(api: str) -> Tuple[int, List[Dict[str, Any]], Optional[int], Any]:
    operations: List[Dict[str, Any]] = []
    offset = 0
    total: Optional[int] = None
    limit = 100
    while True:
        query = urllib.parse.urlencode({
            "status": "failed", "limit": limit, "offset": offset, "exclude_parents": "true"
        })
        code, body = _hs_json(f"{api}/operations?{query}", timeout=30.0)
        if code != 200 or not isinstance(body, dict):
            return code or 502, [], total, body
        page = [operation for operation in body.get("operations") or [] if isinstance(operation, dict)]
        page_total = body.get("total")
        if isinstance(page_total, int) and not isinstance(page_total, bool) and page_total >= 0:
            total = page_total
        operations.extend(page)
        offset += len(page)
        if not page or (total is not None and offset >= total) or (total is None and len(page) < limit):
            break
    return 200, operations, total, body


def _insights(bank: Optional[str] = None, refresh: bool = False) -> Dict[str, Any]:
    settings = _settings()
    hcfg = _read_json(_hs_config_path())
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    if not _ID_RE.match(bank_id):
        return {"ok": False, "error": f"Invalid bank id: {bank_id!r}"}
    profile = _profile(hcfg, settings)
    cached = _state.get("insights") or {}
    if (not refresh and cached.get("profile") == profile and cached.get("bank_id") == bank_id
            and time.time() - cached.get("at", 0) < INSIGHTS_TTL):
        return cached["data"]

    base = _daemon_url(hcfg, settings).rstrip("/")
    health_code, health = _hs_json(f"{base}/health", timeout=5.0)
    pg0 = Path.home() / ".pg0" / "instances" / f"hindsight-embed-{profile}"
    database = {"status": (health or {}).get("database") if health_code == 200 else None,
                "embedded_path": str(pg0) if pg0.is_dir() else None, "size_bytes": _dir_size(pg0)}
    data: Dict[str, Any] = {"ok": True, "running": health_code == 200, "bank_id": bank_id,
                            "database": database, "generated_at": time.time(), "warnings": []}
    if health_code != 200:
        data["warnings"].append("The daemon is not running; start it to see memory health.")
        return data

    banks = _bank_ids(base)
    data["banks"] = banks
    if bank is None and bank_id not in banks and banks:
        bank_id = banks[0]
        data["bank_id"] = bank_id
    api = f"{base}/v1/default/banks/{urllib.parse.quote(bank_id, safe='')}"
    code, stats = _hs_json(f"{api}/stats")
    if code == 404:
        data["warnings"].append(f"Bank '{bank_id}' has no memories yet.")
        return data
    stats = stats or {}
    by_type = stats.get("nodes_by_fact_type") or {}
    data["bank"] = {
        "world_facts": by_type.get("world", 0), "experience_facts": by_type.get("experience", 0),
        "observations": stats.get("total_observations", by_type.get("observation", 0)),
        "documents": stats.get("total_documents", 0), "links": stats.get("total_links", 0),
        "pending_operations": stats.get("pending_operations", 0),
        "failed_operations": stats.get("failed_operations", 0),
        "pending_consolidation": stats.get("pending_consolidation", 0),
        "failed_consolidation": stats.get("failed_consolidation", 0),
        "last_memory_write_at": stats.get("last_memory_write_at"),
        "last_consolidated_at": stats.get("last_consolidated_at"),
    }

    # The window can't exceed what the daemon keeps (retention takes effect from its next start).
    retention = int(settings.get("llm_trace_retention_days") or 1)
    window = 7 if retention < 0 else max(1, min(7, retention))
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - window * 86400))
    data["llm"] = _llm_usage(api, since, window)

    _, failed = _hs_json(f"{api}/operations?status=failed&limit=20&exclude_parents=true")
    failed_total = failed.get("total") if isinstance(failed, dict) else None
    if isinstance(failed_total, int) and not isinstance(failed_total, bool) and failed_total >= 0:
        data["bank"]["failed_operations"] = failed_total
    failed_operations = [
        {k: op.get(k) for k in ("id", "operation_type", "document_id", "error_message", "retry_count", "updated_at")}
        for op in (failed or {}).get("operations") or []]
    data["failed_operations"], _ = _visible_failed_operations(profile, bank_id, failed_operations)
    data["dismissed_failed_count"] = len(_failed_dismissal_entries(profile, bank_id))

    # A retain still in flight also shows 0 units; skip fresh documents while work is pending.
    busy = bool(stats.get("pending_operations"))
    fresh_cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 600))
    _, docs = _hs_json(f"{api}/documents?limit={DOCUMENT_SAMPLE}")
    empty = [{"id": d.get("id"), "created_at": d.get("created_at"), "updated_at": d.get("updated_at"),
              "text_length": d.get("text_length")}
             for d in (docs or {}).get("items") or []
             if d.get("memory_unit_count") == 0 and not (busy and str(d.get("updated_at") or "") >= fresh_cutoff)]
    data["empty_documents"] = {"items": empty, "scanned": len((docs or {}).get("items") or []),
                               "total": (docs or {}).get("total")}

    if empty:
        data["warnings"].append(
            f"{len(empty)} stored conversation(s) produced no memories — usually a memory model too small "
            "or too slow for extraction. Reprocess them after switching to a stronger model.")
    if data["failed_operations"] or stats.get("failed_consolidation"):
        data["warnings"].append("Some background memory jobs failed; see the list below to retry them.")
    if data["llm"]["errors"]:
        days = data["llm"]["window_days"]
        data["warnings"].append(f"{data['llm']['errors']} memory-LLM call(s) failed in the last "
                                f"{'day' if days == 1 else f'{days} days'}.")
    _state["insights"] = {"profile": profile, "bank_id": bank_id, "at": time.time(), "data": data}
    return data


def _insights_action(kind: str, bank: Optional[str], item_id: str) -> Dict[str, Any]:
    hcfg = _read_json(_hs_config_path())
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    if not (_ID_RE.match(bank_id) and _ID_RE.match(item_id or "")):
        return {"ok": False, "error": "Invalid bank or item id."}
    api = (f"{_daemon_url(hcfg, _settings()).rstrip('/')}/v1/default/banks/"
           f"{urllib.parse.quote(bank_id, safe='')}")
    path = {"retry": f"/operations/{urllib.parse.quote(item_id, safe='')}/retry",
            "reprocess": f"/documents/{urllib.parse.quote(item_id, safe='')}/reprocess"}[kind]
    code, body = _hs_json(api + path, method="POST", timeout=60.0)
    _state.pop("insights", None)
    if 200 <= code < 300:
        return {"ok": True, "result": body}
    detail = body.get("detail") if isinstance(body, dict) else None
    return {"ok": False, "error": f"Hindsight returned {code or 'no response'}: {detail or body or ''}".strip()}


def _insights_clear_failed(bank: Optional[str]) -> Dict[str, Any]:
    hcfg = _read_json(_hs_config_path())
    settings = _settings()
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    if not _ID_RE.match(bank_id):
        return {"ok": False, "dismissed": 0, "error": "Invalid bank id."}
    profile = _profile(hcfg, settings)
    api = (f"{_daemon_url(hcfg, settings).rstrip('/')}/v1/default/banks/"
           f"{urllib.parse.quote(bank_id, safe='')}")
    code, operations, _, body = _fetch_failed_operations(api)
    if code != 200:
        return {"ok": False, "dismissed": 0, "error": _hs_error(code, body)}

    store = _failed_dismissal_store()
    profile_entries = store.setdefault(profile, {})
    if not isinstance(profile_entries, dict):
        profile_entries = store[profile] = {}
    entries = profile_entries.setdefault(bank_id, {})
    if not isinstance(entries, dict):
        entries = profile_entries[bank_id] = {}
    dismissed = 0
    for operation in operations:
        operation_id = str(operation.get("id") or "")
        if operation_id:
            entries[operation_id] = str(operation.get("updated_at") or "")
            dismissed += 1
    _write_json(_data_dir() / "failed-operation-dismissals.json", store)
    _state.pop("insights", None)
    return {
        "ok": True,
        "dismissed": dismissed,
        "notes": ["Failed jobs are hidden in this Hermes profile only; Hindsight records and memories were not changed."],
    }


def _insights_restore_failed(bank: Optional[str]) -> Dict[str, Any]:
    hcfg = _read_json(_hs_config_path())
    settings = _settings()
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    if not _ID_RE.match(bank_id):
        return {"ok": False, "restored": 0, "error": "Invalid bank id."}
    profile = _profile(hcfg, settings)
    store = _failed_dismissal_store()
    profile_entries = store.get(profile)
    entries = profile_entries.get(bank_id) if isinstance(profile_entries, dict) else None
    restored = len(entries) if isinstance(entries, dict) else 0
    if isinstance(profile_entries, dict):
        profile_entries.pop(bank_id, None)
        if not profile_entries:
            store.pop(profile, None)
    _write_json(_data_dir() / "failed-operation-dismissals.json", store)
    _state.pop("insights", None)
    return {"ok": True, "restored": restored,
            "notes": ["Dismissed failed jobs are visible again; Hindsight records and memories were not changed."]}


def _hs_send(url: str, method: str, payload: Any = None, timeout: float = 30.0) -> Tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, method=method, data=data,
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return exc.code, None
    except Exception:
        return 0, None


def _hs_error(code: int, body: Any) -> str:
    detail = body.get("detail") if isinstance(body, dict) else body
    if isinstance(detail, list):  # FastAPI validation errors
        detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
    return f"Hindsight returned {code or 'no response'}: {detail or ''}".strip()


# ───────────────────────── bank behaviour + Memory Defense ─────────────────────────

EXTRACTION_MODES = ("concise", "verbose", "verbatim", "chunks", "custom")
DEFENSE_ACTIONS = ("off", "redact", "block")
DEFENSE_PATTERNS = (
    # AI & LLM providers
    "anthropic_key", "openai_project_key", "openai_admin_key", "openai_key",
    "google_api_key", "google_oauth_token", "xai_key", "groq_key", "hindsight_key",
    "huggingface_token", "replicate_token", "perplexity_key", "databricks_token",
    # Cloud & Infra
    "aws_access_key", "aws_session_token", "aws_secret_key", "digitalocean_token",
    # Source control & packages
    "github_fg_pat", "github_token", "github_app_token", "github_user_token",
    "github_refresh", "github_oauth", "gitlab_pat", "npm_token", "pypi_token",
    # Payments & Commerce
    "stripe_secret", "stripe_restricted", "square_token", "braintree_token", "shopify_token",
    # Messaging & Email
    "slack_token", "slack_webhook", "twilio_api_key", "twilio_account_sid",
    "sendgrid_key", "mailgun_key", "discord_bot", "telegram_bot",
    # Databases, Keys & PII
    "db_url_postgres", "db_url_mysql", "db_url_mongodb",
    "private_key_pem", "jwt", "credit_card", "ssn_us",
)
_MISSION_KEYS = ("reflect_mission", "retain_mission", "observations_mission", "retain_custom_instructions",
                 "mcp_server_instructions")
_DISPOSITION_KEYS = ("disposition_skepticism", "disposition_literalism", "disposition_empathy")
_BOOL_KEYS = ("enable_observations", "enable_auto_consolidation", "enable_reranking",
              "recall_decision_model_prune", "recall_decision_model_dedup")
_INT_KEYS = ("retain_chunk_size", "retain_max_completion_tokens", "consolidation_max_tokens")
BANK_EDITABLE = (*_MISSION_KEYS, *_DISPOSITION_KEYS, *_BOOL_KEYS, *_INT_KEYS,
                 "retain_extraction_mode", "memory_defense")


def _bank_ids(base: str) -> List[str]:
    code, body = _hs_json(f"{base.rstrip('/')}/v1/default/banks")
    if code != 200 or not isinstance(body, dict):
        return []
    return sorted({
        str(item.get("bank_id"))
        for item in body.get("banks") or []
        if isinstance(item, dict) and item.get("bank_id") and _ID_RE.match(str(item["bank_id"]))
    })


def _bank_api(bank: Optional[str]) -> Tuple[Optional[str], str, str, List[str]]:
    """(error, bank_id, bank API base, discovered bank ids)."""
    hcfg = _read_json(_hs_config_path())
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    if not _ID_RE.match(bank_id):
        return f"Invalid bank id: {bank_id!r}", bank_id, "", []
    base = _daemon_url(hcfg, _settings()).rstrip("/")
    if not _probe_hindsight(base)["healthy"]:
        return "The daemon is not running; start it to edit bank settings.", bank_id, "", []
    banks = _bank_ids(base)
    if not bank and bank_id not in banks and banks:
        bank_id = banks[0]
    api = f"{base}/v1/default/banks/{urllib.parse.quote(bank_id, safe='')}"
    return None, bank_id, api, banks


def _defense_view(policy: Any) -> Dict[str, Any]:
    """Extract action and excluded pattern labels from a bank's memory_defense policy."""
    if not isinstance(policy, dict) or not policy.get("enabled"):
        return {"action": "off", "exclude": [], "policy": policy, "available_patterns": DEFENSE_PATTERNS}
    rule = next((r for r in policy.get("rules") or [] if isinstance(r, dict) and r.get("on") == "sensitive_data"), None)
    action = rule.get("action") if rule and rule.get("action") in ("redact", "block") else "off"
    exclude = [str(x) for x in (rule.get("exclude") if isinstance(rule, dict) else None) or [] if str(x) in DEFENSE_PATTERNS]
    return {"action": action, "exclude": sorted(set(exclude)), "policy": policy, "available_patterns": DEFENSE_PATTERNS}


def _bank_settings(bank: Optional[str]) -> Dict[str, Any]:
    error, bank_id, api, banks = _bank_api(bank)
    if error:
        return {"ok": False, "error": error}
    code, cfg = _hs_json(f"{api}/config")
    if code == 404:
        return {"ok": False, "bank_id": bank_id, "banks": banks,
                "error": f"Bank '{bank_id}' does not exist yet."}
    if code != 200:
        return {"ok": False, "error": _hs_error(code, cfg)}
    resolved, overrides = cfg.get("config") or {}, cfg.get("overrides") or {}
    # active_only defaults to true upstream, which would hide (and strand) switched-off directives.
    _, directives = _hs_json(f"{api}/directives?limit=200&active_only=false")
    return {
        "ok": True, "bank_id": bank_id, "banks": banks,
        "values": {k: resolved.get(k) for k in BANK_EDITABLE if k != "memory_defense"},
        "overridden": sorted(k for k in overrides if k in BANK_EDITABLE),
        "memory_defense": _defense_view(resolved.get("memory_defense")),
        "directives": [{k: d.get(k) for k in ("id", "name", "content", "priority", "is_active", "tags")}
                       for d in (directives or {}).get("items") or []],
        "extraction_modes": EXTRACTION_MODES,
        "defense_patterns": DEFENSE_PATTERNS,
    }


def _clean_bank_updates(raw: Dict[str, Any], current_policy: Any = None) -> Tuple[Optional[str], Dict[str, Any]]:
    """Validate panel input into a Hindsight config PATCH. None means 'back to the default'."""
    updates: Dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if key in _MISSION_KEYS:
            text = str(value or "").strip()
            max_len = 4000 if key == "mcp_server_instructions" else 8000
            if len(text) > max_len:
                return f"{key} is too long ({max_len} characters max).", {}
            updates[key] = text or None
        elif key in _DISPOSITION_KEYS:
            if value in (None, ""):
                updates[key] = None
            elif str(value).isdigit() and 1 <= int(value) <= 5:
                updates[key] = int(value)
            else:
                return f"{key} must be 1–5.", {}
        elif key in _BOOL_KEYS:
            if value in (None, ""):
                updates[key] = None
            elif isinstance(value, bool):
                updates[key] = value
            elif str(value).lower() in ("true", "1"):
                updates[key] = True
            elif str(value).lower() in ("false", "0"):
                updates[key] = False
            else:
                return f"{key} must be true, false, or default.", {}
        elif key in _INT_KEYS:
            if value in (None, ""):
                updates[key] = None
            else:
                try:
                    n = int(value)
                except (TypeError, ValueError):
                    return f"{key} must be an integer.", {}
                max_val = 128000 if key in ("retain_max_completion_tokens", "consolidation_max_tokens") else 32000
                min_val = 256 if key in ("retain_max_completion_tokens", "consolidation_max_tokens") else 200
                if n < min_val or n > max_val:
                    return f"{key} must be between {min_val} and {max_val}.", {}
                updates[key] = n
        elif key == "retain_extraction_mode":
            if value not in EXTRACTION_MODES:
                return f"retain_extraction_mode must be one of {', '.join(EXTRACTION_MODES)}.", {}
            updates[key] = value
        elif key == "memory_defense":
            existing_view = _defense_view(current_policy)
            if isinstance(value, dict):
                action = value.get("action") if "action" in value else existing_view["action"]
                raw_exclude = value.get("exclude") if "exclude" in value else existing_view["exclude"]
            else:
                action = value
                raw_exclude = existing_view["exclude"]
            if action not in DEFENSE_ACTIONS:
                return "Memory Defense must be off, redact or block.", {}
            if isinstance(raw_exclude, str):
                exclude_list = [x.strip() for x in raw_exclude.split(",") if x.strip()]
            elif isinstance(raw_exclude, list):
                exclude_list = [str(x).strip() for x in raw_exclude if str(x).strip()]
            else:
                exclude_list = []
            unknown = sorted(set(exclude_list) - set(DEFENSE_PATTERNS))
            if unknown:
                return f"Unknown Memory Defense pattern(s): {', '.join(unknown)}.", {}
            if action == "off":
                updates[key] = None
            else:
                rule_obj: Dict[str, Any] = {"on": "sensitive_data", "action": action}
                if exclude_list:
                    rule_obj["exclude"] = sorted(set(exclude_list))
                # Preserve any non-sensitive_data rules if present on the bank
                other_rules = [r for r in (current_policy.get("rules") if isinstance(current_policy, dict) else None) or []
                               if isinstance(r, dict) and r.get("on") != "sensitive_data"]
                updates[key] = {"enabled": True, "rules": [rule_obj, *other_rules]}
        else:
            return f"'{key}' can't be edited here.", {}
    if not updates:
        return "Nothing to update.", {}
    return None, updates


def _update_bank(bank: Optional[str], raw: Dict[str, Any]) -> Dict[str, Any]:
    error, bank_id, api, _ = _bank_api(bank)
    if error:
        return {"ok": False, "error": error}
    _, current_cfg = _hs_json(f"{api}/config")
    current_policy = ((current_cfg or {}).get("config") or {}).get("memory_defense") if isinstance(current_cfg, dict) else None
    error, updates = _clean_bank_updates(raw, current_policy=current_policy)
    if error:
        return {"ok": False, "error": error}
    code, body = _hs_send(f"{api}/config", "PATCH", {"updates": updates})
    if not 200 <= code < 300:
        return {"ok": False, "error": _hs_error(code, body)}
    notes = [f"Saved {', '.join(sorted(updates))} for bank '{bank_id}'."]
    if "memory_defense" in updates:
        notes.append("Memory Defense applies to conversations stored from now on; existing memories are unchanged.")
    if "retain_extraction_mode" in updates or "retain_mission" in updates:
        notes.append("Extraction settings apply to new conversations; reprocess older ones to re-extract them.")
    return {"ok": True, "notes": notes, **_bank_settings(bank_id)}


def _dry_run_extract(bank: Optional[str], raw: Dict[str, Any]) -> Dict[str, Any]:
    """Preview candidate fact extraction via POST /memories/dry-run-extract without persisting anything."""
    error, bank_id, api, _ = _bank_api(bank)
    if error:
        return {"ok": False, "error": error}
    content = str((raw or {}).get("content") or "").strip()
    if not content:
        return {"ok": False, "error": "Enter sample text to preview fact extraction."}
    if len(content) > 16000:
        return {"ok": False, "error": "Sample text is too long (16,000 characters max)."}
    payload: Dict[str, Any] = {"content": content}
    context = str((raw or {}).get("context") or "").strip()
    if context:
        payload["context"] = context[:500]
    for key in ("retain_mission", "retain_extraction_mode", "retain_custom_instructions"):
        if key in (raw or {}) and raw[key] is not None:
            val = str(raw[key]).strip()
            if val:
                payload[key] = val
    if (raw or {}).get("retain_chunk_size") not in (None, ""):
        try:
            payload["retain_chunk_size"] = max(200, min(32000, int(raw["retain_chunk_size"])))
        except (TypeError, ValueError):
            pass
    code, body = _hs_send(f"{api}/memories/dry-run-extract", "POST", payload, timeout=120.0)
    if not 200 <= code < 300 or not isinstance(body, dict):
        return {"ok": False, "error": _hs_error(code, body)}
    return {
        "ok": True,
        "bank_id": bank_id,
        "facts": body.get("facts") or [],
        "chunks": body.get("chunks") or [],
        "usage": body.get("usage") or {},
    }


def _directive(bank: Optional[str], action: str, directive_id: Optional[str], raw: Dict[str, Any]) -> Dict[str, Any]:
    error, bank_id, api, _ = _bank_api(bank)
    if error:
        return {"ok": False, "error": error}
    if directive_id is not None and not _ID_RE.match(directive_id):
        return {"ok": False, "error": "Invalid directive id."}
    payload: Dict[str, Any] = {}
    for key in ("name", "content"):
        if key in (raw or {}):
            payload[key] = str(raw[key] or "").strip()
            if not payload[key]:
                return {"ok": False, "error": f"Directive {key} can't be empty."}
    if "is_active" in (raw or {}):
        payload["is_active"] = bool(raw["is_active"])
    if "priority" in (raw or {}) and raw["priority"] not in (None, ""):
        try:
            payload["priority"] = int(raw["priority"])
        except (TypeError, ValueError):
            return {"ok": False, "error": "Directive priority must be a whole number."}
    if "tags" in (raw or {}):
        raw_tags = raw["tags"]
        if isinstance(raw_tags, str):
            payload["tags"] = [t.strip() for t in raw_tags.split(",") if t.strip()]
        elif isinstance(raw_tags, list):
            payload["tags"] = [str(t).strip() for t in raw_tags if str(t).strip()]
        else:
            payload["tags"] = []
    if action == "create":
        if not (payload.get("name") and payload.get("content")):
            return {"ok": False, "error": "A directive needs a name and content."}
        code, body = _hs_send(f"{api}/directives", "POST", payload)
    elif action == "update" and directive_id:
        code, body = _hs_send(f"{api}/directives/{directive_id}", "PATCH", payload)
    elif action == "delete" and directive_id:
        code, body = _hs_send(f"{api}/directives/{directive_id}", "DELETE")
    else:
        return {"ok": False, "error": f"unknown directive action {action}"}
    if not 200 <= code < 300:
        return {"ok": False, "error": _hs_error(code, body)}
    return _bank_settings(bank_id)


# ───────────────────────── logs ─────────────────────────

LOG_SOURCES = {"daemon": "{profile}.log", "ui": "{profile}.ui.log"}


def _redact(text: str) -> str:
    """_safe's secret scrubbing without its length cap."""
    text = re.sub(r"(sk-[A-Za-z0-9_\-]{8})[A-Za-z0-9_\-]+", r"\1…", text)
    text = re.sub(r"(?i)(api[_-]?key|token|secret|password)(\s*[:=]\s*)\S+", r"\1\2[REDACTED]", text)
    return re.sub(r"(postgres(?:ql)?://[^:\s/@]+:)[^@\s]+@", r"\1***@", text)


def _tail(path: Path, lines: int) -> str:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size, block, data = fh.tell(), 65536, b""
        while size > 0 and data.count(b"\n") <= lines:
            step = min(block, size)
            size -= step
            fh.seek(size)
            data = fh.read(step) + data
    return "\n".join(data.decode("utf-8", "replace").splitlines()[-lines:])


def _log_path(source: str) -> Path:
    return Path.home() / ".hindsight" / "profiles" / LOG_SOURCES[source].format(
        profile=_profile(_read_json(_hs_config_path()), _settings()))


def _logs(source: str, lines: int) -> Dict[str, Any]:
    if source not in LOG_SOURCES:
        return {"ok": False, "error": f"unknown log {source}"}
    path = _log_path(source)
    if not path.is_file():
        return {"ok": True, "path": str(path), "text": "", "size_bytes": 0}
    lines = max(20, min(int(lines or 200), 2000))
    return {"ok": True, "path": str(path), "size_bytes": path.stat().st_size, "lines": lines,
            "text": _redact(_tail(path, lines))}


@router.api_route("/logs/clear", methods=["POST"])
def logs_clear(source: str = Query("daemon"), rotated: bool = Query(False)) -> Dict[str, Any]:
    """Empty a profile log in place (Windows: truncate works on files another process
    keeps open for append) and optionally delete the rotated .N backups."""
    if source not in LOG_SOURCES:
        return {"ok": False, "error": f"unknown log {source}"}
    path = _log_path(source)
    errors: list = []
    cleared = 0
    if path.is_file():
        try:
            with open(path, "r+", encoding="utf-8", errors="replace") as fh:
                fh.truncate(0)
            cleared += 1
        except OSError as exc:
            errors.append(f"{path.name}: {exc}")
    if rotated:
        for extra in sorted(path.parent.glob(path.name + ".*")):
            if extra.suffix in {".lock", ".gz-bak"}:
                continue
            try:
                extra.unlink()
                cleared += 1
            except OSError as exc:
                errors.append(f"{extra.name}: {exc}")
    return {"ok": not errors, "cleared": cleared, "errors": errors, "path": str(path)}


# ───────────────────────── daemon issue detection ─────────────────────────
# Scans the daemon log for model-provider failures (rejected keys, quota, unknown model ids,
# expired subscription auth) that 1.1 stops retrying silently, and gives each a concrete fix.

_LL_LOG_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})")
_ISSUE_PATTERNS = [
    (re.compile(r"(?i)unauthorized|\b401\b|\b403\b|incorrect api key|invalid[_ -]?api[_ -]?key|"
                r"api key[field .]*(not valid|was none|was rejected|rejected|denied)|not authenticated"),
     "LLM key rejected", True,
     "Re-apply the Memory LLM (Apply & restart daemon); the provider key is missing or wrong."),
    (re.compile(r"(?i)quota|insufficient credits|credits? exhausted|billing|usage limit|payment|"
                r"deferred.*(embedding|credit)"),
     "Provider quota/billing is blocking memory calls", True,
     "Check the provider account (credits/plan) or switch the Memory LLM to another source."),
    (re.compile(r"(?i)model (not found|does not exist|is unavailable|unknown)|unknown model|no such model|"
                r"got an? unknown model"),
     "Provider does not know this model id", True,
     "Check the model id in the Memory LLM card; prefer a model from the picker list."),
    (re.compile(r"(?i)refresh_token_reused|refresh token|codex.*(login|expired|re-auth)|not logged in|"
                r"'login' command|entitlement|subscription"),
     "Subscription authorization problem", True,
     "Run the provider's login flow (see the Isolated auth section); the daemon uses its own auth home."),
    (re.compile(r"(?i)connection (refused|error|closed|reset|timed out)|failed to (connect|reach)|"
                r"connectionerror| appDelegate connection refused"),
     "LLM endpoint unreachable", False,
     "Check the endpoint is running and the base URL (Base URL field in the Memory LLM card)."),
]
_ISSUE_WINDOW_HOURS = 4


def _daemon_issues(hcfg: Dict[str, Any], settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Latest occurrence of each provider failure in the daemon log (last N hours)."""
    path = Path.home() / ".hindsight" / "profiles" / "{}.log".format(_profile(hcfg, settings))
    try:
        text = _redact(_tail(path, 4000))
    except OSError:
        return []
    cutoff = time.time() - _ISSUE_WINDOW_HOURS * 3600
    issues: Dict[str, Dict[str, Any]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        stamp = _LL_LOG_TS.match(line)
        if stamp:
            try:
                ts = time.mktime(time.strptime(f"{stamp.group(1)} {stamp.group(2)}", "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                ts = None
            if ts is not None and ts < cutoff:
                continue  # older than the window: no longer actionable
        for rx, title, warn, hint in _ISSUE_PATTERNS:
            if rx.search(line) and title not in issues:
                issues[title] = {"title": title, "warn": warn, "hint": hint,
                                 "sample": _safe(line)[:300]}
    return list(issues.values())


# ───────────────────────── versions + upgrades ─────────────────────────

CORE_PACKAGES = ("hindsight-all", "hindsight-embed[server]")
SLIM_PACKAGES = ("hindsight-api-slim", "hindsight-embed[server]")
INSTALL_PROFILES = ("full", "slim")
CHANGELOG_URL = "https://hindsight.ai/blog"
_CORE_RE = re.compile(r"^hindsight-(all|api-slim|api|embed)\b")


def _snapshot_dir() -> Path:
    path = _data_dir() / "env-snapshots"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _detect_install_profile(settings: Dict[str, Any], deps: Optional[Dict[str, Any]] = None) -> str:
    explicit = str(settings.get("install_profile") or "").strip().lower()
    if explicit in INSTALL_PROFILES:
        return explicit
    pkgs = " ".join(str(p) for p in (settings.get("packages") or []))
    if "hindsight-api-slim" in pkgs and "hindsight-all" not in pkgs:
        return "slim"
    if deps and deps.get("hindsight-api-slim") and not deps.get("hindsight-all"):
        return "slim"
    return "full"


def _install_specs(settings: Dict[str, Any], version: Optional[str],
                   install_profile: Optional[str] = None) -> List[str]:
    """Core packages pinned together to one version, plus any extra packages from settings."""
    extras = [p for p in settings.get("packages") or DEFAULT_PACKAGES if not _CORE_RE.match(p)]
    chosen = install_profile if install_profile in INSTALL_PROFILES else _detect_install_profile(settings)
    core = SLIM_PACKAGES if chosen == "slim" else CORE_PACKAGES
    pin = f"=={version}" if version else ""
    return [f"{p}{pin}" for p in core] + extras


def _version_key(v: str) -> Tuple:
    return tuple(int(p) if p.isdigit() else -1 for p in re.split(r"[.\-+]", v))


def _pypi_versions() -> Dict[str, Any]:
    cached = _state.get("pypi") or {}
    if time.time() - cached.get("at", 0) < 3600:
        return cached["data"]
    code, body = _hs_json("https://pypi.org/pypi/hindsight-all/json", timeout=15.0)
    if code != 200 or not isinstance(body, dict):
        return {"ok": False, "error": "Could not reach PyPI to check for updates."}
    stable = sorted((v for v, files in (body.get("releases") or {}).items()
                     if files and re.fullmatch(r"\d+(\.\d+)*", v)), key=_version_key)
    data = {"ok": True, "latest": (body.get("info") or {}).get("version"), "recent": stable[-8:][::-1]}
    _state["pypi"] = {"at": time.time(), "data": data}
    return data


def _uv() -> Optional[str]:
    return shutil.which("uv")


def _versions() -> Dict[str, Any]:
    deps = _deps(force=True)
    settings = _settings()
    installed = deps.get("hindsight-all") or deps.get("hindsight-api-slim") or deps.get("hindsight-api")
    pypi = _pypi_versions()
    latest = pypi.get("latest")
    snapshots = sorted((p for p in _snapshot_dir().glob("*.txt")), key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "ok": True, "installed": {k: deps.get(k) for k in VERSION_PACKAGES}, "latest": latest,
        "installed_version": installed,
        "install_profile": _detect_install_profile(settings, deps),
        "available": pypi.get("recent") or [], "pypi_error": pypi.get("error"),
        "update_available": bool(installed and latest and _version_key(latest) > _version_key(installed)),
        "changelog": CHANGELOG_URL, "uv": _uv(),
        "snapshots": [{"name": p.name, "at": p.stat().st_mtime} for p in snapshots[:10]],
    }


def _parse_freeze_lines(text: str) -> Dict[str, str]:
    """Parse `uv pip freeze` output into {normalized_package_name: version_or_spec}."""
    packages: Dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        if "==" in line:
            name, ver = line.split("==", 1)
            packages[re.sub(r"[-_.]+", "-", name.strip().lower())] = ver.strip()
        elif " @ " in line:
            name, spec = line.split(" @ ", 1)
            packages[re.sub(r"[-_.]+", "-", name.strip().lower())] = spec.strip()
    return packages


def _snapshot_diff(name: str) -> Dict[str, Any]:
    """Compare a saved uv snapshot against the currently installed isolated environment."""
    snapshot = _snapshot_dir() / (name or "")
    if not re.fullmatch(r"[\w.\-]+\.txt", name or "") or not snapshot.is_file():
        return {"ok": False, "error": "Unknown snapshot."}
    settings = _settings()
    venv = _env_dir(settings)
    py, uv = _python_in(venv), _uv()
    if not py or not uv:
        return {"ok": False, "error": "Diffing requires the isolated env's Python and uv on PATH."}
    code, current_raw, err = _run([uv, "pip", "freeze", "--python", str(py)], 60)
    if code != 0:
        return {"ok": False, "error": f"Could not inspect current environment: {_safe(err or current_raw)}"}
    snap_pkgs = _parse_freeze_lines(snapshot.read_text(encoding="utf-8", errors="replace"))
    curr_pkgs = _parse_freeze_lines(current_raw)
    all_names = sorted(set(snap_pkgs) | set(curr_pkgs))
    changed, added_on_rollback, removed_on_rollback = [], [], []
    unchanged_count = 0
    for pkg in all_names:
        s_ver, c_ver = snap_pkgs.get(pkg), curr_pkgs.get(pkg)
        if s_ver == c_ver:
            unchanged_count += 1
        elif s_ver is not None and c_ver is not None:
            changed.append({"package": pkg, "current": c_ver, "snapshot": s_ver})
        elif s_ver is not None:
            added_on_rollback.append({"package": pkg, "snapshot": s_ver})
        else:
            removed_on_rollback.append({"package": pkg, "current": c_ver})
    # Sort hindsight* and core packages to the top of changed list
    changed.sort(key=lambda x: (0 if x["package"].startswith("hindsight") else 1, x["package"]))
    return {
        "ok": True,
        "snapshot": name,
        "changed": changed,
        "added": added_on_rollback,
        "removed": removed_on_rollback,
        "unchanged_count": unchanged_count,
        "total_changes": len(changed) + len(added_on_rollback) + len(removed_on_rollback),
    }


def _env_change(settings: Dict[str, Any], install: List[str], label: str) -> Dict[str, Any]:
    """Stop the daemon, snapshot the env, apply `install`, restart; on a failed start roll back."""
    venv = _env_dir(settings)
    py, uv = _python_in(venv), _uv()
    if not py or not uv:
        return {"ok": False, "error": "Upgrades need the isolated env's Python and uv on PATH."}
    hcfg = _read_json(_hs_config_path())
    was_running = _probe_hindsight(_daemon_url(hcfg, settings))["healthy"]
    before = _deps(force=True).get("hindsight-all") or _deps().get("hindsight-api-slim") or "unknown"
    code, frozen, err = _run([uv, "pip", "freeze", "--python", str(py)], 120)
    if code != 0:
        return {"ok": False, "error": f"Could not snapshot the environment: {_safe(err or frozen)}"}
    snapshot = _snapshot_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-hindsight-{before}.txt"
    snapshot.write_text(frozen, encoding="utf-8")
    for old in sorted(_snapshot_dir().glob("*.txt"), key=lambda p: p.stat().st_mtime)[:-10]:
        old.unlink(missing_ok=True)

    _stop_ui(hcfg, settings)  # both hold files in the env open (Windows can't replace them)
    _stop_daemon(hcfg, settings)
    code, out, err = _run([uv, "pip", *install, "--python", str(py)], 1800)
    log = _safe(out + err)
    if code != 0:
        _run([uv, "pip", "sync", "--python", str(py), str(snapshot)], 1800)
        if was_running:
            _ensure(force_restart=True)
        return {"ok": False, "error": f"{label} failed; the environment was restored.", "output": log}
    _state["deps_at"] = 0.0
    after_deps = _deps(force=True)
    after = after_deps.get("hindsight-all") or after_deps.get("hindsight-api-slim") or after_deps.get("hindsight-api")
    notes = [f"{label}: hindsight {before} → {after}. Snapshot saved as {snapshot.name}."]
    if was_running:
        started = _ensure(force_restart=True)
        if not started.get("ok"):
            _stop_daemon(hcfg, settings)
            _run([uv, "pip", "sync", "--python", str(py), str(snapshot)], 1800)
            _ensure(force_restart=True)
            return {"ok": False, "error": f"The daemon would not start on {after}; rolled back to {before}.",
                    "output": _safe(started.get("error") or "")}
        notes.append(f"Daemon restarted on {after}.")
    return {"ok": True, "notes": notes, "output": log}


def _upgrade(version: Optional[str], install_profile: Optional[str] = None) -> Dict[str, Any]:
    with _lock:  # ensure ticks back off (non-blocking acquire) while the env is replaced
        settings = _settings()
        target = version or _pypi_versions().get("latest")
        if not target or not re.fullmatch(r"\d+(\.\d+)*", target):
            return {"ok": False, "error": "No valid target version."}
        chosen_profile = (install_profile or "").strip().lower()
        if chosen_profile and chosen_profile not in INSTALL_PROFILES:
            return {"ok": False, "error": f"install_profile must be one of {', '.join(INSTALL_PROFILES)}."}
        effective_profile = chosen_profile or _detect_install_profile(settings)
        specs = _install_specs(settings, target, install_profile=effective_profile)
        install_args = ["install", *specs]
        result = _env_change(settings, install_args, f"Install {target} ({effective_profile})")
        if result.get("ok"):
            if effective_profile == "slim":
                # If switching from full to slim, uninstall the hindsight-all metapackage wrapper
                venv = _env_dir(settings)
                py, uv = _python_in(venv), _uv()
                if py and uv:
                    _run([uv, "pip", "uninstall", "--python", str(py), "hindsight-all"], 120)
                    _state["deps_at"] = 0.0
            settings["install_profile"] = effective_profile
            settings["packages"] = specs
            _save_settings(settings)
        return result


def _rollback(name: str) -> Dict[str, Any]:
    with _lock:
        snapshot = _snapshot_dir() / name
        if not re.fullmatch(r"[\w.\-]+\.txt", name or "") or not snapshot.is_file():
            return {"ok": False, "error": "Unknown snapshot."}
        settings = _settings()
        result = _env_change(settings, ["sync", str(snapshot)], f"Roll back to {name}")
        if result.get("ok"):
            deps_now = _deps(force=True)
            version = deps_now.get("hindsight-all") or deps_now.get("hindsight-api-slim")
            prof = "slim" if deps_now.get("hindsight-api-slim") and not deps_now.get("hindsight-all") else "full"
            settings["install_profile"] = prof
            settings["packages"] = _install_specs(settings, version, install_profile=prof)
            _save_settings(settings)
        return result


def _prune_cache() -> Dict[str, Any]:
    uv = _uv()
    if not uv:
        return {"ok": False, "error": "uv is not on PATH."}
    code, out, err = _run([uv, "cache", "prune"], 600)
    return {"ok": code == 0, "notes": [line for line in (out + err).strip().splitlines()[-3:] if line]}


# ───────────────────────── dependencies ─────────────────────────

VERSION_PACKAGES = ("hindsight-all", "hindsight-embed", "hindsight-api-slim", "hindsight-client", "fastmcp", "mcp")
_DEPS_SCRIPT = r"""
import json, sys, importlib.metadata as m
r = {"prefix": sys.prefix, "python_version": sys.version.split()[0]}
for d in ("hindsight-all", "hindsight-embed", "hindsight-api", "hindsight-api-slim", "hindsight-client",
          "fastmcp", "mcp"):
    try: r[d] = m.version(d)
    except Exception: r[d] = None
try:
    from fastmcp import FastMCP
    FastMCP("probe")
    r["fastmcp_server"] = True
except Exception as e:
    r["fastmcp_server"] = False
    r["fastmcp_error"] = str(e)[:500]
print(json.dumps(r))
"""


def _hermes_has_client() -> bool:
    try:
        return importlib.util.find_spec("hindsight_client") is not None
    except Exception:
        return False


def _deps(force: bool = False) -> Dict[str, Any]:
    if not force and _state["deps"] and time.time() - _state["deps_at"] < 300:
        return _state["deps"]
    info = _env_info()
    data: Dict[str, Any] = {"env": info, "hermes_client": _hermes_has_client()}
    if info["python"]:
        code, out, err = _run([info["python"], "-c", _DEPS_SCRIPT], 60)
        try:
            data.update(json.loads(out.strip().splitlines()[-1]))
        except Exception:
            data["error"] = _safe(err or out) or f"probe exited with {code}"
    data["hindsight_embed"] = _find_exe("hindsight-embed")
    data["ok"] = bool(info["usable"] and data.get("fastmcp_server") and data["hindsight_embed"])
    _state["deps"], _state["deps_at"] = data, time.time()
    return data


def _create_env(settings: Dict[str, Any]) -> Dict[str, Any]:
    venv = _env_dir(settings)
    if _is_hermes_env(venv):
        return {"ok": False, "error": f"Refusing to install into the Hermes environment ({venv})."}
    uv = shutil.which("uv")
    notes: List[str] = []
    logs: List[str] = []

    if _python_in(venv) is None:
        venv.parent.mkdir(parents=True, exist_ok=True)
        if uv:
            cmd = [uv, "venv", "--python", str(settings.get("python_version") or "3.12"), str(venv)]
        else:
            cmd = [_base_python(), "-m", "venv", str(venv)]
        code, out, err = _run(cmd, 900)
        logs.append(out + err)
        if code != 0 or _python_in(venv) is None:
            return {"ok": False, "error": _safe(err or out) or "venv creation failed", "output": _safe("\n".join(logs))}
        notes.append(f"Created environment at {venv} ({'uv' if uv else 'python -m venv'}).")

    py = str(_python_in(venv))
    # Repair keeps the installed Hindsight version (a stale pin in settings once meant "Update
    # environment" would downgrade); a fresh env gets the latest. Upgrades go through /versions.
    installed = _deps(force=True).get("hindsight-all") or _deps().get("hindsight-api-slim")
    pkgs = _install_specs(settings, installed)
    if uv:
        cmd = [uv, "pip", "install", "--python", py, *pkgs]
    else:
        cmd = [py, "-m", "pip", "install", *pkgs]
    code, out, err = _run(cmd, 1800)
    logs.append(out + err)
    deps = _deps(force=True)
    if code != 0:
        return {"ok": False, "error": _safe(err or out), "output": _safe("\n".join(logs)), "deps": deps}
    notes.append(f"Installed: {' '.join(pkgs)}")
    notes.append("Restart the daemon to run it from this environment.")
    return {"ok": True, "notes": notes, "output": _safe("\n".join(logs)), "deps": deps}


# ───────────────────────── status / ensure ─────────────────────────

def _status() -> Dict[str, Any]:
    settings = _settings()
    path = _hs_config_path()
    hcfg = _read_json(path)
    cfg = _hermes_config()
    sel = _selection(settings)
    desired = _map_to_hindsight(sel)
    daemon_url = _daemon_url(hcfg, settings)
    probe = _probe_hindsight(daemon_url)
    ui = _ui_status(hcfg, settings, daemon_url)
    deps = _deps()
    env = deps["env"]
    memory_provider = (cfg.get("memory") or {}).get("provider") if isinstance(cfg.get("memory"), dict) else None

    warnings: List[str] = []
    if _state.get("config_error"):
        warnings.append(f"Can't read Hermes config.yaml ({_state['config_error']}); provider and model info below may be wrong.")
    if not env["exists"]:
        warnings.append(f"Isolated Hindsight environment not found at {env['path']}. Use 'Create environment'.")
    elif env["is_hermes_env"]:
        warnings.append("The configured environment is the Hermes venv. Point the plugin at a separate env.")
    elif not deps.get("ok"):
        warnings.append("Isolated environment is incomplete (hindsight-embed or fastmcp server missing). Use 'Update environment'.")
    if not deps.get("hermes_client"):
        warnings.append("hindsight_client is not importable in Hermes' own environment (e.g. after a Hermes update). "
                        "The Hermes memory provider needs it to reach the daemon over HTTP.")
    if hcfg.get("mode") == "local_embedded":
        warnings.append("Mode is local_embedded: Hermes may start Hindsight from its own venv. "
                        "managed_external mode avoids this.")
    if memory_provider != "hindsight" and not _state.get("config_error"):
        warnings.append(f"Hermes memory.provider is '{memory_provider}', so the agent does not use Hindsight yet.")
    if not desired.get("supported"):
        warnings.append(desired.get("reason") or "Selected model cannot be mapped to Hindsight.")
    elif desired.get("key_env") and not _llm_api_key(hcfg, desired):
        warnings.append(f"{desired['key_env']} (or HINDSIGHT_LLM_API_KEY) is not set in $HERMES_HOME/.env.")
    issues = _daemon_issues(hcfg, settings)
    for issue in issues:
        if issue.get("warn"):
            warnings.append(f"{issue['title']} — {issue['hint']}")

    in_sync = all(hcfg.get(k) == desired.get(k) or (not hcfg.get(k) and not desired.get(k))
                  for k in ("llm_provider", "llm_model", "llm_base_url"))
    return {
        "ok": True,
        "version": VERSION,
        "config_path": str(path),
        "config_exists": path.exists(),
        "mode": hcfg.get("mode"),
        "api_url": hcfg.get("api_url"),
        "managed": _is_managed(hcfg, settings),
        "profile": _profile(hcfg, settings),
        "env": env,
        "daemon": {**probe, "running": probe["healthy"], "idle_stopped": _idle_stopped(),
                   "manually_stopped": _manual_marker().exists()},
        "ui": ui,
        "selection": {k: v for k, v in sel.items() if k != "key_env"},
        "hindsight_llm": {k: hcfg.get(k) for k in ("llm_provider", "llm_model", "llm_base_url")},
        "desired_llm": {k: desired.get(k) for k in ("llm_provider", "llm_model", "llm_base_url", "supported", "reason")},
        "in_sync": in_sync,
        "task_llms": _task_llm_summary(hcfg, settings),
        "llm_failover": _llm_failover_summary(settings),
        "settings": settings,
        "deps": deps,
        "memory_provider": memory_provider,
        "warnings": warnings,
        "llm_issues": issues,
        "last_error": _state.get("last_error"),
    }


def _ensure(force_restart: bool = False, wake: bool = False) -> Dict[str, Any]:
    """wake: an explicit user start, which also lifts an idle shutdown."""
    if not _lock.acquire(blocking=False):
        return {"ok": True, "busy": True}
    try:
        if wake or force_restart:
            _idle_marker().unlink(missing_ok=True)
            _manual_marker().unlink(missing_ok=True)
        settings = _settings()
        hcfg, notes, changed = _auto_configure(settings)
        desired = _map_to_hindsight(_selection(settings))
        model_changed = bool(desired.get("supported") and _apply_llm(hcfg, desired))
        if model_changed and not force_restart and _is_managed(hcfg, settings):
            activity = _daemon_activity(_daemon_url(hcfg, settings))
            if activity is not None and activity[1]:
                # A restart now would drop an in-flight retain/recall; nothing is written, so the
                # next tick sees the same change and applies it.
                return {"ok": True, "notes": notes, "deferred": "Model change waits for the current memory request."}
        if changed or model_changed:
            _write_json(_hs_config_path(), hcfg)
        if model_changed:
            notes.append(f"Hindsight LLM → {hcfg.get('llm_provider')}:{hcfg.get('llm_model')}")

        result: Dict[str, Any] = {"ok": True, "notes": notes, "model_changed": model_changed}
        if not _is_managed(hcfg, settings):
            result["skipped"] = "Hindsight is not pointed at the plugin-managed daemon."
            return result
        if not settings.get("auto_start", True) and not force_restart:
            result["skipped"] = "auto_start disabled."
            return result

        running = _probe_hindsight(_daemon_url(hcfg, settings))["healthy"]
        if running and not model_changed and not force_restart:
            _ensure_watcher(hcfg, settings)
            if _idle_expired(hcfg, settings):
                stopped = _stop_daemon(hcfg, settings)
                if stopped["ok"]:
                    _write_json(_idle_marker(), {"backend_pid": os.getpid(), "at": time.time()})
                    _state["idle"] = None
                    result["daemon"] = "stopped_idle"
                    notes.append("Hindsight daemon stopped after being idle; it starts again on your next message.")
                    return result
            result["daemon"] = "running"
            return result
        if not running and _manual_marker().exists():
            result["skipped"] = "Stopped manually; click Start to run it again."
            return result
        if not running and _idle_stopped():
            result["skipped"] = "Stopped after being idle; starts again on your next message."
            return result

        info = _env_info(settings)
        if not info["usable"]:
            result.update(ok=False, error=f"Isolated Hindsight environment missing or not allowed: {info['path']}. "
                                          "Create it on the Hindsight page.")
            return result
        deps = _deps()
        if not deps.get("fastmcp_server"):
            result.update(ok=False, error="fastmcp server support missing in the isolated env; use 'Update environment'.",
                          deps=deps)
            return result

        start = _start_daemon(hcfg, settings, desired, restart=running or force_restart)
        result.update(ok=start["ok"], daemon=start)
        for auth_note in start.get("auth_notes") or []:
            notes.append(auth_note)
        if start.get("migrations"):
            notes.append("Schema migrations were detected during startup; the first start after a "
                         "Hindsight upgrade can be slow.")
        if start.get("ok"):
            _state["last_error"] = None
            _state["idle"] = None
            _ensure_watcher(hcfg, settings)
            detected = urllib.parse.urlparse(start["url"]).port
            if detected and detected != int(settings.get("daemon_port") or DEFAULT_DAEMON_PORT):
                settings["daemon_port"] = detected
                _save_settings(settings)
                hcfg["api_url"] = _managed_url(settings)
                _write_json(_hs_config_path(), hcfg)
                notes.append(f"Daemon listens on {detected}; config updated.")
        else:
            result["error"] = start.get("error")
            hint_parts = [start["hint"]] if start.get("hint") else []
            if hint_parts:
                result["hint"] = " ".join(hint_parts)
        return result
    except Exception as exc:
        _state["last_error"] = _safe(exc)
        return {"ok": False, "error": _state["last_error"]}
    finally:
        _lock.release()


# ───────────────────────── endpoints ─────────────────────────

@router.api_route("/status", methods=["GET"])
def status() -> Dict[str, Any]:
    return _status()


@router.api_route("/ensure", methods=["GET", "POST"])
def ensure() -> Dict[str, Any]:
    return _ensure()


@router.api_route("/daemon/{action}", methods=["GET", "POST"])
def daemon_action(action: str) -> Dict[str, Any]:
    if action == "start":
        return _ensure(wake=True)
    if action == "restart":
        return _ensure(force_restart=True)
    if action == "stop":
        with _lock:
            stopped = _stop_daemon(_read_json(_hs_config_path()), _settings())
            if stopped["ok"]:
                _write_json(_manual_marker(), {"at": time.time()})
                _idle_marker().unlink(missing_ok=True)
            return stopped
    return {"ok": False, "error": f"unknown action {action}"}


@router.api_route("/insights", methods=["GET"])
def insights(bank: Optional[str] = Query(None), refresh: bool = Query(False)) -> Dict[str, Any]:
    return _insights(bank, refresh)


@router.api_route("/insights/{kind}", methods=["POST"])
def insights_action(kind: str, id: str = Query(...), bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    if kind not in {"retry", "reprocess"}:
        return {"ok": False, "error": f"unknown action {kind}"}
    return _insights_action(kind, bank, id)


@router.api_route("/insights/failed/clear", methods=["POST"])
def insights_clear_failed(bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _insights_clear_failed(bank)


@router.api_route("/insights/failed/dismiss", methods=["POST"])
def insights_dismiss_failed(bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _insights_clear_failed(bank)


@router.api_route("/insights/failed/restore", methods=["POST"])
def insights_restore_failed(bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _insights_restore_failed(bank)


# ───────────────────────── usage, capabilities and traces ─────────────────────────
# Hindsight itself records every model call in llm_requests (per bank); these read its
# /stats and trace endpoints for the plugin's usage card, plus resolve the prompt-cache
# mode the selected lane will use, so capability badges come from REAL behavior.

_USAGE_PERIODS = ("1d", "7d", "30d")
_CACHE_AFFINITY_MODES = ("auto", "none", "xai_conv_id", "openai_prompt_cache_key")
EMBEDDING_PROVIDERS = ("local", "onnx", "openai", "litellm", "tei")
RERANKER_PROVIDERS = ("local", "onnx", "flashrank", "litellm", "tei")
DECISION_PROVIDERS = ("none", "hindsight", "typesafe", "cloudflare", "openai",
                      "ollama", "lmstudio", "llamacpp", "litellm", "openrouter")
QUERY_ANALYZERS = ("text2date", "dateparser")
_CALL_TYPES = ("llm", "embedding", "rerank", "decision")
_CALL_TYPE_LABELS = {"llm": "LLM", "embedding": "Embeddings", "rerank": "Reranker", "decision": "Decision model"}


def _cache_mode_resolved(desired: Dict[str, Any]) -> str:
    """Mirror hindsight's resolve_cache_affinity('auto') for the current lane."""
    mode = str(_settings().get("llm_cache_affinity") or "auto")
    if mode != "auto":
        return mode
    base = str(desired.get("llm_base_url") or "")
    host = urllib.parse.urlparse(base).hostname or ""
    if host == "x.ai" or host.endswith(".x.ai") or host == "grok.com" or host.endswith(".grok.com"):
        return "xai_conv_id"
    if not base or host == "openai.com" or host.endswith(".openai.com"):
        return "openai_prompt_cache_key"
    return "none"


def _sum_buckets(buckets: Any) -> Dict[str, Any]:
    out = {"calls": 0, "success": 0, "error": 0, "duration_ms": 0,
           "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "total_tokens": 0}
    for bucket in (buckets if isinstance(buckets, list) else []):
        statuses = bucket.get("statuses") if isinstance(bucket, dict) else None
        tokens = bucket.get("tokens") if isinstance(bucket, dict) else None
        if isinstance(bucket, dict):
            out["calls"] += int(bucket.get("total") or 0)
            out["duration_ms"] += int(bucket.get("duration_ms") or 0)
        if isinstance(statuses, dict):
            if not bucket.get("total"):
                out["calls"] += int(statuses.get("total") or 0)
            out["success"] += int(statuses.get("success") or 0)
            out["error"] += int(statuses.get("error") or 0)
        if isinstance(tokens, dict):
            for key in ("input", "output", "cached"):
                out[f"{key}_tokens"] += int(tokens.get(key) or 0)
            out["total_tokens"] += int(tokens.get("total") or ((tokens.get("input") or 0) + (tokens.get("output") or 0)))
    return out


def _sum_split_series(buckets: Any) -> List[Dict[str, Any]]:
    """Aggregate `/llm-requests/stats?split_by=operation|model` bucket series across the period."""
    agg: Dict[str, Dict[str, int]] = {}
    for bucket in (buckets if isinstance(buckets, list) else []):
        if not isinstance(bucket, dict):
            continue
        series = bucket.get("series")
        if not isinstance(series, dict):
            continue
        for key, item in series.items():
            if not isinstance(item, dict):
                continue
            label = str(key or "unknown")
            slot = agg.setdefault(label, {"key": label, "calls": 0, "tokens": 0, "errors": 0, "duration_ms": 0})
            slot["calls"] += int(item.get("calls") or 0)
            slot["tokens"] += int(item.get("tokens") or 0)
            slot["errors"] += int(item.get("errors") or 0)
            slot["duration_ms"] += int(item.get("duration_ms") or 0)
    rows = list(agg.values())
    total_calls = sum(r["calls"] for r in rows) or 1
    total_tokens = sum(r["tokens"] for r in rows) or 1
    for r in rows:
        r["call_share_pct"] = round(100.0 * r["calls"] / total_calls, 1)
        r["token_share_pct"] = round(100.0 * r["tokens"] / total_tokens, 1) if sum(x["tokens"] for x in rows) > 0 else 0.0
        r["avg_duration_ms"] = int(round(r["duration_ms"] / r["calls"])) if r["calls"] > 0 else 0
    rows.sort(key=lambda r: (r["tokens"], r["calls"], r["duration_ms"]), reverse=True)
    return rows


def _usage_backend(period: str) -> Dict[str, Any]:
    hcfg = _read_json(_hs_config_path())
    settings = _settings()
    base = _daemon_url(hcfg, settings).rstrip("/")
    running = _probe_hindsight(base)["healthy"]
    desired = _map_to_hindsight(_selection(settings))
    capabilities = {
        "cache_mode": _cache_mode_resolved(desired),
        "cache_affinity": str(settings.get("llm_cache_affinity") or "auto"),
        "llm_max_concurrent": settings.get("llm_max_concurrent"),
        "retain_llm_max_concurrent": settings.get("retain_llm_max_concurrent"),
        "reflect_llm_max_concurrent": settings.get("reflect_llm_max_concurrent"),
        "consolidation_llm_max_concurrent": settings.get("consolidation_llm_max_concurrent"),
        "mental_model_refresh_llm_max_concurrent": settings.get("mental_model_refresh_llm_max_concurrent"),
        "llm_timeout_seconds": settings.get("llm_timeout_seconds"),
        "llm_trace_retention_days": settings.get("llm_trace_retention_days"),
        "llm_strict_schema": settings.get("llm_strict_schema"),
        "recency_alpha": settings.get("recency_alpha") if settings.get("recency_alpha") is not None else 0.2,
        "recency_decay_function": settings.get("recency_decay_function") or "linear",
        "recency_decay_halflife_days": settings.get("recency_decay_halflife_days") if settings.get("recency_decay_halflife_days") is not None else 90.0,
        "recency_decay_linear_window_days": settings.get("recency_decay_linear_window_days") if settings.get("recency_decay_linear_window_days") is not None else 365.0,
        "retain_chunk_context_tokens": settings.get("retain_chunk_context_tokens") if settings.get("retain_chunk_context_tokens") is not None else 0,
        "kb_enable_reranking": False if settings.get("kb_enable_reranking") is False else True,
        "embedding": {
            "provider": settings.get("embedding_provider") or "local",
            "model": settings.get("embedding_model") or "BAAI/bge-small-en-v1.5",
        },
        "reranker": {
            "enabled": True if settings.get("enable_reranking") is None else bool(settings["enable_reranking"]),
            "provider": settings.get("reranker_provider") or "local",
            "model": settings.get("reranker_model") or "hindsight-ai/hs-rerank-1",
        },
        "decision": {
            "provider": settings.get("decision_provider") or "none",
            "model": settings.get("decision_model") or (
                "hs-decide-1-flash" if settings.get("decision_provider") in ("hindsight", "local", "ollama", "lmstudio") else None
            ),
            "base_url": settings.get("decision_base_url"),
        },
        "query_analyzer": settings.get("query_analyzer") or "text2date",
        "recall_prefer_observations": bool(settings.get("recall_prefer_observations")),
    }
    if not running:
        return {"ok": False, "running": False, "error": "Daemon is not reachable.", "capabilities": capabilities}
    bank_id = str(hcfg.get("bank_id") or "hermes")
    quoted_bank = urllib.parse.quote(bank_id, safe="")
    stats = {}
    for call_type in _CALL_TYPES:
        url = (f"{base}/v1/default/banks/{quoted_bank}/llm-requests/stats"
               f"?period={urllib.parse.quote(period)}&call_type={call_type}")
        code, data = _hs_json(url, timeout=20.0)
        stats[call_type] = _sum_buckets(data.get("buckets")) if code == 200 and isinstance(data, dict) else None
    by_operation: List[Dict[str, Any]] = []
    by_model: List[Dict[str, Any]] = []
    op_url = f"{base}/v1/default/banks/{quoted_bank}/llm-requests/stats?period={urllib.parse.quote(period)}&split_by=operation"
    code_op, data_op = _hs_json(op_url, timeout=20.0)
    if code_op == 200 and isinstance(data_op, dict):
        by_operation = _sum_split_series(data_op.get("buckets"))
    mod_url = f"{base}/v1/default/banks/{quoted_bank}/llm-requests/stats?period={urllib.parse.quote(period)}&split_by=model"
    code_mod, data_mod = _hs_json(mod_url, timeout=20.0)
    if code_mod == 200 and isinstance(data_mod, dict):
        by_model = _sum_split_series(data_mod.get("buckets"))
    return {
        "ok": True,
        "running": True,
        "period": period,
        "bank": bank_id,
        "stats": stats,
        "by_operation": by_operation,
        "by_model": by_model,
        "capabilities": capabilities,
    }


@router.api_route("/usage", methods=["GET"])
def usage(period: str = Query("1d")) -> Dict[str, Any]:
    if period not in _USAGE_PERIODS:
        return {"ok": False, "error": "period must be one of " + ", ".join(_USAGE_PERIODS)}
    return _usage_backend(period)


def _preview(value: Any, limit: int = 280) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except Exception:
        return ""


def _traces_backend(limit: int = 30, status_filter: Optional[str] = None, call_type: Optional[str] = None,
                    operation: Optional[str] = None, provider: Optional[str] = None,
                    trace_id: Optional[str] = None, document_id: Optional[str] = None,
                    operation_id: Optional[str] = None, group: bool = False) -> Dict[str, Any]:
    hcfg = _read_json(_hs_config_path())
    settings = _settings()
    base = _daemon_url(hcfg, settings).rstrip("/")
    if not _probe_hindsight(base)["healthy"]:
        return {"ok": False, "error": "Daemon is not reachable."}
    bank_id = str(hcfg.get("bank_id") or "hermes")
    params = {"limit": str(int(limit))}
    if status_filter:
        params["status"] = status_filter
    if call_type:
        params["call_type"] = call_type
    if operation:
        params["operation"] = operation
    if provider:
        params["provider"] = provider
    if trace_id:
        params["trace_id"] = trace_id
    if document_id:
        params["document_id"] = document_id
    if operation_id:
        params["operation_id"] = operation_id
    if group:
        params["group"] = "true"
    query = urllib.parse.urlencode(params)
    url = f"{base}/v1/default/banks/{urllib.parse.quote(bank_id, safe='')}/llm-requests?{query}"
    code, data = _hs_json(url, timeout=25.0)
    if code != 200 or not isinstance(data, dict):
        return {"ok": False, "error": f"hindsight returned {code}: {_safe(json.dumps(data, default=str)[:200])}"}
    keep = ("id", "trace_id", "span_id", "parent_span_id", "started_at", "ended_at", "duration_ms",
            "operation", "scope", "status", "provider", "model",
            "input_tokens", "output_tokens", "cached_tokens", "thoughts_tokens", "total_tokens")
    items = []
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        row = {k: raw.get(k) for k in keep}
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        llm_info = raw.get("llm_info") if isinstance(raw.get("llm_info"), dict) else {}
        row["document_id"] = raw.get("document_id") or meta.get("document_id") or llm_info.get("document_id")
        row["operation_id"] = raw.get("operation_id") or meta.get("operation_id") or llm_info.get("operation_id")
        row["memory_id"] = raw.get("memory_id") or meta.get("memory_id")
        row["input_count"] = llm_info.get("input_count")
        err = raw.get("error")
        row["error_message"] = (err.get("message") if isinstance(err, dict) else err) or None
        row["input_preview"] = _preview(raw.get("input")) if raw.get("input") is not None else None
        row["output_preview"] = _preview(raw.get("output")) if raw.get("output") is not None else None
        items.append(row)
    return {"ok": True, "bank": bank_id, "total": data.get("total"), "items": items}


@router.api_route("/traces", methods=["GET"])
def traces(limit: int = Query(30, ge=1, le=200), status: Optional[str] = Query(None),
           call_type: Optional[str] = Query(None), operation: Optional[str] = Query(None),
           provider: Optional[str] = Query(None), trace_id: Optional[str] = Query(None),
           document_id: Optional[str] = Query(None), operation_id: Optional[str] = Query(None),
           group: bool = Query(False)) -> Dict[str, Any]:
    return _traces_backend(
        limit=limit,
        status_filter=status,
        call_type=call_type,
        operation=operation,
        provider=provider,
        trace_id=trace_id,
        document_id=document_id,
        operation_id=operation_id,
        group=group,
    )


@router.api_route("/ui/start", methods=["GET", "POST"])
def ui_start() -> Dict[str, Any]:
    ensured = _ensure(wake=True)
    if not ensured.get("ok") and not ensured.get("busy"):
        return ensured
    return _start_ui(_read_json(_hs_config_path()), _settings())


@router.api_route("/ui/stop", methods=["GET", "POST"])
def ui_stop() -> Dict[str, Any]:
    return _stop_ui(_read_json(_hs_config_path()), _settings())


def _extract_declared_models(raw_models: Any) -> List[str]:
    if isinstance(raw_models, dict):
        return [str(k).strip() for k in raw_models.keys() if str(k).strip()]
    if isinstance(raw_models, list):
        out: List[str] = []
        for item in raw_models:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict) and item.get("id"):
                out.append(str(item["id"]).strip())
        return out
    return []


def _probe_openai_models(base_url: str, key_env: Optional[str] = None,
                         extra_headers: Optional[Dict[str, str]] = None,
                         timeout: float = 2.0) -> Tuple[bool, List[str]]:
    base = _v1(base_url)
    if not base:
        return False, []
    parsed = urllib.parse.urlparse(base)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if host in LOCAL_HOSTS and not _port_open(port, "127.0.0.1", timeout=0.35):
        return False, []
    headers: Dict[str, str] = {}
    if isinstance(extra_headers, dict):
        for hk, hv in extra_headers.items():
            if hk and hv is not None:
                headers[str(hk)] = str(hv)
    resolved_env = key_env or _key_env_for("", base)
    if resolved_env:
        token = _env(str(resolved_env))
        if token:
            headers.setdefault("Authorization", f"Bearer {token}")
    code, body = _http(f"{base}/models", timeout=timeout, headers=headers)
    if code == 200 and isinstance(body, dict):
        raw_list = body.get("data") if isinstance(body.get("data"), list) else (
            body.get("models") if isinstance(body.get("models"), list) else []
        )
        found: List[str] = []
        for item in raw_list:
            if isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or "").strip()
                if mid:
                    found.append(mid)
            elif isinstance(item, str) and item.strip():
                found.append(item.strip())
        return True, found
    return False, []


def _sync_discovered_models_to_hermes(provider_key: str, live_models: List[str]) -> bool:
    """Persist newly discovered live models into config.yaml's providers.<provider_key>.models map
    when discover_models is enabled, so Hermes's own picker and static fallback stay up to date."""
    if not live_models:
        return False
    cfg_path = _hermes_home() / "config.yaml"
    try:
        from hermes_yaml import dump as yaml_dump, safe_load as yaml_load  # type: ignore
    except ImportError:
        try:
            from yaml import safe_dump as yaml_dump, safe_load as yaml_load  # type: ignore
        except ImportError:
            return False
    try:
        data = yaml_load(cfg_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            return False
        providers = data.get("providers")
        if not isinstance(providers, dict):
            return False
        entry = providers.get(provider_key)
        if not isinstance(entry, dict) or not entry.get("discover_models", True):
            return False
        models_map = entry.get("models")
        if not isinstance(models_map, dict):
            models_map = {}
        changed = False
        for mid in live_models:
            clean = str(mid or "").strip()
            if clean and clean not in models_map:
                models_map[clean] = {}
                changed = True
        if not changed:
            return False
        entry["models"] = models_map
        tmp = cfg_path.with_suffix(".yaml.tmp")
        rendered = yaml_dump(data, sort_keys=False, allow_unicode=True)
        if isinstance(rendered, bytes):
            rendered = rendered.decode("utf-8")
        tmp.write_text(rendered, encoding="utf-8")
        os.replace(tmp, cfg_path)
        return True
    except Exception:
        return False


@router.api_route("/models", methods=["GET", "POST"])
def models(
    preset: Optional[str] = Query(None),
    base_url: Optional[str] = Query(None),
    sync_config: bool = Query(True),
) -> Dict[str, Any]:
    cfg = _hermes_config()
    groups: Dict[str, List[str]] = {
        "ollama": [],
        "unsloth": [],
        "lmstudio": [],
        "litellm": [],
        "custom": [],
    }
    live_counts: Dict[str, int] = {}
    reachable: Dict[str, bool] = {}

    def add_models(group: str, items: Iterable[str], *, prefer_front: bool = False) -> None:
        bucket = groups.setdefault(group, [])
        cleaned = [str(m).strip() for m in items if str(m or "").strip()]
        if prefer_front:
            existing = [m for m in bucket if m not in cleaned]
            groups[group] = cleaned + existing
        else:
            for m in cleaned:
                if m not in bucket:
                    bucket.append(m)

    def target_for_entry(name: str, url: str) -> str:
        low = name.lower()
        if low in {"ollama", "unsloth", "lmstudio", "litellm"}:
            return low
        if ":11434" in url:
            return "ollama"
        if ":8888" in url:
            return "unsloth"
        if ":1234" in url:
            return "lmstudio"
        if ":4000" in url:
            return "litellm"
        return "custom"

    # 1. Declared models from config.yaml (providers + custom_providers)
    providers_map = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
    provider_endpoints: List[Tuple[str, str, Optional[str], Optional[Dict[str, str]]]] = []
    for pname, entry in providers_map.items():
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("base_url") or entry.get("url") or "").strip()
        target = target_for_entry(str(pname), url)
        declared = _extract_declared_models(entry.get("models"))
        if entry.get("model"):
            declared.insert(0, str(entry.get("model")))
        add_models(target, declared)
        if url:
            provider_endpoints.append((
                target,
                url,
                _entry_key_env(entry),
                entry.get("extra_headers") if isinstance(entry.get("extra_headers"), dict) else None,
            ))

    for entry in cfg.get("custom_providers") or []:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("base_url") or "").strip()
        target = target_for_entry(str(entry.get("name") or ""), url)
        declared = _extract_declared_models(entry.get("models"))
        if entry.get("model"):
            declared.insert(0, str(entry.get("model")))
        add_models(target, declared)
        if url:
            provider_endpoints.append((
                target,
                url,
                _entry_key_env(entry),
                entry.get("extra_headers") if isinstance(entry.get("extra_headers"), dict) else None,
            ))

    # 2. Hermes provider_models_cache.json fallback (only for ollama/unsloth/lmstudio/litellm or custom:http... endpoints)
    pm_cache = _read_json(_hermes_home() / "provider_models_cache.json")
    for ckey, cval in pm_cache.items():
        if not isinstance(cval, dict):
            continue
        ckey_str = str(ckey)
        low_key = ckey_str.lower()
        if not (
            low_key in {"ollama", "unsloth", "lmstudio", "litellm"}
            or low_key.startswith("custom:http")
            or ":11434" in low_key
            or ":8888" in low_key
            or ":1234" in low_key
            or ":4000" in low_key
        ):
            continue
        cached_list = cval.get("models") if isinstance(cval.get("models"), list) else []
        if not cached_list:
            continue
        target = target_for_entry(ckey_str, ckey_str)
        add_models(target, [str(m) for m in cached_list if m])

    # 3. Ensure default local endpoints are always probed even if not in config.yaml
    unsloth_entry = providers_map.get("unsloth") if isinstance(providers_map.get("unsloth"), dict) else {}
    unsloth_url = str(unsloth_entry.get("base_url") or "http://127.0.0.1:8888/v1")
    unsloth_key_env = _entry_key_env(unsloth_entry) or "HERMES_CUSTOM_UNSLOTH_API_KEY"
    default_probes: List[Tuple[str, str, Optional[str], Optional[Dict[str, str]]]] = [
        ("unsloth", unsloth_url, unsloth_key_env, None),
        ("lmstudio", "http://127.0.0.1:1234/v1", None, None),
        ("litellm", "http://127.0.0.1:4000/v1", None, None),
    ]
    if base_url and str(base_url).strip():
        target = str(preset or "").strip().lower()
        if target not in groups:
            target = target_for_entry(target, str(base_url))
        default_probes.insert(0, (target, str(base_url).strip(), _key_env_for(target, str(base_url)), None))

    seen_probes = set()
    synced_to_config = False
    for target, url, kenv, hdrs in [*default_probes, *provider_endpoints]:
        norm = (target, _v1(url))
        if not norm[1] or norm in seen_probes:
            continue
        seen_probes.add(norm)
        if target == "ollama" and ":11434" in url:
            continue
        ok, live_ids = _probe_openai_models(url, key_env=kenv, extra_headers=hdrs, timeout=2.5)
        if ok:
            reachable[target] = True
            live_counts[target] = live_counts.get(target, 0) + len(live_ids)
            add_models(target, live_ids, prefer_front=True)
            if sync_config and target == "unsloth" and live_ids:
                synced_to_config = _sync_discovered_models_to_hermes("unsloth", live_ids) or synced_to_config

    # 4. Native Ollama /api/tags + optional custom Ollama base_url
    ollama_urls = ["http://127.0.0.1:11434"]
    if preset == "ollama" and base_url and str(base_url).strip():
        custom_ollama = str(base_url).strip().rstrip("/")
        if custom_ollama.endswith("/v1"):
            custom_ollama = custom_ollama[:-3].rstrip("/")
        if custom_ollama and custom_ollama not in ollama_urls:
            ollama_urls.insert(0, custom_ollama)
    for o_url in ollama_urls:
        parsed_o = urllib.parse.urlparse(o_url)
        o_host = parsed_o.hostname or "127.0.0.1"
        o_port = parsed_o.port or 11434
        if o_host in LOCAL_HOSTS and not _port_open(o_port, "127.0.0.1", timeout=0.35):
            continue
        code, tags = _http(f"{o_url}/api/tags", timeout=2.0)
        if code == 200 and isinstance(tags, dict):
            o_live = [str(m.get("name")) for m in (tags.get("models") or []) if isinstance(m, dict) and m.get("name")]
            reachable["ollama"] = True
            live_counts["ollama"] = live_counts.get("ollama", 0) + len(o_live)
            add_models("ollama", o_live, prefer_front=True)

    # Deduplicate while keeping live-discovered models at the top of each group
    final_groups: Dict[str, List[str]] = {}
    for k, v in groups.items():
        deduped: List[str] = []
        for item in v:
            if item and item not in deduped:
                deduped.append(item)
        final_groups[k] = deduped

    return {
        "ok": True,
        "groups": final_groups,
        "live_counts": live_counts,
        "reachable": reachable,
        "synced_to_config": synced_to_config,
        "refreshed_at": int(time.time()),
        "hermes": {**_hermes_model(), "key_env": None},
    }


_BEDROCK_TIERS = ("flex", "priority", "reserved")


def _desired_for(preset: str, model: Optional[str], base_url: Optional[str]) -> Optional[Dict[str, Any]]:
    """Desired hindsight mapping for a preset combo WITHOUT touching settings (for /model/smoke)."""
    settings = dict(_settings())
    if preset != "hermes":
        if not (model or "").strip():
            return None
        settings["follow_hermes_model"] = False
        settings["override"] = {"preset": preset, "model": model.strip(), "base_url": (base_url or "").strip()}
    return _map_to_hindsight(_selection(settings))


@router.api_route("/model/smoke", methods=["GET", "POST"])
def model_smoke(
    preset: str = Query("hermes"),
    model: Optional[str] = Query(None),
    base_url: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """Live provider check for the Model card: one tiny completion against the mapped endpoint."""
    desired = _desired_for(preset, model, base_url)
    if desired is None:
        return {"ok": False, "error": "Model is required for a manual preset."}
    result = _smoke_test_llm(_read_json(_hs_config_path()), desired)
    result["preset"] = preset
    return result


@router.api_route("/model/apply", methods=["GET", "POST"])
def model_apply(
    preset: str = Query("hermes"),
    model: Optional[str] = Query(None),
    base_url: Optional[str] = Query(None),
    bedrock_service_tier: Optional[str] = Query(None),
    vertexai_project_id: Optional[str] = Query(None),
    vertexai_region: Optional[str] = Query(None),
    vertexai_service_account_key: Optional[str] = Query(None),
) -> Dict[str, Any]:
    settings = _settings()
    if bedrock_service_tier is not None:
        tier = bedrock_service_tier.strip().lower()
        if tier and tier not in _BEDROCK_TIERS:
            return {"ok": False, "error": "bedrock_service_tier must be empty or one of " + ", ".join(_BEDROCK_TIERS)}
        settings["bedrock_service_tier"] = tier or None
    for key, value in (("vertexai_project_id", vertexai_project_id),
                       ("vertexai_region", vertexai_region),
                       ("vertexai_service_account_key", vertexai_service_account_key)):
        if value is not None:
            settings[key] = str(value).strip() or None
    if preset == "hermes":
        settings["follow_hermes_model"] = True
    else:
        if not (model or "").strip():
            return {"ok": False, "error": "Model is required for a manual preset."}
        smoke_first = _smoke_test_llm(_read_json(_hs_config_path()), _desired_for(preset, model, base_url) or {})
        # Block on rejected credentials or an unreachable endpoint only: other responses (400/404/429,
        # odd gateways behind proxies) are reported as warnings — hindsight may still work fine there.
        blocked = smoke_first.get("ok") is False and not smoke_first.get("skipped") and \
            (not smoke_first.get("status_code") or smoke_first.get("status_code") in (401, 403))
        if blocked:
            return {"ok": False, "error": f"Provider check failed ({smoke_first.get('hint') or smoke_first.get('detail')})",
                    "smoke": smoke_first}
        settings["follow_hermes_model"] = False
        settings["override"] = {"preset": preset, "model": model.strip(), "base_url": (base_url or "").strip()}
    _save_settings(settings)
    result = _ensure()
    if isinstance(result, dict) and preset != "hermes":
        # Re-check after the restart too (keys are seeded into the profile env at start; a provider
        # that worked before may have been rotated out or hit quota since the last use).
        smoke = _smoke_test_llm(_read_json(_hs_config_path()),
                                 _desired_for(preset, model, base_url) or {})
        result["smoke"] = smoke
        if result.get("ok") and not smoke.get("skipped") and smoke.get("ok") is False:
            result.setdefault("notes", []).append(f"Provider check after restart failed: {smoke.get('hint')}")
    return result


@router.api_route("/settings", methods=["GET", "POST"])
def update_settings(
    auto_start: Optional[bool] = Query(None),
    auto_configure: Optional[bool] = Query(None),
    daemon_port: Optional[int] = Query(None),
    config_mode: Optional[str] = Query(None),
    stop_with_hermes: Optional[bool] = Query(None),
    idle_shutdown_minutes: Optional[int] = Query(None, ge=0, le=10080),
    llm_trace_retention_days: Optional[int] = Query(None, ge=1, le=365),
    llm_max_concurrent: Optional[int] = Query(None, ge=1, le=256),
    llm_timeout_seconds: Optional[int] = Query(None, ge=30, le=3600),
    llm_cache_affinity: Optional[str] = Query(None),
    llm_strict_schema: Optional[str] = Query(None),
    embedding_provider: Optional[str] = Query(None),
    embedding_model: Optional[str] = Query(None),
    embedding_base_url: Optional[str] = Query(None),
    embedding_key_env: Optional[str] = Query(None),
    reranker_provider: Optional[str] = Query(None),
    reranker_model: Optional[str] = Query(None),
    enable_reranking: Optional[str] = Query(None),
    query_analyzer: Optional[str] = Query(None),
    recall_prefer_observations: Optional[bool] = Query(None),
    decision_provider: Optional[str] = Query(None),
    decision_model: Optional[str] = Query(None),
    decision_base_url: Optional[str] = Query(None),
    decision_key_env: Optional[str] = Query(None),
    log_max_mb: Optional[int] = Query(None, ge=1, le=1024),
    log_backups: Optional[int] = Query(None, ge=0, le=50),
    retain_max_completion_tokens: Optional[str] = Query(None),
    consolidation_max_tokens: Optional[str] = Query(None),
    retain_llm_max_concurrent: Optional[str] = Query(None),
    reflect_llm_max_concurrent: Optional[str] = Query(None),
    consolidation_llm_max_concurrent: Optional[str] = Query(None),
    mental_model_refresh_llm_max_concurrent: Optional[str] = Query(None),
    recency_alpha: Optional[str] = Query(None),
    recency_decay_function: Optional[str] = Query(None),
    recency_decay_halflife_days: Optional[str] = Query(None),
    recency_decay_linear_window_days: Optional[str] = Query(None),
    retain_chunk_context_tokens: Optional[str] = Query(None),
    kb_enable_reranking: Optional[bool] = Query(None),
    auth_isolation: Optional[bool] = Query(None),
) -> Dict[str, Any]:
    settings = _settings()
    restart_keys = {"llm_trace_retention_days", "llm_max_concurrent", "llm_timeout_seconds",
                    "llm_cache_affinity", "llm_strict_schema",
                    "embedding_provider", "embedding_model", "embedding_base_url", "embedding_key_env",
                    "reranker_provider", "reranker_model", "enable_reranking", "query_analyzer",
                    "recall_prefer_observations",
                    "decision_provider", "decision_model", "decision_base_url", "decision_key_env",
                    "log_max_mb", "log_backups", "retain_max_completion_tokens", "consolidation_max_tokens",
                    "retain_llm_max_concurrent", "reflect_llm_max_concurrent",
                    "consolidation_llm_max_concurrent", "mental_model_refresh_llm_max_concurrent",
                    "recency_alpha", "recency_decay_function", "recency_decay_halflife_days",
                    "recency_decay_linear_window_days", "retain_chunk_context_tokens", "kb_enable_reranking"}
    changed = []
    if llm_cache_affinity is not None and llm_cache_affinity not in _CACHE_AFFINITY_MODES:
        return {"ok": False, "error": "llm_cache_affinity must be one of " + ", ".join(_CACHE_AFFINITY_MODES)}
    if embedding_provider is not None and embedding_provider not in ("", *EMBEDDING_PROVIDERS):
        return {"ok": False, "error": "embedding_provider must be one of " + ", ".join(EMBEDDING_PROVIDERS)}
    if reranker_provider is not None and reranker_provider not in ("", *RERANKER_PROVIDERS):
        return {"ok": False, "error": "reranker_provider must be one of " + ", ".join(RERANKER_PROVIDERS)}
    if decision_provider is not None and decision_provider not in ("", *DECISION_PROVIDERS):
        return {"ok": False, "error": "decision_provider must be one of " + ", ".join(DECISION_PROVIDERS)}
    if query_analyzer is not None and query_analyzer not in ("", *QUERY_ANALYZERS):
        return {"ok": False, "error": "query_analyzer must be one of " + ", ".join(QUERY_ANALYZERS)}
    if recency_decay_function is not None and recency_decay_function not in ("", "linear", "exponential"):
        return {"ok": False, "error": "recency_decay_function must be linear or exponential."}
    enable_reranking_value: Optional[bool] = None
    if enable_reranking is not None:
        reranking_value = enable_reranking.strip().lower()
        if not reranking_value:
            enable_reranking_value = None
        elif reranking_value in ("1", "true", "t", "yes", "y", "on"):
            enable_reranking_value = True
        elif reranking_value in ("0", "false", "f", "no", "n", "off"):
            enable_reranking_value = False
        else:
            return {"ok": False, "error": "enable_reranking must be true, false, or empty for the Hindsight default."}
        if settings.get("enable_reranking") != enable_reranking_value:
            settings["enable_reranking"] = enable_reranking_value
            changed.append("enable_reranking")
    if llm_strict_schema is not None:
        strict_schema_value = llm_strict_schema.strip().lower()
        if not strict_schema_value:
            parsed_strict_schema: Optional[bool] = None
        elif strict_schema_value in ("1", "true", "t", "yes", "y", "on"):
            parsed_strict_schema = True
        elif strict_schema_value in ("0", "false", "f", "no", "n", "off"):
            parsed_strict_schema = False
        else:
            return {"ok": False, "error": "llm_strict_schema must be true, false, or empty for the provider default."}
        if settings.get("llm_strict_schema") != parsed_strict_schema:
            settings["llm_strict_schema"] = parsed_strict_schema
            changed.append("llm_strict_schema")
    nullable_str_keys = {"embedding_provider", "embedding_model", "embedding_base_url", "embedding_key_env",
                         "reranker_provider", "reranker_model", "query_analyzer",
                         "decision_provider", "decision_model", "decision_base_url", "decision_key_env",
                         "recency_decay_function"}
    for int_key, raw_val, lo, hi in (
        ("retain_max_completion_tokens", retain_max_completion_tokens, 256, 128000),
        ("consolidation_max_tokens", consolidation_max_tokens, 256, 128000),
        ("retain_llm_max_concurrent", retain_llm_max_concurrent, 1, 256),
        ("reflect_llm_max_concurrent", reflect_llm_max_concurrent, 1, 256),
        ("consolidation_llm_max_concurrent", consolidation_llm_max_concurrent, 1, 256),
        ("mental_model_refresh_llm_max_concurrent", mental_model_refresh_llm_max_concurrent, 1, 256),
        ("retain_chunk_context_tokens", retain_chunk_context_tokens, 0, 32000),
    ):
        if raw_val is not None:
            s_val = str(raw_val).strip()
            if not s_val:
                if settings.get(int_key) is not None:
                    settings[int_key] = None
                    changed.append(int_key)
            else:
                try:
                    n_val = int(s_val)
                except (TypeError, ValueError):
                    return {"ok": False, "error": f"{int_key} must be an integer between {lo} and {hi} (or empty for default)."}
                if n_val < lo or n_val > hi:
                    return {"ok": False, "error": f"{int_key} must be between {lo} and {hi}."}
                if settings.get(int_key) != n_val:
                    settings[int_key] = n_val
                    changed.append(int_key)
    for float_key, raw_val, lo, hi in (
        ("recency_alpha", recency_alpha, 0.0, 1.0),
        ("recency_decay_halflife_days", recency_decay_halflife_days, 1.0, 3650.0),
        ("recency_decay_linear_window_days", recency_decay_linear_window_days, 1.0, 3650.0),
    ):
        if raw_val is not None:
            s_val = str(raw_val).strip()
            if not s_val:
                if settings.get(float_key) is not None:
                    settings[float_key] = None
                    changed.append(float_key)
            else:
                try:
                    f_val = round(float(s_val), 4)
                except (TypeError, ValueError):
                    return {"ok": False, "error": f"{float_key} must be a number between {lo} and {hi} (or empty for default)."}
                if f_val < lo or f_val > hi:
                    return {"ok": False, "error": f"{float_key} must be between {lo} and {hi}."}
                if settings.get(float_key) != f_val:
                    settings[float_key] = f_val
                    changed.append(float_key)
    for key, value in (("auto_start", auto_start), ("auto_configure", auto_configure),
                       ("daemon_port", daemon_port), ("config_mode", config_mode),
                       ("stop_with_hermes", stop_with_hermes),
                       ("idle_shutdown_minutes", idle_shutdown_minutes),
                       ("llm_trace_retention_days", llm_trace_retention_days),
                       ("llm_max_concurrent", llm_max_concurrent),
                       ("llm_timeout_seconds", llm_timeout_seconds),
                       ("llm_cache_affinity", llm_cache_affinity),
                       ("embedding_provider", embedding_provider),
                       ("embedding_model", embedding_model),
                       ("embedding_base_url", embedding_base_url),
                       ("embedding_key_env", embedding_key_env),
                       ("reranker_provider", reranker_provider),
                       ("reranker_model", reranker_model),
                       ("query_analyzer", query_analyzer),
                       ("recall_prefer_observations", recall_prefer_observations),
                       ("decision_provider", decision_provider),
                       ("decision_model", decision_model),
                       ("decision_base_url", decision_base_url),
                       ("decision_key_env", decision_key_env),
                       ("recency_decay_function", recency_decay_function),
                       ("kb_enable_reranking", kb_enable_reranking),
                       ("log_max_mb", log_max_mb), ("log_backups", log_backups),
                       ("auth_isolation", auth_isolation)):
        if value is not None:
            norm = (value.strip() or None) if key in nullable_str_keys and isinstance(value, str) else value
            if settings.get(key) != norm:
                settings[key] = norm
                changed.append(key)
    _save_settings(settings)
    notes = []
    if restart_keys & set(changed):
        notes.append("Concurrency, timeout and log changes take effect the next time the daemon starts.")
    if "auth_isolation" in changed:
        notes.append("Auth-isolation is read at daemon start; restart to apply.")
    if "stop_with_hermes" in changed:
        notes.append("Stop-with-Hermes is read when Hermes exits, so it applies to this session too.")
    return {"ok": True, "settings": settings, "notes": notes}


@router.api_route("/failover", methods=["POST"])
def update_failover(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Configure Multi-LLM failover chain (HINDSIGHT_API_LLM_1..N_* + HINDSIGHT_API_LLM_STRATEGY)."""
    settings = _settings()
    raw_members = (body or {}).get("members")
    if raw_members is None:
        raw_members = (body or {}).get("llm_fallbacks") or []
    if not isinstance(raw_members, list):
        return {"ok": False, "error": "members must be a list of fallback LLM objects."}
    cleaned: List[Dict[str, str]] = []
    for idx, entry in enumerate(raw_members[:5], 1):
        if not isinstance(entry, dict):
            continue
        preset = str(entry.get("preset") or "").strip().lower()
        model = str(entry.get("model") or "").strip()
        base_url = str(entry.get("base_url") or "").strip()
        if not preset or preset == "none" or not model:
            continue
        desired = _map_to_hindsight(_preset_to_selection({"preset": preset, "model": model, "base_url": base_url}))
        if not desired.get("supported"):
            return {"ok": False, "error": f"Fallback #{idx}: {desired.get('reason') or 'unsupported model'}"}
        cleaned.append({"preset": preset, "model": model, "base_url": base_url})
    mode = str((body or {}).get("mode") or settings.get("llm_strategy_mode") or "failover").strip().lower()
    if mode not in {"failover", "round-robin"}:
        return {"ok": False, "error": "mode must be failover or round-robin."}
    try:
        cooldown = int((body or {}).get("cooldown_seconds") if (body or {}).get("cooldown_seconds") is not None
                       else settings.get("llm_failover_cooldown_seconds") or 30)
    except (TypeError, ValueError):
        return {"ok": False, "error": "cooldown_seconds must be an integer between 0 and 3600."}
    cooldown = max(0, min(3600, cooldown))
    settings["llm_fallbacks"] = cleaned
    settings["llm_strategy_mode"] = mode
    settings["llm_failover_cooldown_seconds"] = cooldown
    _save_settings(settings)
    summary = _llm_failover_summary(settings)
    if not _probe_hindsight(_daemon_url(_read_json(_hs_config_path()), settings))["healthy"]:
        return {"ok": True, "notes": ["Multi-LLM failover chain saved; it applies when the daemon next starts."],
                "llm_failover": summary}
    result = _ensure(force_restart=True)
    return {**result, "llm_failover": summary,
            "notes": [*(result.get("notes") or []),
                      f"Multi-LLM failover chain ({len(cleaned)} fallback{'s' if len(cleaned) != 1 else ''}, {cooldown}s cooldown) applied; daemon restarted."
                      if cleaned else "Multi-LLM failover disabled; daemon restarted."]}


@router.api_route("/reembed", methods=["POST"])
def reembed_banks(finish: bool = Query(True), batch_size: int = Query(100, ge=1, le=2000)) -> Dict[str, Any]:
    """Run `hindsight-admin reembed --all-schemas` (1.2.3+) to re-index bank memories with the configured embedding model."""
    settings = _settings()
    hcfg = _read_json(_hs_config_path())
    exe = _find_exe("hindsight-admin")
    if not exe:
        return {"ok": False, "error": f"hindsight-admin not found in isolated env {_env_dir(settings)}."}
    desired = _map_to_hindsight(_selection(settings))
    env = _llm_env(hcfg, desired)
    env.update(_daemon_env_extra(settings))
    # Pull database URL from active profile env if set
    profile = _profile(hcfg, settings)
    prof_env_file = Path.home() / ".hindsight" / "profiles" / f"{profile}.env"
    if prof_env_file.is_file():
        for line in prof_env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == "HINDSIGHT_API_DATABASE_URL" and v.strip():
                    env.setdefault("HINDSIGHT_API_DATABASE_URL", v.strip())
    args = [exe, "reembed", "--all-schemas", "--batch-size", str(int(batch_size))]
    if finish:
        args.append("--finish")
    code, out, err = _run(args, 1800, env)
    output = _safe((out + "\n" + err).strip())
    if code != 0:
        return {"ok": False, "error": f"hindsight-admin reembed exited with {code}.", "output": output}
    return {
        "ok": True,
        "notes": ["Re-embedded memory banks with the configured embedding model." + (
            " Restart the daemon to drop any cached query vectors." if finish else " Shadow index populated; run with finish=true to cut over."
        )],
        "output": output,
    }


@router.api_route("/tasks", methods=["POST"])
def update_tasks(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """body: {task: {"mode": "follow"} | {"mode": "pinned", "preset", "model", "base_url"}}; restarts."""
    settings = _settings()
    tasks = dict(settings.get("task_llms") or {})
    for task, entry in (body or {}).items():
        if task not in TASK_LLMS or not isinstance(entry, dict):
            return {"ok": False, "error": f"unknown task {task}"}
        if entry.get("mode") == "pinned":
            pinned = {"mode": "pinned", "preset": str(entry.get("preset") or "custom"),
                      "model": str(entry.get("model") or "").strip(),
                      "base_url": str(entry.get("base_url") or "").strip()}
            desired = _map_to_hindsight(_preset_to_selection(pinned))
            if not desired.get("supported"):
                return {"ok": False, "error": f"{task}: {desired.get('reason') or 'unsupported model'}"}
            tasks[task] = pinned
        else:
            tasks.pop(task, None)  # follow is the default; no entry needed
    settings["task_llms"] = tasks
    _save_settings(settings)
    # Restart only a running daemon: force_restart would also lift a manual Stop.
    if not _probe_hindsight(_daemon_url(_read_json(_hs_config_path()), settings))["healthy"]:
        return {"ok": True, "notes": ["Per-task memory models saved; they apply when the daemon next starts."],
                "task_llms": _task_llm_summary(_read_json(_hs_config_path()), settings)}
    result = _ensure(force_restart=True)
    return {**result, "task_llms": _task_llm_summary(_read_json(_hs_config_path()), settings),
            "notes": [*(result.get("notes") or []), "Per-task memory models saved; daemon restarted."]}


@router.api_route("/bank", methods=["GET"])
def bank_settings(bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _bank_settings(bank)


@router.api_route("/bank", methods=["POST"])
def bank_update(body: Dict[str, Any] = Body(...), bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _update_bank(bank, body)


@router.api_route("/bank/dry-run", methods=["POST"])
def bank_dry_run(body: Dict[str, Any] = Body(default={}), bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _dry_run_extract(bank, body)


@router.api_route("/bank/directives/{action}", methods=["POST"])
def bank_directive(action: str, body: Dict[str, Any] = Body(default={}), bank: Optional[str] = Query(None),
                   id: Optional[str] = Query(None)) -> Dict[str, Any]:
    return _directive(bank, action, id, body)


@router.api_route("/logs", methods=["GET"])
def logs(source: str = Query("daemon"), lines: int = Query(200)) -> Dict[str, Any]:
    return _logs(source, lines)


@router.api_route("/versions", methods=["GET"])
def versions() -> Dict[str, Any]:
    return _versions()


@router.api_route("/versions/diff", methods=["GET"])
def versions_diff(snapshot: str = Query(...)) -> Dict[str, Any]:
    return _snapshot_diff(snapshot)


@router.api_route("/versions/{action}", methods=["POST"])
def versions_action(action: str, version: Optional[str] = Query(None),
                    snapshot: Optional[str] = Query(None),
                    install_profile: Optional[str] = Query(None)) -> Dict[str, Any]:
    if action == "upgrade":
        return _upgrade(version, install_profile=install_profile)
    if action == "rollback":
        return _rollback(snapshot or "")
    if action == "prune-cache":
        return _prune_cache()
    return {"ok": False, "error": f"unknown action {action}"}


@router.api_route("/env", methods=["GET", "POST"])
def env_config(
    path: Optional[str] = Query(None),
    reset: bool = Query(False),
    packages: Optional[str] = Query(None),
    python_version: Optional[str] = Query(None),
) -> Dict[str, Any]:
    settings = _settings()
    if reset:
        settings["hindsight_env"] = None
    elif path and path.strip():
        settings["hindsight_env"] = path.strip().strip('"')
    if packages and packages.strip():
        settings["packages"] = [p for p in re.split(r"[,\s]+", packages.strip()) if p]
    if python_version and python_version.strip():
        settings["python_version"] = python_version.strip()
    info = _env_info(settings)
    if info["is_hermes_env"] and not settings.get("allow_hermes_venv"):
        return {"ok": False, "error": "That path is the Hermes environment. Choose a separate env.", "env": info}
    _save_settings(settings)
    _state["deps_at"] = 0.0
    notes = [f"Hindsight environment: {info['path']}" + ("" if info["exists"] else " (not created yet)")]
    if info["exists"]:
        notes.append("Restart the daemon to run it from this environment.")
    return {"ok": True, "env": info, "notes": notes, "settings": settings}


@router.api_route("/env/create", methods=["GET", "POST"])
def env_create() -> Dict[str, Any]:
    with _lock:
        return _create_env(_settings())


@router.api_route("/deps/repair", methods=["GET", "POST"])
def deps_repair() -> Dict[str, Any]:
    """Backwards-compatible alias: only ever touches the isolated env."""
    return env_create()


# Composer memory actions: right-click a selection in a Hermes chat composer and
# either remember it (queue a background retain) or search Hindsight for it.
# The desktop half calls these through its scoped plugin REST namespace.

COMPOSER_MAX_CHARS = 2000
RECALL_LIMIT_MAX = 10


def _memory_target(bank: Optional[str]) -> Tuple[Optional[str], str, str]:
    """(error, bank_id, bank API base) for composer retain/recall/status."""
    hcfg = _read_json(_hs_config_path())
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    if not _ID_RE.match(bank_id):
        return f"Invalid bank id: {bank_id!r}", bank_id, ""
    base = _daemon_url(hcfg, _settings()).rstrip("/")
    health_code, _ = _hs_json(f"{base}/health", timeout=3.0)
    if health_code != 200:
        return "Hindsight daemon is not running; start it from the Hindsight page first.", bank_id, ""
    return None, bank_id, f"{base}/v1/default/banks/{urllib.parse.quote(bank_id, safe='')}"


@router.api_route("/memory/status", methods=["GET"])
def memory_status(bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    """Lightweight daemon + bank summary for the composer status chip."""
    hcfg = _read_json(_hs_config_path())
    bank_id = bank or str(hcfg.get("bank_id") or "hermes")
    base = _daemon_url(hcfg, _settings()).rstrip("/")
    health_code, _ = _hs_json(f"{base}/health", timeout=2.0)
    running = health_code == 200
    data: Dict[str, Any] = {"ok": True, "running": running, "bank_id": bank_id, "url": base}
    if running and _ID_RE.match(bank_id):
        code, stats = _hs_json(f"{base}/v1/default/banks/{urllib.parse.quote(bank_id, safe='')}/stats", timeout=4.0)
        if code == 200 and isinstance(stats, dict):
            data["memories"] = int(stats.get("total_nodes") or 0)
            data["documents"] = int(stats.get("total_documents") or 0)
            data["pending_operations"] = int(stats.get("pending_operations") or 0)
            data["last_memory_write_at"] = stats.get("last_memory_write_at")
        elif code == 404:
            data["memories"] = 0
            data["documents"] = 0
    return data


@router.api_route("/memory/retain", methods=["POST"])
def memory_retain(body: Dict[str, Any] = Body(...), bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    """Queue a composer selection as a background Hindsight retain."""
    content = str((body or {}).get("content") or "").strip()
    if not content:
        return {"ok": False, "error": "Nothing selected to remember."}
    if len(content) > COMPOSER_MAX_CHARS:
        content = content[:COMPOSER_MAX_CHARS]
    context = str((body or {}).get("context") or "Saved from Hermes composer").strip()[:200]
    error, bank_id, api = _memory_target(bank)
    if error:
        return {"ok": False, "error": error}
    payload = {"items": [{"content": content, "context": context,
                          "metadata": {"source": "hermes-desktop-composer"}}],
               "async": True}
    code, result = _hs_send(f"{api}/memories", "POST", payload, timeout=30.0)
    if not 200 <= code < 300:
        return {"ok": False, "error": _hs_error(code, result)}
    result = result if isinstance(result, dict) else {}
    operation_ids = result.get("operation_ids") or []
    operation_id = result.get("operation_id") or (operation_ids[0] if operation_ids else None)
    _state.pop("insights", None)
    return {"ok": True, "bank_id": bank_id, "queued": True, "operation_id": operation_id,
            "items_count": int(result.get("items_count") or 1)}


@router.api_route("/memory/recall", methods=["POST"])
def memory_recall(body: Dict[str, Any] = Body(...), bank: Optional[str] = Query(None)) -> Dict[str, Any]:
    """Search Hindsight for a composer selection and return the top compact hits + 1.3.2 mental models."""
    query = str((body or {}).get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "Select some text to search Hindsight."}
    if len(query) > COMPOSER_MAX_CHARS:
        query = query[:COMPOSER_MAX_CHARS]
    try:
        limit = max(1, min(int((body or {}).get("limit") or 4), RECALL_LIMIT_MAX))
    except (TypeError, ValueError):
        limit = 4
    include_mental_models = (body or {}).get("include_mental_models")
    if include_mental_models is None:
        include_mental_models = True
    else:
        include_mental_models = bool(include_mental_models)
    error, bank_id, api = _memory_target(bank)
    if error:
        return {"ok": False, "error": error}
    code, result = _hs_send(f"{api}/memories/recall", "POST",
                            {"query": query, "budget": "low", "max_tokens": 1024}, timeout=90.0)
    if code == 404:
        code, result = _hs_send(f"{api}/recall", "POST",
                                {"query": query, "budget": "low", "max_tokens": 1024}, timeout=90.0)
    if not 200 <= code < 300:
        return {"ok": False, "error": _hs_error(code, result)}
    raw = result.get("results") if isinstance(result, dict) else None
    results: List[Dict[str, Any]] = []
    for item in (raw or [])[:limit]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        fact_type = item.get("type") or item.get("fact_type")
        source_ids = item.get("source_fact_ids") if isinstance(item.get("source_fact_ids"), list) else []
        raw_proof = item.get("proof_count")
        proof_count: Optional[int] = None
        if raw_proof is not None:
            try:
                proof_count = int(raw_proof)
            except (TypeError, ValueError):
                proof_count = None
        elif source_ids:
            proof_count = len(source_ids)
        scores_obj = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        entities = [str(e) for e in (item.get("entities") if isinstance(item.get("entities"), list) else []) if e][:6]
        tags = [str(t) for t in (item.get("tags") if isinstance(item.get("tags"), list) else []) if t][:6]
        results.append({
            "id": item.get("id"),
            "text": text[:1200],
            "type": fact_type,
            "context": item.get("context"),
            "mentioned_at": item.get("mentioned_at") or item.get("occurred_start"),
            "proof_count": proof_count,
            "source_fact_count": len(source_ids) if source_ids else proof_count,
            "entities": entities,
            "tags": tags,
            "score": scores_obj.get("final"),
            "reranker_score": scores_obj.get("reranker"),
        })
    mental_models: List[Dict[str, Any]] = []
    if include_mental_models:
        mm_url = f"{api}/mental-models/search?q={urllib.parse.quote(query, safe='')}&limit=3"
        mm_code, mm_body = _hs_json(mm_url, timeout=15.0)
        if mm_code == 200 and isinstance(mm_body, dict):
            for mm in (mm_body.get("results") or [])[:3]:
                if not isinstance(mm, dict):
                    continue
                snippet = str(mm.get("snippet") or "").strip()
                if not snippet or snippet == "No content yet.":
                    continue
                mental_models.append({
                    "id": mm.get("id"),
                    "name": mm.get("name") or mm.get("id") or "Mental model",
                    "source_query": mm.get("source_query"),
                    "snippet": snippet[:1200],
                    "score": mm.get("score"),
                    "updated_at": mm.get("updated_at"),
                })
    return {
        "ok": True,
        "bank_id": bank_id,
        "query": query,
        "results": results,
        "count": len(results),
        "mental_models": mental_models,
        "mental_models_count": len(mental_models),
    }
