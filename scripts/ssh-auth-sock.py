#!/usr/bin/env python3
"""Atomically maintain ~/.ssh/ssh_auth_sock for remote SSH/tmux sessions."""

from __future__ import annotations

import argparse
import errno
import fcntl
import os
import socket
import stat
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path


LOCAL_SINGLETON_NAME = ".dotfiles-agent.sock"


def is_agent_reachable(sock_path: str, timeout: float = 1.0) -> bool:
    """Return True iff sock_path responds to SSH_AGENTC_REQUEST_IDENTITIES within timeout."""
    if not sock_path:
        return False
    try:
        st = os.stat(sock_path)
    except OSError:
        return False
    if not stat.S_ISSOCK(st.st_mode):
        return False
    end = time.monotonic() + timeout
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        rem = end - time.monotonic()
        if rem <= 0:
            return False
        sock.settimeout(rem)
        sock.connect(sock_path)
        rem = end - time.monotonic()
        if rem <= 0:
            return False
        sock.settimeout(rem)
        sock.sendall(b"\x00\x00\x00\x01\x0b")

        def recv_exact(n: int) -> bytes:
            chunks: list[bytes] = []
            left = n
            while left > 0:
                r = end - time.monotonic()
                if r <= 0:
                    raise TimeoutError()
                sock.settimeout(r)
                chunk = sock.recv(left)
                if not chunk:
                    raise EOFError()
                chunks.append(chunk)
                left -= len(chunk)
            return b"".join(chunks)

        (resp_len,) = struct.unpack(">I", recv_exact(4))
        if resp_len < 5 or resp_len > 16 * 1024 * 1024:
            return False
        payload = recv_exact(resp_len)
        if payload[0] != 12:
            return False
        (nkeys,) = struct.unpack(">I", payload[1:5])
        off = 5
        for _ in range(nkeys):
            if off + 4 > resp_len:
                return False
            (blob_len,) = struct.unpack(">I", payload[off : off + 4])
            off += 4
            if off + blob_len + 4 > resp_len:
                return False
            off += blob_len
            (comment_len,) = struct.unpack(">I", payload[off : off + 4])
            off += 4
            if off + comment_len > resp_len:
                return False
            off += comment_len
        return off == resp_len
    except (OSError, EOFError, struct.error, TimeoutError):
        return False
    finally:
        sock.close()


def is_local_singleton(home: Path, source: str) -> bool:
    """Return True if source refers to the dotfiles-managed local singleton socket."""
    if not source:
        return False
    singleton = home / ".ssh" / LOCAL_SINGLETON_NAME
    try:
        if os.path.abspath(source) == os.path.abspath(str(singleton)):
            return True
        if os.path.realpath(source) == os.path.realpath(str(singleton)):
            return True
    except OSError:
        return False
    return False


