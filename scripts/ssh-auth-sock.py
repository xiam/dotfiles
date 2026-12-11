#!/usr/bin/env python3
"""Maintain ~/.ssh/ssh_auth_sock for remote SSH/tmux sessions and safely autoload SSH keys."""

from __future__ import annotations

import argparse
import base64
import errno
import fcntl
import hashlib
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO


LOCAL_SINGLETON_NAME = ".dotfiles-agent.sock"
AUTOLOAD_LOCK_NAME = ".dotfiles-ssh-autoload.lock"
IDENTITY_LIMIT = 5
CANDIDATE_PREFIXES = ("id_ed25519", "id_rsa", "id_ecdsa")


def probe_agent(sock_path: str, timeout: float = 2.0) -> tuple[str, int, list[str]]:
    """Read-only, errno-aware RFC 9987 section 5.5 SSH-agent protocol probe.

    Returns (state, identity_count, plain_sha256_fingerprints), where state is
    one of: 'populated', 'empty', 'missing', 'refused', 'ambiguous'.
    """
    if not sock_path:
        return "missing", 0, []
    try:
        st = os.stat(sock_path)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return "missing", 0, []
        return "ambiguous", 0, []
    if not stat.S_ISSOCK(st.st_mode):
        return "ambiguous", 0, []

    end = time.monotonic() + timeout
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        rem = end - time.monotonic()
        if rem <= 0:
            return "ambiguous", 0, []
        sock.settimeout(rem)
        try:
            sock.connect(sock_path)
        except OSError as exc:
            if exc.errno == errno.ECONNREFUSED:
                return "refused", 0, []
            return "ambiguous", 0, []

        rem = end - time.monotonic()
        if rem <= 0:
            return "ambiguous", 0, []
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
            return "ambiguous", 0, []
        payload = recv_exact(resp_len)
        if payload[0] != 12:
            return "ambiguous", 0, []

        (nkeys,) = struct.unpack_from(">I", payload, 1)
        off = 5
        plain_fps: list[str] = []
        for _ in range(nkeys):
            if off + 4 > resp_len:
                return "ambiguous", 0, []
            (klen,) = struct.unpack_from(">I", payload, off)
            off += 4
            if off + klen > resp_len:
                return "ambiguous", 0, []
            blob = payload[off : off + klen]
            off += klen
            if off + 4 > resp_len:
                return "ambiguous", 0, []
            (clen,) = struct.unpack_from(">I", payload, off)
            off += 4
            if off + clen > resp_len:
                return "ambiguous", 0, []
            off += clen
            if len(blob) >= 4:
                (tlen,) = struct.unpack_from(">I", blob, 0)
                if 4 + tlen <= len(blob):
                    ktype = blob[4 : 4 + tlen].decode("ascii", errors="ignore")
                    if "-cert-v" not in ktype:
                        digest = hashlib.sha256(blob).digest()
                        fp = "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
                        plain_fps.append(fp)

        if off != resp_len:
            return "ambiguous", 0, []
        state = "populated" if nkeys > 0 else "empty"
        return state, nkeys, plain_fps
    except (OSError, EOFError, struct.error, TimeoutError):
        return "ambiguous", 0, []
    finally:
        sock.close()


def is_agent_reachable(sock_path: str, timeout: float = 1.0) -> bool:
    """Return True iff sock_path responds with a valid RFC 9987 section 5.5 reply."""
    state, _, _ = probe_agent(sock_path, timeout=timeout)
    return state in ("populated", "empty")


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


def _same_socket_path(sock_path: str, target: Path) -> bool:
    if not sock_path:
        return False
    try:
        if os.path.abspath(sock_path) == os.path.abspath(str(target)):
            return True
        if target.exists() and os.path.realpath(sock_path) == os.path.realpath(str(target)):
            return True
        if os.path.samestat(os.lstat(sock_path), os.lstat(target)):
            return True
    except OSError:
        pass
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


