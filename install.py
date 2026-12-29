#!/usr/bin/env python3
"""Install or remove the hindsight-daemon plugin for Hermes.

The repository is the development source of truth. This script copies the
runtime payload into a Hermes home:

    <hermes-home>/plugins/hindsight-daemon/          agent half (plugin.yaml, __init__.py, dashboard/, desktop/)
    <hermes-home>/desktop-plugins/hindsight-daemon/  desktop half (plugin.js + .hermes-package.json)

Runtime settings and memory data under <hermes-home>/plugin-data/hindsight-daemon/
and <hermes-home>/hindsight/ are never overwritten (and are kept on uninstall
unless --purge-data is passed).

Usage:
    python install.py                # install / update from this checkout
    python install.py --status       # show what is installed and whether it matches
    python install.py --uninstall    # remove installed plugin files
    python install.py --enable       # also run `hermes plugins enable hindsight-daemon`
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

REPO_ROOT = Path(__file__).resolve().parent
PLUGIN_ID = "hindsight-daemon"
PACKAGE_MARKER = ".hermes-package.json"
PAYLOAD = ("plugin.yaml", "__init__.py", "dashboard", "desktop")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store", "Thumbs.db")
TRACKED_FILES = (
    "plugin.yaml",
    "__init__.py",
    "dashboard/manifest.json",
    "dashboard/plugin_api.py",
    "dashboard/dist/index.js",
    "desktop/plugin.js",
)
VERSION_TOKEN = "__PLUGIN_VERSION__"
VERSIONED_FILES = frozenset(("dashboard/manifest.json", "desktop/plugin.js"))


def default_hermes_home() -> Path:
    """Match hermes_constants' default Hermes home for the current platform."""
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(os.path.expandvars(os.path.expanduser(env))).resolve()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "hermes"
    return Path.home() / ".hermes"