def refresh_agent_symlink(
    home: Path,
    source: str,
    *,
    pre_validated: bool = False,
    pre_publish_check: Callable[[], bool] | None = None,
    on_published: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Atomically repoint <home>/.ssh/ssh_auth_sock to a live socket via os.replace."""
    ssh_dir = home / ".ssh"
    target = ssh_dir / "ssh_auth_sock"

    if not source:
        return False, "empty SSH_AUTH_SOCK"
    if is_local_singleton(home, source):
        return False, "ignoring local dotfiles singleton agent"
    try:
        source_stat = os.stat(source)
    except OSError:
        return False, f"SSH_AUTH_SOCK is not accessible: {source}"
    if not stat.S_ISSOCK(source_stat.st_mode):
        return False, f"SSH_AUTH_SOCK is not a socket: {source}"
    if not pre_validated and not is_agent_reachable(source, timeout=2.0):
        return False, f"SSH_AUTH_SOCK is not responding: {source}"

    try:
        os.lstat(ssh_dir)
    except FileNotFoundError:
        os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
        os.chmod(ssh_dir, 0o700)

    open_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(ssh_dir, open_flags)
    except OSError:
        return False, f"preserving unsafe {ssh_dir}; keeping incoming SSH_AUTH_SOCK"

    try:
        dir_stat = os.fstat(dir_fd)
        if (
            not stat.S_ISDIR(dir_stat.st_mode)
            or dir_stat.st_uid != os.getuid()
            or (dir_stat.st_mode & 0o022)
        ):
            return False, f"preserving unsafe {ssh_dir}; keeping incoming SSH_AUTH_SOCK"

        # Serialize bridge updates on ssh_dir so overlapping hooks cannot publish
        # a superseded socket after a newer attach finishes.
        fcntl.flock(dir_fd, fcntl.LOCK_EX)
        if pre_publish_check is not None and not pre_publish_check():
            return False, "superseded"

        if os.path.abspath(source) == str(target):
            if on_published is not None:
                on_published(str(target))
            return True, str(target)
        try:
            source_lstat = os.lstat(source)
            target_lstat = os.lstat(target)
        except OSError:
            pass
        else:
            if os.path.samestat(source_lstat, target_lstat) or (
                stat.S_ISLNK(target_lstat.st_mode)
                and os.path.realpath(source) == os.path.realpath(str(target))
            ):
                if on_published is not None:
                    on_published(str(target))
                return True, str(target)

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
        if on_published is not None:
            on_published(str(target))
        return True, str(target)
    finally:
        os.close(dir_fd)


def _read_tmux_session_env(session_id: str) -> dict[str, str] | None:
    result = subprocess.run(
        ["tmux", "show-environment", "-t", session_id],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        return None
    session_env: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            session_env[key] = value
    return session_env


def _tmux_session_matches(session_id: str, expected_conn: str, expected_source: str) -> bool:
    current_env = _read_tmux_session_env(session_id)
    return (
        current_env is not None
        and current_env.get("SSH_CONNECTION") == expected_conn
        and current_env.get("SSH_AUTH_SOCK") == expected_source
    )


def _set_tmux_sock_if_unchanged(
    session_id: str, expected_conn: str, expected_source: str, new_sock: str
) -> bool:
    if not _tmux_session_matches(session_id, expected_conn, expected_source):
        return False
    subprocess.run(
        ["tmux", "set-environment", "-t", session_id, "SSH_AUTH_SOCK", new_sock],
        capture_output=True,
        text=True,
    )
    return True


def refresh_tmux_session(session_id: str, home: Path) -> int:
    session_env = _read_tmux_session_env(session_id)
    if session_env is None:
        return 0

    ssh_conn = session_env.get("SSH_CONNECTION", "")
    if not ssh_conn:
        return 0
    source = session_env.get("SSH_AUTH_SOCK", "")
    target = str(home / ".ssh/ssh_auth_sock")
    if not source or source == target:
        return 0
    if is_local_singleton(home, source):
        target_path = Path(target)
        if target_path.is_symlink() and is_agent_reachable(target, timeout=1.0):
            _set_tmux_sock_if_unchanged(session_id, ssh_conn, source, target)
        return 0

    source_reachable = is_agent_reachable(source, timeout=2.0)
    if not _tmux_session_matches(session_id, ssh_conn, source):
        return 0

    if not source_reachable:
        bridge_ok = Path(target).is_symlink() and is_agent_reachable(target, timeout=1.0)
        if not _tmux_session_matches(session_id, ssh_conn, source):
            return 0
        if bridge_ok:
            _set_tmux_sock_if_unchanged(session_id, ssh_conn, source, target)
        subprocess.run(
            [
                "tmux",
                "display-message",
                "-t",
                session_id,
                f"dotfiles: SSH_AUTH_SOCK is not responding: {source}",
            ],
            capture_output=True,
            text=True,
        )
        return 0

    ok, detail = refresh_agent_symlink(
        home,
        source,
        pre_validated=True,
        pre_publish_check=lambda: _tmux_session_matches(session_id, ssh_conn, source),
        on_published=lambda new_sock: _set_tmux_sock_if_unchanged(session_id, ssh_conn, source, new_sock),
    )
    if not ok:
        if detail == "superseded":
            return 0
        if not detail.startswith("preserving "):
            bridge_ok = Path(target).is_symlink() and is_agent_reachable(target, timeout=1.0)
            if not _tmux_session_matches(session_id, ssh_conn, source):
                return 0
            if bridge_ok:
                _set_tmux_sock_if_unchanged(session_id, ssh_conn, source, target)
        if _tmux_session_matches(session_id, ssh_conn, source):
            subprocess.run(
                ["tmux", "display-message", "-t", session_id, f"dotfiles: {detail}"],
                capture_output=True,
                text=True,
            )
        return 0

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