def run_bounded_command(
    cmd: list[str],
    *,
    deadline: float = 5.0,
    grace: float = 0.25,
    env: dict[str, str] | None = None,
    stdin_data: bytes | None = None,
) -> tuple[int, bytes]:
    """Run cmd in an isolated process group under a hard wall-clock deadline.

    Redirects child stdout into an anonymous temporary file (never inheriting the
    helper's stdout and never blocking on a background descendant keeping a pipe
    open) and keeps stdin isolated from the user's terminal.
    """
    with tempfile.TemporaryFile() as out_f:
        in_f = None
        try:
            if stdin_data is not None:
                in_f = tempfile.TemporaryFile()
                in_f.write(stdin_data)
                in_f.seek(0)
                stdin_arg = in_f
            else:
                stdin_arg = subprocess.DEVNULL
            proc = subprocess.Popen(
                cmd,
                stdin=stdin_arg,
                stdout=out_f,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
            pgid = proc.pid
            try:
                rc = proc.wait(timeout=deadline)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except OSError:
                    pass
                time.sleep(grace)
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
                return 124, b""
            out_f.seek(0)
            return rc, out_f.read()
        except OSError:
            return 127, b""
        finally:
            if in_f is not None:
                in_f.close()


def _parse_openssh_pub_fingerprint(key_path: Path) -> str:
    """Extract the SHA256 fingerprint from an OpenSSH private key's unencrypted public blob."""
    try:
        lines = key_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        pem_prefix = "-----BEGIN "
        if not lines or lines[0].strip() != pem_prefix + "OPENSSH PRIVATE KEY-----":
            return ""
        body = "".join(line.strip() for line in lines[1:] if not line.startswith("-----"))
        raw = base64.b64decode(body)
        magic = b"openssh-key-v1\x00"
        if not raw.startswith(magic):
            return ""
        off = len(magic)
        for _ in range(3):
            (field_len,) = struct.unpack_from(">I", raw, off)
            off += 4 + field_len
        (nkeys,) = struct.unpack_from(">I", raw, off)
        off += 4
        if nkeys < 1:
            return ""
        (plen,) = struct.unpack_from(">I", raw, off)
        pub_blob = raw[off + 4 : off + 4 + plen]
        if len(pub_blob) != plen:
            return ""
        digest = hashlib.sha256(pub_blob).digest()
        return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
    except Exception:
        return ""


def _discover_candidate_keys(
    ssh_dir: Path,
    *,
    is_darwin: bool,
    ssh_keygen_bin: str,
    child_env: dict[str, str],
    run_cmd: Callable[..., tuple[int, bytes]],
) -> list[tuple[str, Path]]:
    """Return [(group_id, key_path), ...] for readable candidate private keys."""
    try:
        all_entries = list(ssh_dir.iterdir())
    except OSError:
        return []

    # Preserve CANDIDATE_PREFIXES priority order (id_ed25519*, id_rsa*, id_ecdsa*),
    # sorting by name within each prefix to match Zsh brace-glob expansion order.
    entries: list[Path] = []
    for prefix in CANDIDATE_PREFIXES:
        entries.extend(sorted((p for p in all_entries if p.name.startswith(prefix)), key=lambda p: p.name))

    candidates: list[tuple[str, Path]] = []
    unverified_n = 0
    pem_prefix = "-----BEGIN "
    openssh_hdr = pem_prefix + "OPENSSH PRIVATE KEY-----"

    for entry in entries:
        name = entry.name
        if name.endswith(".pub") or name.endswith("-cert") or "-cert." in name:
            continue
        try:
            if not entry.is_file() or not os.access(entry, os.R_OK):
                continue
            with entry.open("r", encoding="utf-8", errors="ignore") as f:
                first_line = f.readline().rstrip("\r\n")
        except OSError:
            continue
        if not first_line.startswith(pem_prefix):
            continue

        rc_y, pub_bytes = run_cmd(
            [ssh_keygen_bin, "-y", "-P", "", "-f", str(entry)],
            deadline=5.0,
            grace=0.25,
            env=child_env,
        )
        pub_line = pub_bytes.decode("utf-8", errors="ignore").strip() if rc_y == 0 else ""
        if pub_line:
            rc_lf, fp_bytes = run_cmd(
                [ssh_keygen_bin, "-lf", "-"],
                deadline=5.0,
                grace=0.25,
                env=child_env,
                stdin_data=(pub_line + "\n").encode("utf-8"),
            )
            fp_parts = fp_bytes.decode("utf-8", errors="ignore").split() if rc_lf == 0 else []
            if len(fp_parts) >= 2 and fp_parts[1]:
                candidates.append((fp_parts[1], entry))
        elif is_darwin:
            fp = _parse_openssh_pub_fingerprint(entry) if first_line.startswith(openssh_hdr) else ""
            if fp:
                candidates.append((fp, entry))
            else:
                unverified_n += 1
                candidates.append((f"unverified:{unverified_n}", entry))

    return candidates


def _acquire_autoload_lock(
    ssh_dir: Path,
    lock_file: Path,
    singleton_sock: Path,
    *,
    check_singleton: bool,
    wait_seconds: float = 2.0,
) -> int | None:
    """Verify ~/.ssh and singleton safety, open lock with O_NOFOLLOW|O_NONBLOCK, and acquire flock."""
    uid = os.getuid()
    try:
        ds = os.lstat(ssh_dir)
    except OSError:
        return None
    if not stat.S_ISDIR(ds.st_mode) or stat.S_ISLNK(ds.st_mode) or ds.st_uid != uid or (ds.st_mode & 0o022):
        return None

    if check_singleton:
        if len(os.fsencode(str(singleton_sock))) > 104:
            return None
        try:
            ss = os.lstat(singleton_sock)
        except OSError as exc:
            if exc.errno != errno.ENOENT:
                return None
        else:
            if stat.S_ISLNK(ss.st_mode) or not stat.S_ISSOCK(ss.st_mode) or ss.st_uid != uid:
                return None

    flags = os.O_CREAT | os.O_RDWR | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_file, flags, 0o600)
    except OSError:
        return None
    try:
        ls = os.fstat(fd)
        if not stat.S_ISREG(ls.st_mode) or ls.st_uid != uid:
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None

    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.02)
        except OSError:
            os.close(fd)
            return None


