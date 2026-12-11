#!/usr/bin/env python3
"""Fetch and verify pinned Vim plugins from plugins.json using plain Git."""

from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]+$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ALLOWED_CORE_KEYS = {
    "repositoryformatversion",
    "filemode",
    "bare",
    "logallrefupdates",
    "ignorecase",
    "precomposeunicode",
    "symlinks",
}


def plugin_cache_dir(home: Path) -> Path:
    return home / ".local/share/dotfiles/plugins"


def has_symlink_ancestor(path: Path, home: Path, include_path: bool = False) -> bool:
    current = path if include_path else path.parent
    while current != home and current != current.parent:
        if current.is_symlink():
            return True
        current = current.parent
    return False


def ensure_home_directory(home: Path) -> None:
    if home.is_symlink():
        raise RuntimeError(f"Refusing a symlinked home directory: {home}")
    if home.exists():
        if not home.is_dir():
            raise RuntimeError(f"Selected home is not a directory; preserved: {home}")
        return
    home.mkdir(parents=True, exist_ok=True)


def safe_directory(path: Path, home: Path) -> None:
    ensure_home_directory(home)
    if path != home and home not in path.parents:
        raise RuntimeError(f"Directory is outside its selected home: {path}")
    if has_symlink_ancestor(path, home, include_path=True):
        raise RuntimeError(f"Refusing a symlinked directory: {path}")
    relative = path.relative_to(home)
    current = home
    for part in relative.parts:
        current = current / part
        if current.exists():
            details = current.stat()
            if not current.is_dir():
                raise RuntimeError(f"Expected directory but found non-directory; preserved: {current}")
            if os.name != "nt":
                is_shared_xdg = current in {home / ".local", home / ".local/share"}
                forbidden_bits = 0o002 if is_shared_xdg else 0o022
                if details.st_uid != os.getuid() or (details.st_mode & forbidden_bits):
                    raise RuntimeError(f"Directory has foreign ownership or write access; preserved: {current}")
        else:
            current.mkdir(mode=0o700)
            if os.name != "nt":
                os.chmod(current, 0o700)


def plugin_git_environment() -> dict[str, str]:
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TEMPLATE_DIR="",
        GIT_NO_REPLACE_OBJECTS="1",
    )
    return environment


def verified_plugin(source: Path, commit: str) -> bool:
    if not COMMIT_SHA_RE.fullmatch(commit):
        return False
    if source.is_symlink() or not source.is_dir():
        return False
    metadata = source / ".git"
    configuration = metadata / "config"
    if metadata.is_symlink() or not metadata.is_dir() or configuration.is_symlink() or not configuration.is_file():
        return False
    parsed = configparser.ConfigParser(interpolation=None)
    try:
        parsed.read_string(configuration.read_text(encoding="utf-8"))
        if parsed.sections() != ["core"] or parsed.defaults() or (set(parsed["core"]) - ALLOWED_CORE_KEYS):
            return False
        if parsed["core"].get("repositoryformatversion") != "0" or parsed["core"].get("bare") != "false":
            return False
        if any(
            value not in {"true", "false"}
            for key, value in parsed["core"].items()
            if key != "repositoryformatversion"
        ):
            return False
    except (OSError, UnicodeError, configparser.Error):
        return False

    env = plugin_git_environment()
    result = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        text=True,
        capture_output=True,
        env=env,
    )
    if result.returncode or result.stdout.strip() != commit:
        return False

    # A private index ignores cached assume-unchanged/skip-worktree flags while
    # leaving the user's index and working files untouched. Git compares the
    # working tree against the pinned commit and reports ignored extras too.
    with tempfile.TemporaryDirectory(prefix="dotfiles-plugin-index-") as temporary:
        index_env = dict(env)
        index_env["GIT_INDEX_FILE"] = str(Path(temporary) / "index")
        read_tree = subprocess.run(
            ["git", "-C", str(source), "read-tree", commit],
            text=True,
            capture_output=True,
            env=index_env,
        )
        if read_tree.returncode:
            return False
        status = subprocess.run(
            ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=all", "--ignored"],
            text=True,
            capture_output=True,
            env=index_env,
        )
        return status.returncode == 0 and not status.stdout.strip()


def load_manifest(
    manifest_path: Path | None = None,
    *,
    allow_local_urls: bool = False,
) -> dict[str, dict[str, str]]:
    path = manifest_path or (ROOT / "plugins.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError(f"Invalid plugin manifest: {path}")
    manifest: dict[str, dict[str, str]] = {}
    for name, pin in sorted(raw.items()):
        if not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name) or not isinstance(pin, dict):
            raise RuntimeError(f"Invalid plugin manifest entry: {name!r}")
        commit = pin.get("commit", "")
        url = pin.get("url", "")
        if not isinstance(commit, str) or not COMMIT_SHA_RE.fullmatch(commit):
            raise RuntimeError(f"Invalid commit SHA in plugin manifest for {name!r}")
        if not isinstance(url, str):
            raise RuntimeError(f"Invalid URL in plugin manifest for {name!r}")
        is_https_github = url.startswith("https://github.com/") and url.endswith(".git")
        is_local = allow_local_urls and (url.startswith("file://") or Path(url).is_absolute())
        if not (is_https_github or is_local):
            raise RuntimeError(f"Plugin upstream must be an HTTPS GitHub repository: {name}")
        manifest[name] = {"commit": commit, "url": url}
    return manifest


def fetch_plugins(
    home: Path,
    *,
    manifest_path: Path | None = None,
    allow_local_urls: bool = False,
) -> list[Path]:
    cache = plugin_cache_dir(home)
    safe_directory(cache, home)
    manifest = load_manifest(manifest_path, allow_local_urls=allow_local_urls)
    env = plugin_git_environment()
    fetched: list[Path] = []
    for name, pin in manifest.items():
        commit, url = pin["commit"], pin["url"]
        source = cache / f"{name}-{commit}"
        if source.is_symlink() or (source.exists() and not verified_plugin(source, commit)):
            raise RuntimeError(f"Plugin cache has unexpected content; preserved: {source}")
        if source.exists():
            print(f"cached: {name} ({commit[:12]})")
            fetched.append(source)
            continue
        with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=cache) as temporary:
            checkout = Path(temporary) / "checkout"
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, env=env)
            subprocess.run(
                ["git", "-C", str(checkout), "fetch", "--quiet", "--depth", "1", url, commit],
                check=True,
                env=env,
            )
            subprocess.run(
                ["git", "-C", str(checkout), "checkout", "--quiet", "--detach", "FETCH_HEAD"],
                check=True,
                env=env,
            )
            if not verified_plugin(checkout, commit):
                raise RuntimeError(f"Plugin revision verification failed: {name}")
            checkout.rename(source)
        print(f"fetched: {name} ({commit[:12]}) -> {source}")
        fetched.append(source)
    return fetched


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--home",
        type=Path,
        default=Path(os.environ.get("DOTFILES_HOME") or str(Path.home())),
    )
    parser.add_argument("--manifest", type=Path, default=None, help="override plugins.json path")
    parser.add_argument(
        "--allow-local-urls",
        action="store_true",
        help="allow local Git fixture paths/file:// URLs in --manifest (for testing)",
    )
    args = parser.parse_args()
    home = args.home.expanduser().resolve()
    try:
        fetch_plugins(home, manifest_path=args.manifest, allow_local_urls=args.allow_local_urls)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Plugin fetch failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
