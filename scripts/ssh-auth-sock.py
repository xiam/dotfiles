#!/usr/bin/env python3
"""Atomically maintain ~/.ssh/ssh_auth_sock for remote SSH/tmux sessions."""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path


def refresh_agent_symlink(home: Path, source: str) -> tuple[bool, str]:
    """Atomically repoint <home>/.ssh/ssh_auth_sock to a live socket via os.replace."""
    ssh_dir = home / ".ssh"
    target = ssh_dir / "ssh_auth_sock"

    if not source:
        return False, "empty SSH_AUTH_SOCK"
    try:
        source_stat = os.stat(source)
    except OSError:
        return False, f"SSH_AUTH_SOCK is not accessible: {source}"
    if not stat.S_ISSOCK(source_stat.st_mode):
        return False, f"SSH_AUTH_SOCK is not a socket: {source}"
    if os.path.abspath(source) == str(target):
        return True, str(target)

    try:
        dir_stat = os.lstat(ssh_dir)
    except FileNotFoundError:
        os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
        os.chmod(ssh_dir, 0o700)
    else:
        if (
            not stat.S_ISDIR(dir_stat.st_mode)
            or stat.S_ISLNK(dir_stat.st_mode)
            or dir_stat.st_uid != os.getuid()
            or (dir_stat.st_mode & 0o022)
        ):
            return False, f"preserving unsafe {ssh_dir}; keeping incoming SSH_AUTH_SOCK"

    try:
        target_stat = os.lstat(target)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISLNK(target_stat.st_mode):
            return False, f"preserving unmanaged {target}; keeping incoming SSH_AUTH_SOCK"

    tmp = ssh_dir / f".ssh_auth_sock.tmp.{os.getpid()}.{os.urandom(4).hex()}"
    os.symlink(source, tmp)
    try:
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True, str(target)


def refresh_tmux_session(session_id: str, home: Path) -> int:
    result = subprocess.run(
        ["tmux", "show-environment", "-t", session_id],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        return 0
    session_env: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            session_env[key] = value

    if not session_env.get("SSH_CONNECTION"):
        return 0
    source = session_env.get("SSH_AUTH_SOCK", "")
    target = str(home / ".ssh/ssh_auth_sock")
    if not source or source == target:
        return 0

    ok, detail = refresh_agent_symlink(home, source)
    if not ok:
        print(f"dotfiles: {detail}", file=sys.stderr)
        subprocess.run(
            ["tmux", "display-message", "-t", session_id, f"dotfiles: {detail}"],
            capture_output=True,
            text=True,
        )
        return 1

    subprocess.run(
        ["tmux", "set-environment", "-t", session_id, "SSH_AUTH_SOCK", detail],
        capture_output=True,
        text=True,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--source", default=None, help="incoming SSH_AUTH_SOCK path")
    parser.add_argument("--tmux-session", default=None, help="tmux session id from client-attached hook")
    args = parser.parse_args()
    home = args.home.expanduser().resolve()

    if args.tmux_session:
        return refresh_tmux_session(args.tmux_session, home)
    if not args.source:
        return 1
    ok, detail = refresh_agent_symlink(home, args.source)
    if not ok:
        print(f"dotfiles: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