def read_version() -> str:
    text = (REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8")
    match = re.search(r"^version:\s*[\"']?([^\"'\s#]+)", text, re.MULTILINE)
    if not match:
        raise ValueError(f"Plugin version is missing from {REPO_ROOT / 'plugin.yaml'}")
    return match.group(1)


def _render_versioned_text(text: str, version: str) -> str:
    if VERSION_TOKEN not in text:
        raise ValueError(f"Version token is missing from a versioned plugin file (version {version})")
    return text.replace(VERSION_TOKEN, version)


def plugin_targets(hermes_home: Path) -> tuple[Path, Path]:
    return (
        hermes_home / "plugins" / PLUGIN_ID,
        hermes_home / "desktop-plugins" / PLUGIN_ID,
    )


def _rmtree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
    except PermissionError:
        # Git objects and some copied files can be read-only on Windows.
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    os.chmod(os.path.join(root, name), stat.S_IWRITE)
                except OSError:
                    pass
        shutil.rmtree(path)


def _mtime_ms(st: os.stat_result) -> float:
    """Node's `Stats.mtimeMs` as Hermes' desktop_plugin_halves.py computes it."""
    seconds, nanoseconds = divmod(st.st_mtime_ns, 1_000_000_000)
    return seconds * 1e3 + nanoseconds / 1e6


def _copy_entry(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, ignore=IGNORE)
    else:
        shutil.copy2(src, dst)


def _stage_and_replace(target: Path, populate: Callable[[Path], None]) -> None:
    """Build the new tree beside target, then swap it in, restoring on failure."""
    target.parent.mkdir(parents=True, exist_ok=True)
    staging_root = Path(tempfile.mkdtemp(prefix=f".{target.name}.staging-", dir=target.parent))
    staged = staging_root / target.name
    backup: Optional[Path] = None
    try:
        staged.mkdir()
        populate(staged)
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.exists():
            backup = target.with_name(f".{target.name}.backup-{os.getpid()}-{int(time.time())}")
            if backup.exists():
                _rmtree(backup)
            os.replace(target, backup)
        try:
            os.replace(staged, target)
        except BaseException:
            if backup is not None and backup.exists() and not target.exists():
                os.replace(backup, target)
            raise
        if backup is not None and backup.exists():
            _rmtree(backup)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def _populate_agent(staged: Path) -> None:
    for name in PAYLOAD:
        src = REPO_ROOT / name
        if not src.exists():
            raise FileNotFoundError(f"missing payload entry in checkout: {src}")
        _copy_entry(src, staged / name)
    version = read_version()
    for rel in VERSIONED_FILES:
        target = staged / rel
        target.write_text(
            _render_versioned_text(target.read_text(encoding="utf-8"), version),
            encoding="utf-8",
        )


def _desktop_marker(agent_target: Path) -> dict:
    desktop_source = agent_target / "desktop"
    plugin_js = desktop_source / "plugin.js"
    if not plugin_js.is_file():
        raise FileNotFoundError(f"installed desktop half is missing: {plugin_js}")
    return {
        "package": PLUGIN_ID,
        "source": str(desktop_source),
        "sourceMtimeMs": _mtime_ms(plugin_js.stat()),
        "version": read_version(),
    }


def _populate_desktop(marker: dict) -> Callable[[Path], None]:
    def populate(staged: Path) -> None:
        src = REPO_ROOT / "desktop"
        if not (src / "plugin.js").is_file():
            raise FileNotFoundError(f"missing desktop plugin in checkout: {src / 'plugin.js'}")
        shutil.copytree(src, staged, dirs_exist_ok=True, ignore=IGNORE)
        plugin_js = staged / "plugin.js"
        plugin_js.write_text(
            _render_versioned_text(plugin_js.read_text(encoding="utf-8"), read_version()),
            encoding="utf-8",
        )
        (staged / PACKAGE_MARKER).write_text(
            json.dumps(marker, indent=2) + "\n", encoding="utf-8"
        )

    return populate


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _find_hermes_cli(hermes_home: Path) -> Optional[str]:
    found = shutil.which("hermes")
    if found:
        return found
    candidates = [hermes_home / "bin" / "hermes.exe", hermes_home / "bin" / "hermes"]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _enable_plugin(hermes_home: Path) -> int:
    cli = _find_hermes_cli(hermes_home)
    if not cli:
        print("  ! Could not find the hermes CLI; enable hindsight-daemon from Hermes Settings -> Plugins")
        print("    or add it to plugins.enabled in config.yaml.")
        return 1
    env = dict(os.environ)
    env["HERMES_HOME"] = str(hermes_home)
    print(f"  enabling plugin with: {cli} plugins enable {PLUGIN_ID}")
    try:
        proc = subprocess.run(
            [cli, "plugins", "enable", PLUGIN_ID],
            env=env,
            text=True,
            capture_output=True,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"  ! Could not run hermes plugins enable: {exc}")
        return 1
    output = (proc.stdout or "") + (proc.stderr or "")
    if output.strip():
        print("\n".join(f"    {line}" for line in output.strip().splitlines()))
    if proc.returncode != 0:
        print("  ! hermes plugins enable exited with a non-zero status; enable it from Hermes Settings -> Plugins.")
    return proc.returncode


def _reload_command(cli: str, env: dict) -> Optional[list[str]]:
    """Hermes' own interpreter and bootstrap, running its plugin activation instead of its CLI."""
    proc = subprocess.run([cli, "--print-runtime-command"], env=env, text=True, capture_output=True, timeout=60)
    if proc.returncode != 0:
        return None
    command = json.loads(proc.stdout)
    bootstrap, marker, _ = command[-1].rpartition("runpy.run_module(")
    if not marker:
        return None
    code = (
        "import json; from hermes_cli.plugins_activation import activate_plugin_now; "
        f"print(json.dumps(activate_plugin_now({PLUGIN_ID!r}, in_process=False), default=str))"
    )
    return [*command[:-1], bootstrap + code]


def _restart_gateway(cli: str, env: dict) -> bool:
    """Restart the gateway. Without a terminal or --yes, Hermes refuses while chats or jobs are running."""
    print("  restarting the Hermes gateway, which serves the plugin API")
    # A file, not a pipe: the new gateway can inherit a pipe and keep it open for as long as it runs.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.run([cli, "gateway", "restart", "--detach"], env=env, stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT, timeout=300)
        if proc.returncode == 0:
            print("  restarted the Hermes gateway")
            return True
        output.seek(0)
        text = output.read().decode("utf-8", errors="replace")
    print("\n".join(f"    {line}" for line in text.encode("ascii", "replace").decode().strip().splitlines()))
    return False


def _reload_running_backend(hermes_home: Path) -> bool:
    """Make a running Hermes import the new plugin_api.py; it otherwise serves the old one until it restarts."""
    env = dict(os.environ)
    env["HERMES_HOME"] = str(hermes_home)
    problem = "no running Hermes backend answered"
    try:
        cli = _find_hermes_cli(hermes_home)
        command = _reload_command(cli, env) if cli else None
        if command is None:
            problem = "this Hermes version has no live plugin reload" if cli else "could not find the hermes CLI"
        else:
            proc = subprocess.run(command, env=env, text=True, capture_output=True, timeout=180)
            lines = (proc.stdout or "").strip().splitlines()
            if proc.returncode != 0 or not lines:
                problem = f"the reload exited with status {proc.returncode}"
            else:
                result = json.loads(lines[-1])
                activation = result.get("activation") or {}
                live = activation.get("live_now")
                if result.get("backend_error"):
                    problem = f"the backend reported: {result['backend_error']}"
                elif PLUGIN_ID in (activation.get("dashboard_api_failed") or []):
                    problem = "the new plugin_api.py did not load; the old version is still being served"
                elif live is not None:
                    remounted = PLUGIN_ID in (live.get("dashboard_apis") or [])
                    print("  reloaded the running Hermes backend" if remounted
                          else "  running Hermes backend is already up to date")
                    return True
                elif result.get("gateway_reloaded"):
                    # A gateway hosting the API itself reloads hooks only, never the mounted routes.
                    if _restart_gateway(cli, env):
                        return True
                    problem = "the gateway did not restart"
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, LookupError, AttributeError) as exc:
        problem = f"{type(exc).__name__} while asking Hermes to reload"
    print(f"  ! Backend not reloaded: {problem}.")
    print("    If Hermes is running, run `hermes gateway restart`. Closing the Desktop window does not stop the gateway.")
    return False


