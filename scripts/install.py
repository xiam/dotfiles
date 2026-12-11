#!/usr/bin/env python3
"""Install tracked dotfiles rootlessly and offline without replacing foreign files."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugins


ROOT = Path(__file__).resolve().parents[1]
LEGACY_PATHS = {
    ".arduino15": "config/.arduino15",
    ".config": "config/.config",
    ".config/btop": "config/.config/btop",
    ".config/ghostty": "config/.config/ghostty",
    ".config/htop": "config/.config/htop",
    ".config/vim-ai": "config/.config/vim-ai",
    ".gitconfig.modern": "config/.gitconfig.modern",
    ".vim/autoload/pathogen.vim": "config/.vim/autoload/pathogen.vim",
    ".vim/colors/tokyo-night.vim": "config/.vim/colors/tokyo-night.vim",
    ".vim/bundle/rust.vim": "config/.vim/bundle/rust.vim",
    ".vim/bundle/vim-prettier": "config/.vim/bundle/vim-prettier",
    ".vim/pack/ai/start/vim-ai": "config/.vim/pack/ai/start/vim-ai",
    ".vim/pack/ai/start/copilot.vim": "config/.vim/pack/ai/start/copilot.vim",
}
LINKS = {
    "config/.vimrc": ".vimrc",
    "config/.tmux.conf": ".tmux.conf",
    "config/.zshrc": ".zshrc",
    "config/.vim/colors/dotfiles.vim": ".vim/colors/dotfiles.vim",
    "config/.ssh/config": ".ssh/config",
    "scripts/ssh-auth-sock.py": ".local/share/dotfiles/ssh-auth-sock.py",
}
GITCONFIG_VARIANTS = ("config/.gitconfig", "config/.gitconfig.modern", "config/.gitconfig.legacy")
SEEDS = {
    "config/.config/btop/btop.conf": ".config/btop/btop.conf",
    "config/.config/btop/themes/dotfiles.theme": ".config/btop/themes/dotfiles.theme",
    "config/.config/htop/htoprc": ".config/htop/htoprc",
    "config/.config/ghostty/themes/dotfiles": ".config/ghostty/themes/dotfiles",
    "config/.config/ghostty/config": ".config/ghostty/config",
}
LINUX_SEEDS = {
    "config/.config/procps/toprc": ".config/procps/toprc",
}
PRIVATE_SEED_NAMES = {"btop.conf", "htoprc", "toprc"}
MODERN_GIT_MIN = (2, 35)
PROCPS_TOP_MIN = (4, 0)


def detected_git_version() -> tuple[int, ...] | None:
    try:
        result = subprocess.run(["git", "--version"], check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    match = re.search(r"\d+(?:\.\d+)+", result.stdout + result.stderr)
    return tuple(int(part) for part in match.group().split(".")) if match else None


def detected_procps_top_version() -> tuple[int, ...] | None:
    with tempfile.TemporaryDirectory(prefix="dotfiles-top-probe-") as probe_dir:
        env = {**os.environ, "HOME": probe_dir, "XDG_CONFIG_HOME": probe_dir}
        env.pop("TOPRC", None)
        for flag in ("-V", "-v"):
            try:
                result = subprocess.run(["top", flag], check=True, capture_output=True, text=True, env=env)
            except (OSError, subprocess.CalledProcessError):
                continue
            match = re.search(r"procps-ng\s+(\d+(?:\.\d+)+)", result.stdout + result.stderr, re.IGNORECASE)
            if match:
                return tuple(int(part) for part in match.group(1).split("."))
    return None


def active_seeds(
    *,
    platform: str | None = None,
    procps_version: tuple[int, ...] | None = None,
    probe_procps: bool = True,
) -> dict[str, str]:
    target_platform = sys.platform if platform is None else platform
    seeds = dict(SEEDS)
    if target_platform.startswith("linux"):
        version = detected_procps_top_version() if (procps_version is None and probe_procps) else procps_version
        if version is not None and version >= PROCPS_TOP_MIN:
            seeds.update(LINUX_SEEDS)
    return seeds


def repository_identity(remote: str) -> tuple[str, int | None, str] | None:
    """Compare hosted Git origins exactly, independent of SSH/HTTPS transport."""
    if not remote or any(char.isspace() for char in remote):
        return None
    if "://" not in remote:
        match = re.fullmatch(r"(?:[^/@:]+@)?([A-Za-z0-9.-]+):(.+)", remote)
        if not match:
            return None
        remote = f"ssh://{match[1]}/{match[2]}"
    try:
        parsed = urlsplit(remote)
        if parsed.scheme not in {"https", "ssh"} or not parsed.hostname or parsed.query or parsed.fragment:
            return None
        port = parsed.port
        if port == {"https": 443, "ssh": 22}[parsed.scheme]:
            port = None
        elif port is not None:
            return None
        path = parsed.path.removeprefix("/").removesuffix(".git")
        if not path or any(part in {"", ".", ".."} for part in path.split("/")) or "%" in path or "\\" in path:
            return None
        return parsed.hostname.lower(), port, path
    except ValueError:
        return None


def origin_identity(checkout: Path) -> tuple[str, int | None, str] | None:
    try:
        remote = subprocess.run(
            ["git", "-C", str(checkout), "remote", "get-url", "origin"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return repository_identity(remote)
    except (OSError, subprocess.CalledProcessError):
        return None


def tracked_dotfiles_target(target: Path, expected_relative: str | None = None) -> bool:
    """Prove a legacy link belongs to public upstream or the invoking origin."""
    resolved = target.resolve(strict=False)
    trusted_origins = {("github.com", None, "xiam/dotfiles")}
    invoking_origin = origin_identity(ROOT)
    if invoking_origin is not None:
        trusted_origins.add(invoking_origin)
    for parent in (resolved, *resolved.parents):
        if not (parent / ".git").exists() and not (parent / ".git").is_file():
            continue
        try:
            if origin_identity(parent) not in trusted_origins:
                continue
            relative = resolved.relative_to(parent)
            if expected_relative is not None and str(relative) != expected_relative:
                continue
            check = subprocess.run(
                ["git", "-C", str(parent), "ls-files", "-z", "--", str(relative)],
                capture_output=True,
            )
            if check.returncode == 0 and check.stdout:
                return True
            if expected_relative is not None and str(relative) == expected_relative:
                history = subprocess.run(
                    ["git", "-C", str(parent), "log", "-1", "--format=%H", "HEAD", "--", str(relative)],
                    capture_output=True,
                    text=True,
                )
                if history.returncode == 0 and history.stdout.strip():
                    return True
        except (OSError, ValueError, subprocess.CalledProcessError):
            continue
    return False


def has_symlink_ancestor(path: Path, home: Path, include_path: bool = False) -> bool:
    return plugins.has_symlink_ancestor(path, home, include_path=include_path)


def atomic_symlink(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f".{destination.name}.dotfiles-tmp-{os.getpid()}")
    try:
        temp.symlink_to(source)
        os.replace(temp, destination)
    finally:
        if temp.is_symlink():
            temp.unlink()


def ensure_link(
    source: Path,
    destination: Path,
    home: Path,
    *,
    accepted_relatives: tuple[str, ...] = (),
) -> str:
    if has_symlink_ancestor(destination, home):
        return "conflict"
    destination.parent.mkdir(parents=True, exist_ok=True)
    expected = source.resolve()
    if destination.is_symlink():
        current = Path(os.readlink(destination))
        if not current.is_absolute():
            current = destination.parent / current
        if current.resolve(strict=False) == expected:
            return "already-managed"
        try:
            expected_relative = str(source.resolve().relative_to(ROOT))
        except ValueError:
            expected_relative = str(Path("config/.vim/pack/dotfiles/start") / destination.name)
        candidate_relatives = (expected_relative, *accepted_relatives)
        if not any(
            current.resolve(strict=False) == (ROOT / rel).resolve(strict=False) or tracked_dotfiles_target(current, rel)
            for rel in candidate_relatives
        ):
            return "conflict"
    elif destination.exists():
        return "conflict"
    atomic_symlink(source, destination)
    return "linked"


def seed_if_absent(source: Path, destination: Path, home: Path, *, refresh: bool = False) -> str:
    if has_symlink_ancestor(destination, home):
        return "conflict"
    destination.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600 if destination.name in PRIVATE_SEED_NAMES else 0o644
    if destination.is_symlink() or destination.is_dir():
        return "conflict" if refresh else "preserved"
    if destination.exists():
        if not refresh:
            return "preserved"
        fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.dotfiles-tmp-", dir=destination.parent)
        temp_path = Path(temp_name)
        try:
            os.fchmod(fd, mode)
            with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(temp_path, destination)
        finally:
            temp_path.unlink(missing_ok=True)
        return "refreshed"
    try:
        with source.open("rb") as src, destination.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        destination.chmod(mode)
    except FileExistsError:
        return "preserved"
    return "seeded"


def remove_owned_legacy(home: Path) -> list[str]:
    removed: list[str] = []
    for relative, expected_target in LEGACY_PATHS.items():
        path = home / relative
        if has_symlink_ancestor(path, home):
            continue
        if not path.is_symlink():
            continue
        target = Path(os.readlink(path))
        if not target.is_absolute():
            target = path.parent / target
        if tracked_dotfiles_target(target, expected_target):
            path.unlink()
            removed.append(str(path))
    return removed


def prepare_ssh_directories(home: Path, source_config: Path) -> list[str]:
    conflicts: list[str] = []
    for directory in (home / ".ssh", home / ".ssh/s"):
        try:
            plugins.safe_directory(directory, home)
            if os.name != "nt":
                os.chmod(directory, 0o700)
                if (directory.stat().st_mode & 0o777) != 0o700:
                    raise RuntimeError(f"Unable to enforce 0700 permissions on SSH directory: {directory}")
        except (OSError, RuntimeError) as exc:
            conflicts.append(str(exc))
    if not conflicts and os.name != "nt" and source_config.is_file():
        try:
            if source_config.stat().st_uid == os.getuid():
                os.chmod(source_config, 0o600)
        except OSError:
            pass
    return conflicts


def install_plugins(
    home: Path,
    *,
    manifest_path: Path | None = None,
    allow_local_urls: bool = False,
) -> tuple[list[str], list[str], list[str]]:
    manifest = plugins.load_manifest(manifest_path, allow_local_urls=allow_local_urls)
    cache = plugins.plugin_cache_dir(home)
    installed: list[str] = []
    missing: list[str] = []
    conflicts: list[str] = []

    if cache.exists() or cache.is_symlink():
        try:
            plugins.safe_directory(cache, home)
        except (OSError, RuntimeError) as exc:
            return [], [], [str(exc)]

    for name, pin in manifest.items():
        commit = pin["commit"]
        source = cache / f"{name}-{commit}"
        destination = home / ".vim/pack/dotfiles/start" / name

        if source.is_symlink() or (source.exists() and not plugins.verified_plugin(source, commit)):
            conflicts.append(f"dirty or unexpected plugin cache preserved: {source}")
            continue
        if not source.exists():
            missing.append(f"{name} ({source})")
            continue

        if has_symlink_ancestor(destination, home):
            conflicts.append(str(destination))
            continue

        if destination.is_symlink():
            raw_target = Path(os.readlink(destination))
            if not raw_target.is_absolute():
                raw_target = destination.parent / raw_target
            resolved_target = raw_target.resolve(strict=False)
            if resolved_target == source.resolve():
                installed.append(str(destination))
                continue
            retarget_allowed = False
            if resolved_target.parent == cache.resolve(strict=False) and resolved_target.name.startswith(f"{name}-"):
                old_commit = resolved_target.name[len(name) + 1 :]
                if plugins.COMMIT_SHA_RE.fullmatch(old_commit) and plugins.verified_plugin(resolved_target, old_commit):
                    retarget_allowed = True
            elif tracked_dotfiles_target(raw_target, str(Path("config/.vim/pack/dotfiles/start") / name)):
                retarget_allowed = True
            if not retarget_allowed:
                conflicts.append(str(destination))
                continue
        elif destination.exists():
            conflicts.append(str(destination))
            continue

        atomic_symlink(source, destination)
        installed.append(str(destination))

    return installed, missing, conflicts


def install_terminfo(home: Path) -> tuple[str, str | None]:
    tic = shutil.which("tic")
    if not tic:
        return "skipped", "tic not found; skipped Ghostty terminfo compilation"
    source_terminfo = ROOT / "third-party/xterm-ghostty.terminfo"
    if not source_terminfo.is_file():
        return "skipped", f"missing terminfo source: {source_terminfo}"
    database = home / ".terminfo"
    try:
        plugins.safe_directory(database, home)
    except (OSError, RuntimeError) as exc:
        return "conflict", str(exc)

    with tempfile.TemporaryDirectory(prefix="dotfiles terminfo ") as temporary:
        compiled = Path(temporary)
        result = subprocess.run(
            [tic, "-x", "-o", str(compiled), str(source_terminfo)],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            return "conflict", result.stderr.strip() or "tic failed to compile xterm-ghostty terminfo"
        entries = [path for path in compiled.rglob("*") if path.is_file()]
        for entry in entries:
            destination = database / entry.relative_to(compiled)
            if has_symlink_ancestor(destination, home, include_path=True):
                return "conflict", f"terminfo entry has a foreign link; preserved: {destination}"
            if destination.exists() and not destination.is_file():
                return "conflict", f"terminfo entry conflicts with personal content: {destination}"
            if destination.is_file() and destination.read_bytes() != entry.read_bytes():
                return "conflict", f"different personal terminfo entry preserved: {destination}"
        for entry in entries:
            destination = database / entry.relative_to(compiled)
            try:
                plugins.safe_directory(destination.parent, home)
            except (OSError, RuntimeError) as exc:
                return "conflict", str(exc)
            with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent, delete=False) as output:
                pending = Path(output.name)
                output.write(entry.read_bytes())
            try:
                os.chmod(pending, 0o644)
                pending.replace(destination)
            finally:
                pending.unlink(missing_ok=True)
    return "installed", str(database)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path(os.environ.get("DOTFILES_HOME") or str(Path.home())))
    parser.add_argument("--refresh-seeded", action="store_true", help="refresh seeded app configs (htop, btop, top, ghostty)")
    parser.add_argument("--skip-plugins", action="store_true", help="skip linking fetched Vim plugins")
    parser.add_argument("--skip-terminfo", action="store_true", help="skip compiling Ghostty terminfo")
    parser.add_argument("--plugins-manifest", type=Path, default=None, help="override plugins.json path")
    parser.add_argument("--allow-local-plugin-urls", action="store_true", help="allow local fixture URLs in --plugins-manifest")
    args = parser.parse_args()
    home = args.home.expanduser().resolve()
    if sys.version_info < (3, 10):
        print("install requires Python 3.10 or newer", file=sys.stderr)
        return 2

    procps_ver = detected_procps_top_version() if sys.platform.startswith("linux") else None
    seeds = active_seeds(procps_version=procps_ver, probe_procps=False)
    git_ver = detected_git_version()
    use_modern_git = git_ver is not None and git_ver >= MODERN_GIT_MIN
    git_source_name = "config/.gitconfig.modern" if use_modern_git else "config/.gitconfig"
    required_sources = [*LINKS, git_source_name, *seeds]
    for source in required_sources:
        if not (ROOT / source).exists():
            print(f"missing generated file: {source}; run make render", file=sys.stderr)
            return 2

    try:
        plugins.ensure_home_directory(home)
    except (OSError, RuntimeError) as exc:
        print(f"conflict preserved: {exc}", file=sys.stderr)
        return 1

    removed = remove_owned_legacy(home)
    conflicts: list[str] = []

    ssh_conflicts = prepare_ssh_directories(home, ROOT / "config/.ssh/config")
    conflicts.extend(ssh_conflicts)

    for source_name, destination_name in LINKS.items():
        if destination_name == ".ssh/config" and ssh_conflicts:
            continue
        source, destination = ROOT / source_name, home / destination_name
        result = ensure_link(source, destination, home)
        if result == "conflict":
            conflicts.append(str(destination))
        else:
            print(f"{result}: {destination} -> {source}")

    git_src = ROOT / git_source_name
    git_dst = home / ".gitconfig"
    git_result = ensure_link(git_src, git_dst, home, accepted_relatives=GITCONFIG_VARIANTS)
    if git_result == "conflict":
        conflicts.append(str(git_dst))
    else:
        print(f"{git_result}: {git_dst} -> {git_src}")
        if not use_modern_git:
            git_label = ".".join(map(str, git_ver)) if git_ver else "not found"
            print(f"git {git_label} (< 2.35): linked diff3 gitconfig ({git_source_name})")

    if sys.platform.startswith("linux") and "config/.config/procps/toprc" not in seeds:
        toprc_dst = home / ".config/procps/toprc"
        toprc_src = ROOT / "config/.config/procps/toprc"
        if procps_ver is None:
            print("top non-procps/unavailable: skipped seeding .config/procps/toprc (existing file preserved)")
        else:
            top_label = ".".join(map(str, procps_ver))
            try:
                if has_symlink_ancestor(toprc_dst, home):
                    toprc_stat = None
                else:
                    try:
                        toprc_stat = os.lstat(toprc_dst)
                    except (FileNotFoundError, NotADirectoryError):
                        toprc_stat = None
                if toprc_stat is not None and stat.S_ISREG(toprc_stat.st_mode):
                    existing_bytes = toprc_dst.read_bytes()
                    if toprc_src.is_file() and existing_bytes == toprc_src.read_bytes():
                        toprc_dst.unlink()
                        print(f"removed incompatible procps-ng 4.x seed: {toprc_dst} (detected top {top_label})")
                    else:
                        text = existing_bytes.decode("utf-8", errors="ignore")
                        if "Id:k," in text:
                            print(
                                f"warning: preserved {toprc_dst} uses procps-ng 4.x format (Id:k), "
                                f"which is incompatible with top {top_label}; back up or remove it if 'top' fails to start",
                                file=sys.stderr,
                            )
                        else:
                            print(f"preserved: {toprc_dst}")
                else:
                    print(f"top {top_label} (< procps-ng 4.0): skipped seeding .config/procps/toprc")
            except OSError as exc:
                print(
                    f"warning: could not inspect or clean {toprc_dst}: {exc}; preserved untouched",
                    file=sys.stderr,
                )

    missing_plugins: list[str] = []
    if not args.skip_plugins:
        plugin_paths, missing_plugins, plugin_conflicts = install_plugins(
            home,
            manifest_path=args.plugins_manifest,
            allow_local_urls=args.allow_local_plugin_urls,
        )
        conflicts.extend(plugin_conflicts)
        for destination in plugin_paths:
            print(f"plugin link: {destination}")

    for source_name, destination_name in seeds.items():
        destination = home / destination_name
        result = seed_if_absent(ROOT / source_name, destination, home, refresh=args.refresh_seeded)
        if result == "conflict":
            conflicts.append(str(destination))
        else:
            print(f"{result}: {destination}")

    if not args.skip_terminfo:
        terminfo_status, terminfo_detail = install_terminfo(home)
        if terminfo_status == "conflict":
            conflicts.append(terminfo_detail or str(home / ".terminfo"))
        elif terminfo_status == "installed":
            print(f"terminfo: {terminfo_detail}")
        else:
            print(f"terminfo skipped: {terminfo_detail}")

    for path in removed:
        print(f"removed obsolete repository link: {path}")

    if missing_plugins:
        print("Missing fetched Vim plugins (run 'make plugins' to fetch, then rerun 'make install'):")
        for item in missing_plugins:
            print(f"  - {item}")

    for path in conflicts:
        print(f"conflict preserved: {path}", file=sys.stderr)
    if conflicts:
        print("Resolve the listed conflicts by moving the unmanaged file, then rerun make install.", file=sys.stderr)
        return 1
    print(f"Installed dotfiles into {home}. Local override files were left untouched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
