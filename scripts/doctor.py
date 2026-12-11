#!/usr/bin/env python3
"""Advisory report of workstation tools, fetched plugins, and optional dependencies."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install
import plugins


def version(command: list[str]) -> tuple[int, ...] | None:
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    match = re.search(r"\d+(?:\.\d+)+", result.stdout + result.stderr)
    return tuple(int(part) for part in match.group().split(".")) if match else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--home",
        type=Path,
        default=Path(os.environ.get("DOTFILES_HOME") or str(Path.home())),
    )
    args = parser.parse_args()
    home = args.home.expanduser().resolve()

    core_requirements = (
        ("python3", [sys.executable, "--version"], (3, 10)),
        ("vim", ["vim", "--version"], (9, 0)),
        ("tmux", ["tmux", "-V"], (3, 2)),
        ("zsh", ["zsh", "--version"], (5, 8)),
        ("git", ["git", "--version"], (2, 35)),
    )
    print("Core workstation tools (recommended minimums; git < 2.35 falls back to diff3):")
    for name, command, minimum in core_requirements:
        found = version(command)
        ok = found is not None and found >= minimum
        found_label = ".".join(map(str, found)) if found else "not installed"
        print(f"  {'OK' if ok else 'MISSING/OLD'} {name}: need {'.'.join(map(str, minimum))}+; found {found_label}")
    for name in ("ssh", "make"):
        path = shutil.which(name)
        print(f"  {'OK' if path else 'MISSING'} {name}{': ' + path if path else ''}")

    print("\nTerminal, monitoring, and secrets tools (optional):")
    for name in ("htop", "btop", "top", "ghostty", "tic", "infocmp", "openssl"):
        path = shutil.which(name)
        extra = ""
        if name == "top" and path:
            top_ver = install.detected_procps_top_version()
            if top_ver:
                extra = f" (version {'.'.join(map(str, top_ver))}; procps-ng 4.0+ enables toprc seeding)"
        print(f"  {'available' if path else 'not found'} {name}{': ' + path if path else ''}{extra}")

    print("\nVim :Format tools (PATH lookup; project-local tools also supported):")
    for name in ("goimports", "gofmt", "rustfmt", "ruff", "black", "prettier"):
        path = shutil.which(name)
        print(f"  {'available' if path else 'not found'} {name}{': ' + path if path else ''}")

    print("\nFetched Vim plugins (from plugins.json):")
    try:
        manifest = plugins.load_manifest()
        cache = plugins.plugin_cache_dir(home)
        for name, pin in manifest.items():
            source = cache / f"{name}-{pin['commit']}"
            if source.exists() and plugins.verified_plugin(source, pin["commit"]):
                print(f"  OK {name}: {pin['commit'][:12]}")
            elif source.exists() or source.is_symlink():
                print(f"  CONFLICT {name}: unexpected or modified cache at {source}")
            else:
                print(f"  not fetched {name}: run 'make plugins' to fetch {pin['commit'][:12]}")
    except (OSError, RuntimeError) as exc:
        print(f"  unable to inspect plugins.json: {exc}")

    print("\nTemplate rendering dependencies (contributors editing templates/):")
    rendering = bool(find_spec("jinja2") and find_spec("yaml"))
    print(f"  {'available' if rendering else 'not found'} Jinja2 + PyYAML")
    print("\nDoctor is advisory only and never installs packages.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