def cmd_install(hermes_home: Path, *, desktop: bool, dry_run: bool, enable: bool, reload: bool = True) -> int:
    agent_target, desktop_target = plugin_targets(hermes_home)
    missing = [name for name in PAYLOAD if not (REPO_ROOT / name).exists()]
    if missing:
        print(f"error: checkout is missing required payload: {', '.join(missing)}")
        return 1

    print(f"Repository : {REPO_ROOT} (v{read_version()})")
    print(f"Hermes home: {hermes_home}")
    print(f"Agent half : {agent_target}")
    if desktop:
        print(f"Desktop    : {desktop_target}")

    if dry_run:
        print("Dry run: no files changed.")
        return 0

    try:
        _stage_and_replace(agent_target, _populate_agent)
    except OSError as exc:
        print(f"error: could not install the agent half: {exc}")
        print("Close Hermes Desktop and retry if a plugin file is in use.")
        return 1
    print("  installed agent half")

    if desktop:
        marker = _desktop_marker(agent_target)
        try:
            _stage_and_replace(desktop_target, _populate_desktop(marker))
        except OSError as exc:
            print(f"error: could not publish the desktop half: {exc}")
            print("Close Hermes Desktop and retry if a plugin file is in use.")
            return 1
        print("  published desktop half (with .hermes-package.json)")

    print("Runtime data left untouched:")
    print(f"  settings: {hermes_home / 'plugin-data' / PLUGIN_ID / 'settings.json'}")
    print(f"  config  : {hermes_home / 'hindsight' / 'config.json'}")

    status = 0
    if enable:
        status = _enable_plugin(hermes_home)

    if reload:
        _reload_running_backend(hermes_home)

    print("Restart Hermes Desktop to load the updated plugin page.")
    return status


def cmd_uninstall(hermes_home: Path, *, purge_data: bool) -> int:
    agent_target, desktop_target = plugin_targets(hermes_home)
    removed_any = False
    for label, target in (("agent half", agent_target), ("desktop half", desktop_target)):
        if target.exists() or target.is_symlink():
            _rmtree(target)
            print(f"removed {label}: {target}")
            removed_any = True
        else:
            print(f"not installed ({label}): {target}")
    if purge_data:
        data_dir = hermes_home / "plugin-data" / PLUGIN_ID
        if data_dir.exists():
            _rmtree(data_dir)
            print(f"removed plugin data: {data_dir}")
        else:
            print(f"no plugin data at: {data_dir}")
    else:
        print("Kept runtime data (plugin-data/hindsight-daemon and hindsight/config.json).")
        print("The Hindsight virtualenv and pg0 database are outside the plugin folder and were not removed.")
    if not removed_any:
        print("Nothing to uninstall.")
    return 0