def _unlink_refused_singleton(singleton_sock: Path) -> bool:
    """Safely verify and unlink a dead, owner-owned, non-symlink singleton socket."""
    try:
        st = os.lstat(singleton_sock)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
        return False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(1.0)
    try:
        sock.connect(str(singleton_sock))
        return False
    except OSError as exc:
        if exc.errno != errno.ECONNREFUSED:
            return False
    finally:
        sock.close()
    try:
        os.unlink(singleton_sock)
    except OSError:
        return False
    return True


def autoload_ssh_keys(
    raw_home: Path,
    *,
    mode: str = "1",
    orig_sock: str | None = None,
    ssh_connection: str | None = None,
    platform: str = sys.platform,
    env: dict[str, str] | None = None,
    run_cmd: Callable[..., tuple[int, bytes]] = run_bounded_command,
    stderr: TextIO | None = None,
) -> str | None:
    """Safely autoload missing ~/.ssh private keys into a local SSH agent.

    Returns the SSH_AUTH_SOCK path to export in the calling shell when a local
    singleton agent is adopted, or None when SSH_AUTH_SOCK should stay unchanged.
    """
    if mode == "0":
        return None

    err = stderr if stderr is not None else sys.stderr
    base_env = dict(os.environ if env is None else env)
    path_env = base_env.get("PATH", "")
    is_darwin = platform.startswith("darwin")

    ssh_keygen_bin = shutil.which("ssh-keygen", path=path_env)
    if not ssh_keygen_bin:
        return None

    ssh_dir = raw_home / ".ssh"
    try:
        ds = os.lstat(ssh_dir)
    except OSError:
        return None
    if not stat.S_ISDIR(ds.st_mode) or stat.S_ISLNK(ds.st_mode) or not os.access(ssh_dir, os.R_OK):
        return None

    if is_darwin:
        if os.path.isfile("/usr/bin/ssh-add") and os.access("/usr/bin/ssh-add", os.X_OK):
            ssh_add_bin = "/usr/bin/ssh-add"
            ssh_add_args = ["-k", "--apple-use-keychain"]
        else:
            found = shutil.which("ssh-add", path=path_env)
            if not found:
                return None
            ssh_add_bin = found
            ssh_add_args = ["-k"]
    else:
        found = shutil.which("ssh-add", path=path_env)
        if not found:
            return None
        ssh_add_bin = found
        ssh_add_args = ["-k"]

    false_bin = shutil.which("false", path=path_env)
    if not false_bin:
        for candidate in ("/usr/bin/false", "/bin/false"):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                false_bin = candidate
                break
    if not false_bin:
        return None

    bridge_sock = ssh_dir / "ssh_auth_sock"
    singleton_sock = ssh_dir / LOCAL_SINGLETON_NAME
    lock_file = ssh_dir / AUTOLOAD_LOCK_NAME

    cur_sock = base_env.get("SSH_AUTH_SOCK", "") if orig_sock is None else orig_sock
    cur_conn = base_env.get("SSH_CONNECTION", "") if ssh_connection is None else ssh_connection

    orig_is_bridge = _same_socket_path(cur_sock, bridge_sock)
    orig_is_singleton = _same_socket_path(cur_sock, singleton_sock)

    probe_state, _, _ = probe_agent(cur_sock, timeout=2.0)
    if probe_state == "ambiguous":
        return None

    if probe_state in ("populated", "empty"):
        if orig_is_bridge:
            return None
        if cur_conn and not orig_is_singleton:
            return None

    need_singleton = False
    check_singleton = False
    ssh_agent_bin = ""
    if probe_state in ("populated", "empty"):
        target_sock = cur_sock
        check_singleton = orig_is_singleton
    else:
        if is_darwin:
            return None
        ssh_agent_bin = shutil.which("ssh-agent", path=path_env) or ""
        if not ssh_agent_bin:
            return None
        need_singleton = True
        check_singleton = True
        target_sock = str(singleton_sock)

    candidates = _discover_candidate_keys(
        ssh_dir,
        is_darwin=is_darwin,
        ssh_keygen_bin=ssh_keygen_bin,
        child_env=base_env,
        run_cmd=run_cmd,
    )
    if not candidates:
        return None

    lock_fd = _acquire_autoload_lock(
        ssh_dir,
        lock_file,
        singleton_sock,
        check_singleton=check_singleton,
        wait_seconds=2.0,
    )
    if lock_fd is None:
        return None

    try:
        if need_singleton:
            s_state, _, _ = probe_agent(str(singleton_sock), timeout=2.0)
            if s_state == "refused":
                if not _unlink_refused_singleton(singleton_sock):
                    return None
                rc_ag, _ = run_cmd(
                    [ssh_agent_bin, "-s", "-a", str(singleton_sock)],
                    deadline=5.0,
                    grace=0.25,
                    env=base_env,
                )
                if rc_ag != 0:
                    return None
            elif s_state == "missing":
                rc_ag, _ = run_cmd(
                    [ssh_agent_bin, "-s", "-a", str(singleton_sock)],
                    deadline=5.0,
                    grace=0.25,
                    env=base_env,
                )
                if rc_ag != 0:
                    return None
            elif s_state not in ("populated", "empty"):
                return None

        live_state, existing_count, live_plain_fps = probe_agent(target_sock, timeout=2.0)
        if live_state not in ("populated", "empty"):
            return None

        export_sock = str(singleton_sock) if (need_singleton and not orig_is_bridge) else None

        loaded_set = set(live_plain_fps)
        missing: list[tuple[str, Path]] = []
        seen_groups: set[str] = set()
        missing_slots = 0
        for gid, key_path in candidates:
            if not gid.startswith("unverified:") and gid in loaded_set:
                continue
            if gid not in seen_groups:
                seen_groups.add(gid)
                missing_slots += 1
            missing.append((gid, key_path))

        if missing_slots == 0:
            return export_sock

        projected_total = existing_count + missing_slots
        if mode != "force" and projected_total > IDENTITY_LIMIT:
            print(
                f"dotfiles: skipped SSH key autoload ({existing_count} loaded + {missing_slots} new = "
                f"{projected_total} > {IDENTITY_LIMIT} identity limit; "
                "set DOTFILES_SSH_AUTOLOAD=force or =0 in ~/.zshrc.local)",
                file=err,
            )
            return export_sock

        add_env = {
            **base_env,
            "SSH_AUTH_SOCK": target_sock,
            "SSH_ASKPASS": false_bin,
            "SSH_ASKPASS_REQUIRE": "force",
            "DISPLAY": "1",
        }
        group_done: set[str] = set()
        for gid, key_path in missing:
            if gid in group_done:
                continue
            rc_add, _ = run_cmd(
                [ssh_add_bin, *ssh_add_args, str(key_path)],
                deadline=5.0,
                grace=0.25,
                env=add_env,
            )
            if rc_add == 0:
                group_done.add(gid)

        return export_sock
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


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
    parser.add_argument(
        "--shell-bridge",
        action="store_true",
        help="quietly ignore non-usable/singleton incoming sockets; report only unsafe/unmanaged preservation warnings",
    )
    parser.add_argument(
        "--autoload",
        action="store_true",
        help="safely autoload missing ~/.ssh private keys into a local agent and print updated SSH_AUTH_SOCK if changed",
    )
    parser.add_argument(
        "--mode",
        default=None,
        help="DOTFILES_SSH_AUTOLOAD value forwarded from shell (1, 0, or force)",
    )
    args = parser.parse_args()
    raw_home = args.home.expanduser()

    if args.autoload:
        mode = args.mode if args.mode is not None else os.environ.get("DOTFILES_SSH_AUTOLOAD", "1")
        if not mode:
            mode = "1"
        export_sock = autoload_ssh_keys(raw_home, mode=mode)
        if export_sock:
            print(export_sock)
        return 0

    home = raw_home.resolve()
    if args.tmux_session:
        return refresh_tmux_session(args.tmux_session, home)
    if not args.source:
        return 1
    ok, detail = refresh_agent_symlink(home, args.source)
    if not ok:
        if not args.shell_bridge or detail.startswith("preserving "):
            print(f"dotfiles: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