def cmd_status(hermes_home: Path) -> int:
    agent_target, desktop_target = plugin_targets(hermes_home)
    print(f"Repository : {REPO_ROOT} (v{read_version()})")
    print(f"Hermes home: {hermes_home}")
    print(f"Agent half : {agent_target}")
    if agent_target.is_dir():
        installed_version = "unknown"
        yaml_path = agent_target / "plugin.yaml"
        if yaml_path.is_file():
            match = re.search(r"^version:\s*[\"']?([^\"'\s#]+)", yaml_path.read_text(encoding="utf-8"), re.MULTILINE)
            if match:
                installed_version = match.group(1)
        print(f"  installed  : yes (v{installed_version})")
        mismatches = []
        for rel in TRACKED_FILES:
            repo_file = REPO_ROOT / rel
            installed_file = agent_target / rel
            if not installed_file.is_file():
                mismatches.append(f"{rel} (missing)")
            elif repo_file.is_file():
                if rel in VERSIONED_FILES:
                    expected = _render_versioned_text(
                        repo_file.read_text(encoding="utf-8"), read_version()
                    )
                    matches = expected == installed_file.read_text(encoding="utf-8")
                else:
                    matches = _sha256(repo_file) == _sha256(installed_file)
                if not matches:
                    mismatches.append(rel)
        if mismatches:
            print("  differs from checkout: " + ", ".join(mismatches))
        else:
            print("  matches checkout")
    else:
        print("  installed  : no")

    print(f"Desktop    : {desktop_target}")
    if desktop_target.is_dir():
        marker_path = desktop_target / PACKAGE_MARKER
        desktop_plugin = desktop_target / "plugin.js"
        if marker_path.is_file():
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8-sig"))
                print(f"  installed  : yes (v{marker.get('version', 'unknown')}, source={marker.get('source')})")
            except (OSError, ValueError) as exc:
                print(f"  installed  : yes (unreadable marker: {exc})")
        else:
            print("  installed  : yes (no .hermes-package.json marker)")
        if not desktop_plugin.is_file():
            print("  plugin.js   : missing")
        else:
            expected = _render_versioned_text(
                (REPO_ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8"),
                read_version(),
            )
            if expected == desktop_plugin.read_text(encoding="utf-8"):
                print("  plugin.js   : matches checkout")
            else:
                print("  plugin.js   : differs from checkout")
    else:
        print("  installed  : no")

    data_dir = hermes_home / "plugin-data" / PLUGIN_ID
    print(f"Runtime data: {'present' if data_dir.exists() else 'not created yet'} ({data_dir})")
    return 0


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install, inspect or remove the hindsight-daemon Hermes plugin from this checkout."
    )
    parser.add_argument("--hermes-home", type=Path, default=default_hermes_home(),
                        help=f"HERMES_HOME directory (default: {default_hermes_home()})")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--status", action="store_true", help="show installed state and differences from this checkout")
    action.add_argument("--uninstall", action="store_true", help="remove the plugin and desktop half from Hermes")
    parser.add_argument("--purge-data", action="store_true",
                        help="with --uninstall, also delete <hermes-home>/plugin-data/hindsight-daemon")
    parser.add_argument("--enable", action="store_true", help="after install, run `hermes plugins enable hindsight-daemon`")
    parser.add_argument("--no-desktop", action="store_true", help="skip publishing the desktop half")
    parser.add_argument("--no-reload", action="store_true",
                        help="do not reload the running Hermes backend or restart its gateway")
    parser.add_argument("--dry-run", action="store_true", help="show target paths without changing files")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    hermes_home = args.hermes_home.expanduser().resolve()
    if args.status:
        return cmd_status(hermes_home)
    if args.uninstall:
        return cmd_uninstall(hermes_home, purge_data=args.purge_data)
    return cmd_install(hermes_home, desktop=not args.no_desktop, dry_run=args.dry_run, enable=args.enable,
                       reload=not args.no_reload)


if __name__ == "__main__":
    raise SystemExit(main())
