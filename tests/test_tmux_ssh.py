from __future__ import annotations

import importlib.util
import os
import pty
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HELPER_SPEC = importlib.util.spec_from_file_location("ssh_auth_sock", ROOT / "scripts/ssh-auth-sock.py")
assert HELPER_SPEC and HELPER_SPEC.loader
SSH_AUTH_HELPER = importlib.util.module_from_spec(HELPER_SPEC)
HELPER_SPEC.loader.exec_module(SSH_AUTH_HELPER)


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_ssh_agent(key_path: Path) -> tuple[int, str, str]:
    proc = subprocess.run(["ssh-agent", "-s"], check=True, capture_output=True, text=True)
    sock = ""
    pid = 0
    for line in proc.stdout.splitlines():
        if line.startswith("SSH_AUTH_SOCK="):
            sock = line.split("=", 1)[1].split(";", 1)[0]
        elif line.startswith("SSH_AGENT_PID="):
            pid = int(line.split("=", 1)[1].split(";", 1)[0])
    assert sock and pid
    env = {**os.environ, "SSH_AUTH_SOCK": sock, "SSH_AGENT_PID": str(pid)}
    subprocess.run(["ssh-add", str(key_path)], check=True, env=env, capture_output=True, text=True)
    fp = subprocess.check_output(["ssh-add", "-l"], env=env, text=True).strip()
    return pid, sock, fp


def start_empty_ssh_agent(sock_path: Path | None = None) -> tuple[int, str]:
    cmd = ["ssh-agent", "-s"]
    if sock_path is not None:
        cmd.extend(["-a", str(sock_path)])
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    sock = ""
    pid = 0
    for line in proc.stdout.splitlines():
        if line.startswith("SSH_AUTH_SOCK="):
            sock = line.split("=", 1)[1].split(";", 1)[0]
        elif line.startswith("SSH_AGENT_PID="):
            pid = int(line.split("=", 1)[1].split(";", 1)[0])
    assert sock and pid
    return pid, sock


def key_fingerprint(pub_or_priv: Path) -> str:
    out = subprocess.check_output(["ssh-keygen", "-lf", str(pub_or_priv)], text=True).strip()
    return out.split()[1]


def list_agent_lines(sock: str) -> tuple[int, list[str]]:
    res = subprocess.run(
        ["ssh-add", "-l"],
        env={**os.environ, "LC_ALL": "C", "SSH_AUTH_SOCK": sock},
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        return 0, [line for line in res.stdout.splitlines() if line.strip()]
    return res.returncode, []


def make_tracking_ssh_agent_wrapper(bin_dir: Path, pid_log: Path, extra_after: str = "") -> Path:
    real_agent = shutil.which("ssh-agent")
    assert real_agent
    wrapper = bin_dir / "ssh-agent"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'out=$("{real_agent}" "$@")\n'
        "rc=$?\n"
        'printf "%s\\n" "$out"\n'
        'pid=$(printf "%s\\n" "$out" | sed -n "s/^SSH_AGENT_PID=\\([0-9]*\\);.*/\\1/p")\n'
        f'[ -n "$pid" ] && printf "%s\\n" "$pid" >> "{pid_log}"\n'
        f"{extra_after}\n"
        "exit $rc\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def cleanup_logged_pids(pid_log: Path) -> None:
    if not pid_log.exists():
        return
    for raw in pid_log.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw.isdigit():
            try:
                os.kill(int(raw), signal.SIGTERM)
            except OSError:
                pass


def run_interactive_zsh(
    zsh: str,
    home: Path,
    cmd: str = "true",
    *,
    extra_env: dict[str, str | None] | None = None,
    timeout: float = 15,
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": str(home), "ZDOTDIR": str(home)}
    env.pop("SSH_CONNECTION", None)
    env.pop("SSH_AUTH_SOCK", None)
    env.pop("SSH_AGENT_PID", None)
    env.pop("TMUX", None)
    env.pop("DOTFILES_SSH_AUTOLOAD", None)
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [zsh, "-i", "-o", "no_monitor", "-o", "no_zle", "-c", cmd],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def install_into_home(home: Path) -> None:
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(home), "--skip-plugins", "--skip-terminfo"],
        env={**os.environ, "HOME": str(home), "DOTFILES_HOME": str(home)},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr


class TmuxAndSshIntegrationTests(unittest.TestCase):
    def test_tmux_configuration_and_local_override_on_isolated_server(self) -> None:
        tmux = shutil.which("tmux")
        if not tmux:
            self.skipTest("tmux is not installed")
        with tempfile.TemporaryDirectory(prefix="tmux override ") as name:
            home = Path(name)
            env = {**os.environ, "HOME": str(home), "DOTFILES_HOME": str(home)}
            install = subprocess.run(
                [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(home), "--skip-plugins", "--skip-terminfo"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(install.returncode, 0, install.stderr)
            (home / ".tmux.conf.local").write_text("set -g @dotfiles_override yes\n")
            sock_name = f"dotfiles-override-{os.getpid()}"
            start = subprocess.run(
                [tmux, "-f", str(home / ".tmux.conf"), "-L", sock_name, "new-session", "-d"],
                env=env,
                capture_output=True,
                text=True,
            )
            try:
                self.assertEqual(start.returncode, 0, start.stderr)
                option = subprocess.run(
                    [tmux, "-L", sock_name, "show-option", "-gqv", "@dotfiles_override"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(option.stdout.strip(), "yes")
                mouse = subprocess.run(
                    [tmux, "-L", sock_name, "show-option", "-gqv", "mouse"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(mouse.stdout.strip(), "off")
                clipboard = subprocess.run(
                    [tmux, "-L", sock_name, "show-option", "-sqv", "set-clipboard"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(clipboard.stdout.strip(), "on")
            finally:
                subprocess.run([tmux, "-L", sock_name, "kill-server"], capture_output=True, text=True)

    def test_ssh_auth_sock_atomic_replace_and_occupied_path_preservation(self) -> None:
        if not shutil.which("ssh-agent") or not shutil.which("ssh-keygen"):
            self.skipTest("ssh-agent and ssh-keygen are required")
        with tempfile.TemporaryDirectory(prefix="agent atomic ") as name:
            base = Path(name)
            home = base / "home"
            home.mkdir()
            key1 = base / "id_1"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key1)], check=True)
            pid1, sock1, _ = start_ssh_agent(key1)
            try:
                # Symlink to a directory must be replaced atomically without entering the directory.
                (home / ".ssh").mkdir(mode=0o700)
                target_dir = base / "dir_target"
                target_dir.mkdir()
                (target_dir / "keep").write_text("intact\n")
                dst = home / ".ssh/ssh_auth_sock"
                dst.symlink_to(target_dir)

                ok, detail = SSH_AUTH_HELPER.refresh_agent_symlink(home, sock1)
                self.assertTrue(ok, detail)
                self.assertTrue(dst.is_symlink())
                self.assertEqual(os.readlink(dst), sock1)
                self.assertEqual(list(target_dir.iterdir()), [target_dir / "keep"])

                # Occupied regular file must be preserved untouched.
                dst.unlink()
                dst.write_text("personal regular file\n")
                ok2, detail2 = SSH_AUTH_HELPER.refresh_agent_symlink(home, sock1)
                self.assertFalse(ok2)
                self.assertIn("preserving unmanaged", detail2)
                self.assertEqual(dst.read_text(), "personal regular file\n")
            finally:
                subprocess.run(["kill", str(pid1)], capture_output=True)

    def test_surviving_remote_tmux_pane_regains_agent_and_local_pane_stays_untouched(self) -> None:
        tmux = shutil.which("tmux")
        zsh = shutil.which("zsh")
        if not (tmux and zsh and shutil.which("ssh-agent") and shutil.which("ssh-add") and shutil.which("ssh-keygen")):
            self.skipTest("tmux, zsh, and OpenSSH agent tools are required")
        with tempfile.TemporaryDirectory(prefix="tmux-agent-") as name:
            base = Path(name)
            home = base / "home"
            home.mkdir()
            install = subprocess.run(
                [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(home), "--skip-plugins", "--skip-terminfo"],
                env={**os.environ, "HOME": str(home), "DOTFILES_HOME": str(home)},
                capture_output=True,
                text=True,
            )
            self.assertEqual(install.returncode, 0, install.stderr)

            key1 = base / "id_key1"
            key2 = base / "id_key2"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key1)], check=True)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key2)], check=True)
            pid1, sock1, fp1 = start_ssh_agent(key1)
            pid2, sock2, fp2 = start_ssh_agent(key2)
            self.assertNotEqual(fp1, fp2)

            remote_sock = f"dotfiles-remote-{os.getpid()}"
            local_sock = f"dotfiles-local-{os.getpid()}"
            try:
                # 1. Start remote session: interactive zsh sources ~/.zshrc, redirects SSH_AUTH_SOCK -> ~/.ssh/ssh_auth_sock,
                #    then starts tmux with a surviving shell pane.
                remote_env1 = {
                    **os.environ,
                    "HOME": str(home),
                    "ZDOTDIR": str(home),
                    "SSH_CONNECTION": "10.0.0.1 50000 10.0.0.2 22",
                    "SSH_AUTH_SOCK": sock1,
                }
                remote_env1.pop("TMUX", None)
                start_cmd = (
                    f'source "$HOME/.zshrc"; '
                    f'tmux -f "$HOME/.tmux.conf" -L {remote_sock} new-session -d -s work sh'
                )
                r1 = subprocess.run([zsh, "-c", start_cmd], env=remote_env1, capture_output=True, text=True)
                self.assertEqual(r1.returncode, 0, r1.stderr)
                self.assertEqual(os.readlink(home / ".ssh/ssh_auth_sock"), sock1)

                out1 = base / "pane-key1.txt"
                subprocess.run(
                    [tmux, "-L", remote_sock, "send-keys", "-t", "work:1.1", f"ssh-add -l > {out1}", "Enter"],
                    env=remote_env1,
                    check=True,
                )
                for _ in range(40):
                    if out1.exists() and out1.read_text().strip():
                        break
                    time.sleep(0.1)
                self.assertEqual(out1.read_text().strip(), fp1)

                # 2. Kill agent 1; reconnect via a REAL PTY `tmux attach-session` WITHOUT sourcing zsh,
                #    proving the installed `client-attached` hook passes the real session ID ($0, not `sh`),
                #    updates ~/.ssh/ssh_auth_sock atomically, restores session SSH_AUTH_SOCK, and lets
                #    the EXACT SAME surviving pane reach agent 2 via `ssh-add -l`.
                subprocess.run(["kill", str(pid1)], capture_output=True)
                pid1 = 0
                remote_env2 = {
                    **os.environ,
                    "HOME": str(home),
                    "ZDOTDIR": str(home),
                    "TERM": "xterm-256color",
                    "SSH_CONNECTION": "10.0.0.1 50001 10.0.0.2 22",
                    "SSH_AUTH_SOCK": sock2,
                }
                remote_env2.pop("TMUX", None)
                master_fd, slave_fd = pty.openpty()
                attach_proc = subprocess.Popen(
                    [tmux, "-L", remote_sock, "attach-session", "-t", "work"],
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    env=remote_env2,
                    close_fds=True,
                )
                os.close(slave_fd)
                try:
                    for _ in range(50):
                        if os.readlink(home / ".ssh/ssh_auth_sock") == sock2:
                            break
                        time.sleep(0.1)
                    self.assertEqual(os.readlink(home / ".ssh/ssh_auth_sock"), sock2)
                    sess_env = ""
                    for _ in range(50):
                        sess_env = subprocess.check_output(
                            [tmux, "-L", remote_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                            env=remote_env2,
                            text=True,
                        ).strip()
                        if sess_env == f"SSH_AUTH_SOCK={home / '.ssh/ssh_auth_sock'}":
                            break
                        time.sleep(0.1)
                    self.assertEqual(sess_env, f"SSH_AUTH_SOCK={home / '.ssh/ssh_auth_sock'}")
                    subprocess.run([tmux, "-L", remote_sock, "detach-client", "-s", "work"], env=remote_env2, capture_output=True)
                    attach_proc.wait(timeout=5)
                finally:
                    os.close(master_fd)
                    if attach_proc.poll() is None:
                        attach_proc.terminate()
                        attach_proc.wait(timeout=5)

                # Verify the EXACT SAME surviving pane reaches agent 2 without starting a new shell.
                out2 = base / "pane-key2.txt"
                subprocess.run(
                    [tmux, "-L", remote_sock, "send-keys", "-t", "work:1.1", f"ssh-add -l > {out2}", "Enter"],
                    env=remote_env2,
                    check=True,
                )
                for _ in range(40):
                    if out2.exists() and out2.read_text().strip():
                        break
                    time.sleep(0.1)
                self.assertEqual(out2.read_text().strip(), fp2)

                # 2b. Also verify interactive zsh reconnect updates the symlink cleanly.
                r2 = subprocess.run([zsh, "-c", 'source "$HOME/.zshrc"'], env=remote_env2, capture_output=True, text=True)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertEqual(os.readlink(home / ".ssh/ssh_auth_sock"), sock2)

                # 3. Occupied-path case in zshrc: regular file preserved, incoming SSH_AUTH_SOCK remains usable.
                home_occ = base / "home-occ"
                home_occ.mkdir()
                subprocess.run(
                    [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(home_occ), "--skip-plugins", "--skip-terminfo"],
                    env={**os.environ, "HOME": str(home_occ), "DOTFILES_HOME": str(home_occ)},
                    check=True,
                    capture_output=True,
                )
                occupied = home_occ / ".ssh/ssh_auth_sock"
                occupied.write_text("user-owned regular file\n")
                occ_env = {
                    **os.environ,
                    "HOME": str(home_occ),
                    "ZDOTDIR": str(home_occ),
                    "SSH_CONNECTION": "10.0.0.1 50002 10.0.0.2 22",
                    "SSH_AUTH_SOCK": sock2,
                }
                occ_res = subprocess.run(
                    [zsh, "-c", 'source "$HOME/.zshrc"; echo "SOCK=$SSH_AUTH_SOCK"; ssh-add -l'],
                    env=occ_env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(occ_res.returncode, 0, occ_res.stderr)
                self.assertEqual(occupied.read_text(), "user-owned regular file\n")
                self.assertIn("preserving unmanaged", occ_res.stderr)
                self.assertIn(f"SOCK={sock2}", occ_res.stdout)
                self.assertIn(fp2, occ_res.stdout)

                # 4. Local desktop pane (SSH_CONNECTION unset) leaves desktop SSH_AUTH_SOCK untouched.
                home_local = base / "home-local"
                home_local.mkdir()
                subprocess.run(
                    [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(home_local), "--skip-plugins", "--skip-terminfo"],
                    env={**os.environ, "HOME": str(home_local), "DOTFILES_HOME": str(home_local)},
                    check=True,
                    capture_output=True,
                )
                local_env = {**os.environ, "HOME": str(home_local), "ZDOTDIR": str(home_local), "SSH_AUTH_SOCK": sock2}
                local_env.pop("SSH_CONNECTION", None)
                local_env.pop("TMUX", None)
                local_out = base / "local-sock.txt"
                r_loc = subprocess.run(
                    [
                        zsh,
                        "-c",
                        f'source "$HOME/.zshrc"; tmux -f "$HOME/.tmux.conf" -L {local_sock} new-session -d -s desk "echo \\$SSH_AUTH_SOCK > {local_out}"',
                    ],
                    env=local_env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r_loc.returncode, 0, r_loc.stderr)
                for _ in range(40):
                    if local_out.exists() and local_out.read_text().strip():
                        break
                    time.sleep(0.1)
                self.assertEqual(local_out.read_text().strip(), sock2)
                self.assertFalse((home_local / ".ssh/ssh_auth_sock").exists())
            finally:
                subprocess.run([tmux, "-L", remote_sock, "kill-server"], capture_output=True)
                subprocess.run([tmux, "-L", local_sock, "kill-server"], capture_output=True)
                if pid1:
                    subprocess.run(["kill", str(pid1)], capture_output=True)
                subprocess.run(["kill", str(pid2)], capture_output=True)

    def test_live_sshd_multiplexing_reuse_and_deep_home_controlpath_none_fallback(self) -> None:
        sshd = shutil.which("sshd") or ("/usr/sbin/sshd" if Path("/usr/sbin/sshd").is_file() else None)
        ssh = shutil.which("ssh")
        keygen = shutil.which("ssh-keygen")
        if not (sshd and ssh and keygen):
            self.skipTest("ssh, sshd, and ssh-keygen are required")

        # Keep temp root short so the normal-home test stays within the 42-byte Linux startup budget.
        with tempfile.TemporaryDirectory(prefix="d", dir="/tmp") as short_base:
            base = Path(short_base)
            srv_dir = base / "s"
            srv_dir.mkdir(mode=0o700)
            host_key = srv_dir / "host_ed25519"
            client_key = srv_dir / "client_ed25519"
            subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(host_key)], check=True)
            subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(client_key)], check=True)
            auth_keys = srv_dir / "authorized_keys"
            auth_keys.write_text((srv_dir / "client_ed25519.pub").read_text())
            auth_keys.chmod(0o600)

            port = free_tcp_port()
            sshd_conf = srv_dir / "sshd_config"
            sshd_conf.write_text(
                f"Port {port}\n"
                "ListenAddress 127.0.0.1\n"
                f"HostKey {host_key}\n"
                f"AuthorizedKeysFile {auth_keys}\n"
                f"PidFile {srv_dir / 'sshd.pid'}\n"
                "PubkeyAuthentication yes\n"
                "PasswordAuthentication no\n"
                "KbdInteractiveAuthentication no\n"
                "ChallengeResponseAuthentication no\n"
                "UsePAM no\n"
                "StrictModes no\n"
                "LogLevel ERROR\n"
            )
            daemon = subprocess.Popen(
                [sshd, "-D", "-e", "-f", str(sshd_conf)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                # Wait for sshd to accept connections.
                ready = False
                for _ in range(40):
                    if daemon.poll() is not None:
                        break
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                            ready = True
                            break
                    except OSError:
                        time.sleep(0.1)
                if not ready:
                    err = daemon.stderr.read() if daemon.stderr else ""
                    self.skipTest(f"ephemeral unprivileged sshd did not start in this environment: {err.strip()}")

                # Verify unmodified rendered config parses cleanly with ssh -G.
                parsed = subprocess.run(
                    [ssh, "-F", str(ROOT / "config/.ssh/config"), "-G", "example.com"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn("controlmaster auto", parsed.stdout)
                self.assertIn("/.ssh/s/", parsed.stdout)

                # OpenSSH expands `~` via getpwuid()->pw_dir rather than $HOME, so
                # substitute `~/` with each disposable test home to stay isolated.
                rendered_ssh = (ROOT / "config/.ssh/config").read_text(encoding="utf-8")

                # Part A: Short home within 42-byte Linux startup budget -> master created & reused.
                short_home = base / "h"
                short_home.mkdir()
                self.assertLessEqual(len(str(short_home)), 42)
                env_short = {**os.environ, "HOME": str(short_home), "DOTFILES_HOME": str(short_home)}
                subprocess.run(
                    [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(short_home), "--skip-plugins", "--skip-terminfo"],
                    env=env_short,
                    check=True,
                    capture_output=True,
                )
                short_cfg = short_home / ".ssh/test_config"
                short_cfg.write_text(rendered_ssh.replace("~/", f"{short_home}/"), encoding="utf-8")
                short_cfg.chmod(0o600)
                ssh_args = [
                    ssh,
                    "-F",
                    str(short_cfg),
                    "-i",
                    str(client_key),
                    "-o",
                    "IdentitiesOnly=yes",
                    "-o",
                    "StrictHostKeyChecking=no",
                    "-o",
                    "UserKnownHostsFile=/dev/null",
                    "-p",
                    str(port),
                    "127.0.0.1",
                ]
                try:
                    c1 = subprocess.run([*ssh_args, "echo first"], env=env_short, capture_output=True, text=True, timeout=15)
                    self.assertEqual(c1.returncode, 0, c1.stderr)
                    self.assertEqual(c1.stdout.strip(), "first")
                    sockets = list((short_home / ".ssh/s").iterdir())
                    self.assertEqual(len(sockets), 1, f"expected control socket in {short_home / '.ssh/s'}")
                    chk = subprocess.run([*ssh_args[:-1], "-O", "check", "127.0.0.1"], env=env_short, capture_output=True, text=True, timeout=10)
                    self.assertEqual(chk.returncode, 0, chk.stderr)
                    c2 = subprocess.run([*ssh_args, "echo second"], env=env_short, capture_output=True, text=True, timeout=15)
                    self.assertEqual(c2.returncode, 0, c2.stderr)
                    self.assertEqual(c2.stdout.strip(), "second")
                finally:
                    subprocess.run([*ssh_args[:-1], "-O", "exit", "127.0.0.1"], env=env_short, capture_output=True, text=True, timeout=5)

                # Part B: Boundary home where final path (len + 8 + 40 = 96 <= 107) fits,
                # but temporary startup socket (+17 = 113 > 108) exceeds SUN_LEN.
                pad_len = max(1, 48 - len(str(base)) - 1)
                deep_home = base / ("p" * pad_len)
                deep_home.mkdir()
                final_len = len(str(deep_home)) + len("/.ssh/s/") + 40
                self.assertLessEqual(final_len, 107)
                self.assertGreater(final_len + 17 + 1, 108)

                env_deep = {**os.environ, "HOME": str(deep_home), "DOTFILES_HOME": str(deep_home)}
                subprocess.run(
                    [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(deep_home), "--skip-plugins", "--skip-terminfo"],
                    env=env_deep,
                    check=True,
                    capture_output=True,
                )
                deep_cfg = deep_home / ".ssh/test_config"
                deep_cfg.write_text(rendered_ssh.replace("~/", f"{deep_home}/"), encoding="utf-8")
                deep_cfg.chmod(0o600)
                deep_ssh = [
                    ssh,
                    "-F",
                    str(deep_cfg),
                    "-i",
                    str(client_key),
                    "-o",
                    "IdentitiesOnly=yes",
                    "-o",
                    "StrictHostKeyChecking=no",
                    "-o",
                    "UserKnownHostsFile=/dev/null",
                    "-p",
                    str(port),
                    "127.0.0.1",
                ]
                # Without fallback, temporary mux socket exceeds SUN_LEN and fails to bind.
                c_fail = subprocess.run([*deep_ssh, "echo should-fail"], env=env_deep, capture_output=True, text=True, timeout=15)
                self.assertNotEqual(c_fail.returncode, 0)
                # Documented fallback (`ControlPath none` in ~/.ssh/config.local) succeeds cleanly.
                (deep_home / ".ssh/config.local").write_text("Host *\n    ControlPath none\n")
                (deep_home / ".ssh/config.local").chmod(0o600)
                c_deep = subprocess.run([*deep_ssh, "echo fallback-ok"], env=env_deep, capture_output=True, text=True, timeout=15)
                self.assertEqual(c_deep.returncode, 0, c_deep.stderr)
                self.assertEqual(c_deep.stdout.strip(), "fallback-ok")
                self.assertEqual(list((deep_home / ".ssh/s").iterdir()), [])
            finally:
                daemon.terminate()
                try:
                    daemon.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    daemon.kill()
                    daemon.wait(timeout=5)
                if daemon.stdout:
                    daemon.stdout.close()
                if daemon.stderr:
                    daemon.stderr.close()

    def test_ssh_key_autoload_local_discovery_sidecars_and_idempotency(self) -> None:
        zsh = shutil.which("zsh")
        if not (zsh and shutil.which("ssh-agent") and shutil.which("ssh-add") and shutil.which("ssh-keygen")):
            self.skipTest("zsh and OpenSSH agent tools are required")
        with tempfile.TemporaryDirectory(prefix="d", dir="/tmp") as td:
            base = Path(td)
            home = base / "home"
            home.mkdir()
            install_into_home(home)
            ssh_dir = home / ".ssh"

            # Default, custom-named, symlinked, encrypted, unrelated preloaded, and CA keys.
            k_def = ssh_dir / "id_ed25519"
            k_custom = ssh_dir / "id_ed25519_custom"
            k_ext = base / "secret_ed25519"
            k_enc = ssh_dir / "id_ed25519_enc"
            k_other = base / "id_ed25519_preloaded_other"
            ca = base / "ca"
            for kp, pw in [(k_def, ""), (k_custom, ""), (k_ext, ""), (k_enc, "pass123"), (k_other, ""), (ca, "")]:
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", pw, "-f", str(kp)], check=True)
            # Symlinked key (like make secrets-install).
            (ssh_dir / "id_ed25519_linked").symlink_to(k_ext)
            # Companion -cert.pub on default key (must be suppressed by -k).
            subprocess.run(["ssh-keygen", "-q", "-s", str(ca), "-I", "defcert", str(k_def) + ".pub"], check=True)
            # Non-key matching filename (must be ignored).
            (ssh_dir / "id_ed25519_notes").write_text("not a private key\n", encoding="utf-8")
            # Mismatched .pub sidecar on k_custom pointing to already-loaded k_other.
            fp_def = key_fingerprint(Path(str(k_def) + ".pub"))
            fp_custom = key_fingerprint(Path(str(k_custom) + ".pub"))
            fp_ext = key_fingerprint(Path(str(k_ext) + ".pub"))
            fp_other = key_fingerprint(Path(str(k_other) + ".pub"))
            Path(str(k_custom) + ".pub").write_text(Path(str(k_other) + ".pub").read_text(encoding="utf-8"), encoding="utf-8")

            pid, sock = start_empty_ssh_agent()
            try:
                # Preload k_other into agent so a naive `ssh-keygen -lf k_custom` would think k_custom is loaded!
                subprocess.run(["ssh-add", "-k", str(k_other)], env={**os.environ, "SSH_AUTH_SOCK": sock}, check=True, capture_output=True)

                # Non-interactive zsh -c must NOT autoload and must exit 0.
                ni = subprocess.run(
                    [zsh, "-c", 'source "$HOME/.zshrc"'],
                    env={**os.environ, "HOME": str(home), "ZDOTDIR": str(home), "SSH_AUTH_SOCK": sock},
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(ni.returncode, 0, ni.stderr)
                rc_ni, lines_ni = list_agent_lines(sock)
                self.assertEqual(rc_ni, 0)
                self.assertEqual(len(lines_ni), 1)

                # Interactive zsh autoloads k_def, k_custom (despite mismatched .pub), and k_linked,
                # skips encrypted k_enc without hanging, and suppresses companion -cert.pub via -k.
                r1 = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r1.returncode, 0, r1.stderr)
                self.assertNotIn("skipped SSH key autoload", r1.stderr)

                rc1, lines1 = list_agent_lines(sock)
                self.assertEqual(rc1, 0)
                self.assertEqual(len(lines1), 4, lines1)
                self.assertTrue(all("-CERT)" not in line for line in lines1), lines1)
                fps = {line.split()[1] for line in lines1}
                self.assertEqual(fps, {fp_other, fp_def, fp_custom, fp_ext})

                # Idempotent re-source adds nothing and emits no warning.
                r2 = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertNotIn("skipped SSH key autoload", r2.stderr)
                rc2, lines2 = list_agent_lines(sock)
                self.assertEqual(rc2, 0)
                self.assertEqual(len(lines2), 4)

                # Candidate discovery preserves prefix priority (id_ed25519*, id_rsa*, id_ecdsa*)
                # and lexical order within each prefix (matching Zsh brace-glob order).
                k_ecdsa = ssh_dir / "id_ecdsa"
                k_rsa = ssh_dir / "id_rsa"
                subprocess.run(["ssh-keygen", "-q", "-t", "ecdsa", "-N", "", "-f", str(k_ecdsa)], check=True)
                subprocess.run(["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-N", "", "-f", str(k_rsa)], check=True)
                fp_ecdsa = key_fingerprint(Path(str(k_ecdsa) + ".pub"))
                fp_rsa = key_fingerprint(Path(str(k_rsa) + ".pub"))
                subprocess.run(["ssh-add", "-D"], env={**os.environ, "SSH_AUTH_SOCK": sock}, check=True, capture_output=True)
                r3 = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r3.returncode, 0, r3.stderr)
                self.assertNotIn("skipped SSH key autoload", r3.stderr)
                rc3, lines3 = list_agent_lines(sock)
                self.assertEqual(rc3, 0)
                ordered_fps = [line.split()[1] for line in lines3]
                self.assertEqual(ordered_fps, [fp_def, fp_custom, fp_ext, fp_rsa, fp_ecdsa])
            finally:
                subprocess.run(["kill", str(pid)], capture_output=True)

    def test_ssh_key_autoload_budget_overrides_multiline_certs_and_concurrency(self) -> None:
        zsh = shutil.which("zsh")
        if not (zsh and shutil.which("ssh-agent") and shutil.which("ssh-add") and shutil.which("ssh-keygen")):
            self.skipTest("zsh and OpenSSH agent tools are required")
        with tempfile.TemporaryDirectory(prefix="d", dir="/tmp") as td:
            base = Path(td)
            home = base / "home"
            home.mkdir()
            install_into_home(home)
            ssh_dir = home / ".ssh"

            # Generate 4 preloaded keys (including 1 multiline-comment plain key and 1 multiline-comment cert-only key)
            # plus 2 candidate keys on disk.
            ca = base / "ca"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(ca)], check=True)
            pre_keys: list[Path] = []
            for idx in range(4):
                kp = base / f"pre_{idx}"
                comment = "plain_line1\n256 SHA256:fakefp (ED25519)\nplain_line3" if idx == 0 else f"pre-{idx}"
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(kp)], check=True)
                pre_keys.append(kp)

            # Candidate A has a multiline-comment cert-only entry preloaded into the agent.
            cand_a = ssh_dir / "id_ed25519_a"
            cand_b = ssh_dir / "id_ed25519_b"
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "cert_l1\ncert_l2", "-f", str(cand_a)],
                check=True,
            )
            subprocess.run(["ssh-keygen", "-q", "-s", str(ca), "-I", "cert-a", str(cand_a) + ".pub"], check=True)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(cand_b)], check=True)

            pid, sock = start_empty_ssh_agent()
            try:
                env_a = {**os.environ, "SSH_AUTH_SOCK": sock}
                # Part 1: 4 preloaded (3 plain incl multiline + 1 multiline cert-only for cand_a) + 2 disk keys = 6 > 5 -> skip & preserve all 4.
                for kp in pre_keys[:3]:
                    subprocess.run(["ssh-add", "-k", str(kp)], env=env_a, check=True, capture_output=True)
                subprocess.run(["ssh-add", str(cand_a)], env=env_a, check=True, capture_output=True)
                subprocess.run(["ssh-add", "-d", "-k", str(cand_a)], env=env_a, check=True, capture_output=True)

                r_over = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r_over.returncode, 0, r_over.stderr)
                self.assertIn("skipped SSH key autoload (4 loaded + 2 new = 6 > 5", r_over.stderr)

                # Part 2: Remove cand_b -> now 4 loaded (incl multiline plain + multiline cert-only for cand_a) + 1 missing plain cand_a = 5 <= 5!
                # Plain cand_a MUST be loaded despite its cert being preloaded, and cert MUST remain loaded!
                cand_b_backup = base / "cand_b_bak"
                cand_b.rename(cand_b_backup)
                r_fit = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r_fit.returncode, 0, r_fit.stderr)
                self.assertNotIn("skipped SSH key autoload", r_fit.stderr)

                # Verify via our shared binary probe (exact nkeys=5 and cand_a plain fp present alongside cert).
                p_state, p_count, p_fps = SSH_AUTH_HELPER.probe_agent(sock, 2.0)
                self.assertEqual((p_state, p_count), ("populated", 5))
                self.assertIn(key_fingerprint(Path(str(cand_a) + ".pub")), p_fps)
                # Cert must still be present (ssh-add -l shows ED25519-CERT).
                raw_l = subprocess.check_output(["ssh-add", "-l"], env=env_a, text=True)
                self.assertIn("(ED25519-CERT)", raw_l)

                # Part 3: At cap (5 loaded) + cand_b restored -> 5 + 1 = 6 > 5 -> skipped, cert & all 5 preserved.
                cand_b_backup.rename(cand_b)
                r_cap = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r_cap.returncode, 0, r_cap.stderr)
                self.assertIn("5 loaded + 1 new = 6 > 5", r_cap.stderr)

                # Part 4: Both exported AND plain unexported DOTFILES_SSH_AUTOLOAD=0 in ~/.zshrc.local disable silently.
                for assign_line in ("DOTFILES_SSH_AUTOLOAD=0\n", "export DOTFILES_SSH_AUTOLOAD=0\n"):
                    (home / ".zshrc.local").write_text(assign_line, encoding="utf-8")
                    r_off = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                    self.assertEqual(r_off.returncode, 0, r_off.stderr)
                    self.assertNotIn("skipped SSH key autoload", r_off.stderr)
                    self.assertEqual(SSH_AUTH_HELPER.probe_agent(sock, 2.0)[1], 5)

                # Part 5: Plain unexported DOTFILES_SSH_AUTOLOAD=force in ~/.zshrc.local overrides cap -> loads cand_b (total 6).
                (home / ".zshrc.local").write_text("DOTFILES_SSH_AUTOLOAD=force\n", encoding="utf-8")
                r_force = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r_force.returncode, 0, r_force.stderr)
                pf_state, pf_count, pf_fps = SSH_AUTH_HELPER.probe_agent(sock, 2.0)
                self.assertEqual((pf_state, pf_count), ("populated", 6))
                self.assertIn(key_fingerprint(Path(str(cand_b) + ".pub")), pf_fps)

                # Also verify exported DOTFILES_SSH_AUTOLOAD=force works identically.
                subprocess.run(["ssh-add", "-d", "-k", str(cand_b)], env=env_a, check=True, capture_output=True)
                (home / ".zshrc.local").write_text("export DOTFILES_SSH_AUTOLOAD=force\n", encoding="utf-8")
                r_force_exp = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                self.assertEqual(r_force_exp.returncode, 0, r_force_exp.stderr)
                self.assertEqual(SSH_AUTH_HELPER.probe_agent(sock, 2.0)[1], 6)

                # Part 6: Mode-0600 no-reader FIFO at lock path must NOT block and must remain a FIFO.
                (home / ".zshrc.local").unlink()
                subprocess.run(["ssh-add", "-D"], env=env_a, check=True, capture_output=True)
                lock_path = ssh_dir / ".dotfiles-ssh-autoload.lock"
                if lock_path.exists():
                    lock_path.unlink()
                os.mkfifo(lock_path, 0o600)
                t0 = time.monotonic()
                r_fifo = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock}, timeout=5)
                self.assertEqual(r_fifo.returncode, 0, r_fifo.stderr)
                self.assertLess(time.monotonic() - t0, 3.0)
                self.assertTrue(stat.S_ISFIFO(os.lstat(lock_path).st_mode))
                lock_path.unlink()

                # Part 7: Symlink at lock path must skip mutations cleanly (O_NOFOLLOW fail-closed lock).
                subprocess.run(["ssh-add", "-D"], env=env_a, check=True, capture_output=True)
                lock_target = base / "lock_target"
                lock_target.write_text("", encoding="utf-8")
                lock_path.symlink_to(lock_target)
                r_sym = run_interactive_zsh(zsh, home, extra_env={"SSH_AUTH_SOCK": sock})
                lock_path.unlink()
                self.assertEqual(r_sym.returncode, 0, r_sym.stderr)
                self.assertEqual(SSH_AUTH_HELPER.probe_agent(sock, 2.0)[1], 0)

                # Part 8: Concurrent invocations starting with NO lock file against 4-identity preseeded agent
                # contending on TWO DISTINCT candidate keys with only 1 free slot (proves real flock serialization).
                for kp in pre_keys:
                    subprocess.run(["ssh-add", "-k", str(kp)], env=env_a, check=True, capture_output=True)
                cand_b_hold = base / "cand_b_hold"
                cand_b.rename(cand_b_hold)
                lock_path.unlink(missing_ok=True)
                self.assertFalse(lock_path.exists())
                in_lock_flag = base / "in_lock.flag"
                conc_bin = base / "conc_bin"
                conc_bin.mkdir()
                real_ssh_add = shutil.which("ssh-add")
                assert real_ssh_add
                conc_add = conc_bin / "ssh-add"
                conc_add.write_text(
                    "#!/bin/sh\n"
                    'if [ "${DOTFILES_CONC_ROLE:-}" = "first" ]; then\n'
                    f'  : > "{in_lock_flag}"\n'
                    "  sleep 0.5\n"
                    "fi\n"
                    f'exec "{real_ssh_add}" "$@"\n',
                    encoding="utf-8",
                )
                conc_add.chmod(0o755)
                conc_path = f"{conc_bin}:{os.environ['PATH']}"
                p1 = subprocess.Popen(
                    [zsh, "-i", "-o", "no_monitor", "-o", "no_zle", "-c", "true"],
                    env={**os.environ, "HOME": str(home), "ZDOTDIR": str(home), "SSH_AUTH_SOCK": sock, "PATH": conc_path, "DOTFILES_CONC_ROLE": "first"},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(50):
                    if in_lock_flag.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(in_lock_flag.exists(), "first shell did not enter locked add path")
                # Add distinct cand_b while Shell 1 still holds the lock before adding cand_a;
                # Shell 2 must wait on bounded flock, then observe 5 loaded (including cand_a) + 1 new (cand_b) = 6 > 5.
                cand_b_hold.rename(cand_b)
                t_p2 = time.monotonic()
                p2 = subprocess.Popen(
                    [zsh, "-i", "-o", "no_monitor", "-o", "no_zle", "-c", "true"],
                    env={**os.environ, "HOME": str(home), "ZDOTDIR": str(home), "SSH_AUTH_SOCK": sock, "PATH": conc_path, "DOTFILES_CONC_ROLE": "second"},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                _, err1 = p1.communicate(timeout=10)
                _, err2 = p2.communicate(timeout=10)
                p2_elapsed = time.monotonic() - t_p2
                self.assertEqual(p1.returncode, 0, err1)
                self.assertEqual(p2.returncode, 0, err2)
                self.assertGreaterEqual(p2_elapsed, 0.25)
                self.assertIn("5 loaded + 1 new = 6 > 5", err2)
                self.assertTrue(lock_path.is_file() and not lock_path.is_symlink())
                self.assertEqual(stat.S_IMODE(os.lstat(lock_path).st_mode), 0o600)
                pc_state, pc_count, pc_fps = SSH_AUTH_HELPER.probe_agent(sock, 2.0)
                self.assertEqual((pc_state, pc_count), ("populated", 5))
                self.assertIn(key_fingerprint(Path(str(cand_a) + ".pub")), pc_fps)
                self.assertNotIn(key_fingerprint(Path(str(cand_b) + ".pub")), pc_fps)
            finally:
                subprocess.run(["kill", str(pid)], capture_output=True)

    def test_ssh_key_autoload_probe_states_singleton_and_hard_deadline(self) -> None:
        zsh = shutil.which("zsh")
        if not (zsh and shutil.which("ssh-agent") and shutil.which("ssh-add") and shutil.which("ssh-keygen")):
            self.skipTest("zsh and OpenSSH agent tools are required")
        with tempfile.TemporaryDirectory(prefix="d", dir="/tmp") as td:
            base = Path(td)
            home = base / "home"
            home.mkdir()
            install_into_home(home)
            ssh_dir = home / ".ssh"
            k1 = ssh_dir / "id_ed25519_local"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(k1)], check=True)
            fp1 = key_fingerprint(Path(str(k1) + ".pub"))

            pid_log = base / "spawned_agents.pids"
            track_bin = base / "track_bin"
            track_bin.mkdir()
            make_tracking_ssh_agent_wrapper(track_bin, pid_log)
            tracked_path = f"{track_bin}:{os.environ['PATH']}"

            empty_pid, empty_sock = start_empty_ssh_agent()
            fwd_pid, fwd_sock = start_empty_ssh_agent()
            perm_dir = base / "perm_dir"
            perm_dir.mkdir(mode=0o700)
            perm_sock = perm_dir / "agent.sock"
            perm_pid, _ = start_empty_ssh_agent(perm_sock)

            # Silent and disconnected listeners.
            silent_sock = base / "silent.sock"
            s_silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s_silent.bind(str(silent_sock))
            s_silent.listen(4)
            silent_stop = threading.Event()

            def _silent_loop() -> None:
                s_silent.settimeout(0.2)
                conns = []
                while not silent_stop.is_set():
                    try:
                        c, _ = s_silent.accept()
                        conns.append(c)
                    except OSError:
                        pass
                for c in conns:
                    c.close()

            t_silent = threading.Thread(target=_silent_loop, daemon=True)
            t_silent.start()

            disc_sock = base / "disc.sock"
            s_disc = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s_disc.bind(str(disc_sock))
            s_disc.listen(4)
            disc_stop = threading.Event()

            def _disc_loop() -> None:
                s_disc.settimeout(0.2)
                while not disc_stop.is_set():
                    try:
                        c, _ = s_disc.accept()
                        c.recv(16)
                        c.close()
                    except OSError:
                        pass

            t_disc = threading.Thread(target=_disc_loop, daemon=True)
            t_disc.start()

            try:
                # 1. Healthy empty forwarded agent -> preserved untouched, no singleton started.
                r_emp = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"SSH_CONNECTION": "10.0.0.1 1 10.0.0.2 22", "SSH_AUTH_SOCK": empty_sock, "PATH": tracked_path},
                )
                self.assertEqual(r_emp.returncode, 0, r_emp.stderr)
                rc_emp, lines_emp = list_agent_lines(empty_sock)
                self.assertEqual(rc_emp, 1)
                self.assertEqual(lines_emp, [])
                self.assertFalse((ssh_dir / ".dotfiles-agent.sock").exists())

                # 1b. Aliased HOME symlink with SSH_AUTH_SOCK already on the bridge (both alias & real paths)
                #     must keep the bridge inode, target, and reachable empty agent intact (never create a symlink loop).
                home_alias = base / "home_alias"
                home_alias.symlink_to(home)
                bridge_alias_path = home_alias / ".ssh/ssh_auth_sock"
                bridge_real = ssh_dir / "ssh_auth_sock"
                if bridge_real.exists() or bridge_real.is_symlink():
                    bridge_real.unlink()
                bridge_real.symlink_to(empty_sock)
                bridge_real_ino = os.lstat(bridge_real).st_ino
                for candidate_sock in (str(bridge_alias_path), str(bridge_real)):
                    r_alias = run_interactive_zsh(
                        zsh,
                        home_alias,
                        "echo SOCK=$SSH_AUTH_SOCK",
                        extra_env={
                            "SSH_CONNECTION": "10.0.0.1 9 10.0.0.2 22",
                            "SSH_AUTH_SOCK": candidate_sock,
                            "PATH": tracked_path,
                        },
                    )
                    self.assertEqual(r_alias.returncode, 0, r_alias.stderr)
                    self.assertEqual(r_alias.stderr, "")
                    self.assertEqual(os.lstat(bridge_real).st_ino, bridge_real_ino)
                    self.assertEqual(os.readlink(bridge_real), empty_sock)
                    self.assertEqual(SSH_AUTH_HELPER.probe_agent(str(bridge_real), 2.0), ("empty", 0, []))
                # Direct helper call with aliased HOME & aliased bridge path must also be a no-op.
                ok_al, _ = SSH_AUTH_HELPER.refresh_agent_symlink(home.resolve(), str(bridge_alias_path))
                self.assertTrue(ok_al)
                self.assertEqual(os.lstat(bridge_real).st_ino, bridge_real_ino)
                self.assertEqual(os.readlink(bridge_real), empty_sock)

                # 2. Remote startup with a live forwarding bridge + silent direct socket ->
                #    bridge target & inode stay intact, SSH_AUTH_SOCK stays unchanged, zero fallback.
                bridge = ssh_dir / "ssh_auth_sock"
                if bridge.exists() or bridge.is_symlink():
                    bridge.unlink()
                bridge.symlink_to(fwd_sock)
                bridge_ino = os.lstat(bridge).st_ino
                t0 = time.monotonic()
                r_sil = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={
                        "SSH_CONNECTION": "10.0.0.1 10 10.0.0.2 22",
                        "SSH_AUTH_SOCK": str(silent_sock),
                        "PATH": tracked_path,
                    },
                    timeout=10,
                )
                self.assertEqual(r_sil.returncode, 0, r_sil.stderr)
                self.assertLess(time.monotonic() - t0, 6.0)
                self.assertIn(f"SOCK={silent_sock}", r_sil.stdout)
                self.assertEqual(os.readlink(bridge), fwd_sock)
                self.assertEqual(os.lstat(bridge).st_ino, bridge_ino)
                self.assertFalse((ssh_dir / ".dotfiles-agent.sock").exists())

                # 2b. Remote startup with a live forwarding bridge + refused direct socket ->
                #     bridge target & inode stay intact, shell connects to local singleton!
                direct_refused = base / "direct_refused.sock"
                s_ref = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s_ref.bind(str(direct_refused))
                s_ref.listen(1)
                s_ref.close()
                r_ref = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={
                        "SSH_CONNECTION": "10.0.0.1 11 10.0.0.2 22",
                        "SSH_AUTH_SOCK": str(direct_refused),
                        "PATH": tracked_path,
                    },
                )
                self.assertEqual(r_ref.returncode, 0, r_ref.stderr)
                singleton = ssh_dir / ".dotfiles-agent.sock"
                self.assertEqual(os.readlink(bridge), fwd_sock)
                self.assertEqual(os.lstat(bridge).st_ino, bridge_ino)
                self.assertIn(f"SOCK={singleton}", r_ref.stdout)
                rc_ref, lines_ref = list_agent_lines(str(singleton))
                self.assertEqual(rc_ref, 0)
                self.assertIn(fp1, lines_ref[0])
                cleanup_logged_pids(pid_log)
                pid_log.unlink(missing_ok=True)
                time.sleep(0.1)
                singleton.unlink(missing_ok=True)

                # 2c. Validation before loading & bridge-refresh stderr parity:
                #     - symlink at ~/.ssh/.dotfiles-agent.sock pointing to live agent -> ZERO ssh-add calls & silent stderr!
                #     - reachable forwarding bridge ~/.ssh/ssh_auth_sock with SSH_CONNECTION UNSET -> ZERO ssh-add calls!
                #     - unresponsive/dangling remote incoming socket -> silent stderr (while unmanaged target still warns).
                rec_log = base / "rec_add.log"
                rec_bin = base / "rec_bin"
                rec_bin.mkdir()
                rec_add = rec_bin / "ssh-add"
                rec_add.write_text(
                    "#!/bin/sh\n"
                    f'printf "%s\\n" "$*" >> "{rec_log}"\n'
                    "exit 0\n",
                    encoding="utf-8",
                )
                rec_add.chmod(0o755)
                rec_path = f"{rec_bin}:{os.environ['PATH']}"
                singleton.symlink_to(empty_sock)
                r_slink = run_interactive_zsh(
                    zsh,
                    home,
                    extra_env={"SSH_CONNECTION": "10.0.0.1 12 10.0.0.2 22", "SSH_AUTH_SOCK": str(singleton), "PATH": rec_path},
                )
                self.assertEqual(r_slink.returncode, 0, r_slink.stderr)
                self.assertEqual(r_slink.stderr, "")
                self.assertFalse(rec_log.exists())
                singleton.unlink()

                r_br_local = run_interactive_zsh(
                    zsh,
                    home,
                    extra_env={"SSH_AUTH_SOCK": str(bridge), "PATH": rec_path},
                )
                self.assertEqual(r_br_local.returncode, 0, r_br_local.stderr)
                self.assertFalse(rec_log.exists())
                # Silent stderr on remote bridge refresh with unresponsive, refused, or dangling incoming socket.
                self.assertEqual(r_sil.stderr, "")
                self.assertEqual(r_ref.stderr, "")
                dangling_home = base / "dangling_home"
                dangling_home.mkdir()
                install_into_home(dangling_home)
                dangling_sock = base / "nonexistent-remote-agent.sock"
                r_dang = run_interactive_zsh(
                    zsh,
                    dangling_home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={
                        "SSH_CONNECTION": "10.0.0.1 12 10.0.0.2 22",
                        "SSH_AUTH_SOCK": str(dangling_sock),
                    },
                )
                self.assertEqual(r_dang.returncode, 0, r_dang.stderr)
                self.assertEqual(r_dang.stderr, "")
                self.assertIn(f"SOCK={dangling_sock}", r_dang.stdout)
                self.assertFalse((dangling_home / ".ssh" / "ssh_auth_sock").exists())

                # 3. Disconnected mid-request listener (remote) -> ambiguous, preserves bridge & SSH_AUTH_SOCK, zero fallback.
                r_disc = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={
                        "SSH_CONNECTION": "10.0.0.1 13 10.0.0.2 22",
                        "SSH_AUTH_SOCK": str(disc_sock),
                        "PATH": tracked_path,
                    },
                )
                self.assertEqual(r_disc.returncode, 0, r_disc.stderr)
                self.assertIn(f"SOCK={disc_sock}", r_disc.stdout)
                self.assertEqual(os.readlink(bridge), fwd_sock)
                self.assertFalse((ssh_dir / ".dotfiles-agent.sock").exists())

                # 4. EACCES on parent directory (chmod 000) -> ambiguous, preserves SSH_AUTH_SOCK & socket, zero fallback.
                os.chmod(perm_dir, 0o000)
                try:
                    r_pdir = run_interactive_zsh(
                        zsh,
                        home,
                        "echo SOCK=$SSH_AUTH_SOCK",
                        extra_env={"SSH_AUTH_SOCK": str(perm_sock), "PATH": tracked_path},
                    )
                    self.assertEqual(r_pdir.returncode, 0, r_pdir.stderr)
                    self.assertIn(f"SOCK={perm_sock}", r_pdir.stdout)
                    self.assertFalse((ssh_dir / ".dotfiles-agent.sock").exists())
                finally:
                    os.chmod(perm_dir, 0o700)

                # 5. Standalone remote Zsh with absent SSH_AUTH_SOCK AND an existing live bridge ->
                #    starts singleton ~/.ssh/.dotfiles-agent.sock, exports it, leaves live bridge untouched.
                bridge = ssh_dir / "ssh_auth_sock"
                if bridge.exists() or bridge.is_symlink():
                    bridge.unlink()
                bridge.symlink_to(fwd_sock)
                r_rem = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"SSH_CONNECTION": "10.0.0.1 2 10.0.0.2 22", "PATH": tracked_path},
                )
                self.assertEqual(r_rem.returncode, 0, r_rem.stderr)
                singleton = ssh_dir / ".dotfiles-agent.sock"
                self.assertIn(f"SOCK={singleton}", r_rem.stdout)
                self.assertEqual(os.readlink(bridge), fwd_sock)
                rc_s, lines_s = list_agent_lines(str(singleton))
                self.assertEqual(rc_s, 0)
                self.assertIn(fp1, lines_s[0])
                spawned_count_1 = len(pid_log.read_text(encoding="utf-8").splitlines())
                self.assertEqual(spawned_count_1, 1)

                # Repeat startup reuses exact same singleton daemon without spawning a second one.
                r_rem2 = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"SSH_CONNECTION": "10.0.0.1 3 10.0.0.2 22", "PATH": tracked_path},
                )
                self.assertEqual(r_rem2.returncode, 0, r_rem2.stderr)
                self.assertEqual(len(pid_log.read_text(encoding="utf-8").splitlines()), 1)

                # Genuine inherited singleton (SSH_CONNECTION set, SSH_AUTH_SOCK=singleton) loads newly added missing keys.
                subprocess.run(["ssh-add", "-D"], env={**os.environ, "SSH_AUTH_SOCK": str(singleton)}, check=True, capture_output=True)
                r_inh = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"SSH_CONNECTION": "10.0.0.1 4 10.0.0.2 22", "SSH_AUTH_SOCK": str(singleton), "PATH": tracked_path},
                )
                self.assertEqual(r_inh.returncode, 0, r_inh.stderr)
                self.assertIn(f"SOCK={singleton}", r_inh.stdout)
                rc_inh, lines_inh = list_agent_lines(str(singleton))
                self.assertEqual(rc_inh, 0)
                self.assertIn(fp1, lines_inh[0])

                # 6. EACCES on live singleton socket itself (chmod 000) -> inode & env preserved, NOT unlinked!
                ino_before = os.lstat(singleton).st_ino
                os.chmod(singleton, 0o000)
                try:
                    r_acc = run_interactive_zsh(
                        zsh,
                        home,
                        "echo SOCK=$SSH_AUTH_SOCK",
                        extra_env={"SSH_AUTH_SOCK": str(singleton), "PATH": tracked_path},
                    )
                    self.assertEqual(r_acc.returncode, 0, r_acc.stderr)
                    self.assertEqual(os.lstat(singleton).st_ino, ino_before)
                    self.assertIn(f"SOCK={singleton}", r_acc.stdout)
                finally:
                    os.chmod(singleton, 0o600)

                # 7. Refused (ECONNREFUSED) stale singleton socket -> unlinked and cleanly recovered.
                cleanup_logged_pids(pid_log)
                time.sleep(0.1)
                if singleton.exists():
                    singleton.unlink()
                stale_s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                stale_s.bind(str(singleton))
                stale_s.listen(1)
                stale_s.close()
                r_rec = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"PATH": tracked_path},
                )
                self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
                self.assertIn(f"SOCK={singleton}", r_rec.stdout)
                rc_rec, lines_rec = list_agent_lines(str(singleton))
                self.assertEqual(rc_rec, 0)
                self.assertIn(fp1, lines_rec[0])

                # 8. Unmanaged regular file at ~/.ssh/.dotfiles-agent.sock preserved untouched.
                cleanup_logged_pids(pid_log)
                time.sleep(0.1)
                singleton.unlink(missing_ok=True)
                singleton.write_text("user file\n", encoding="utf-8")
                r_occ = run_interactive_zsh(zsh, home, extra_env={"PATH": tracked_path})
                self.assertEqual(r_occ.returncode, 0, r_occ.stderr)
                self.assertEqual(singleton.read_text(encoding="utf-8"), "user file\n")
                singleton.unlink()

                # 9. Hard-deadline runner: parent exits on TERM while TERM-ignoring child retains stdout.
                child_pidfile = base / "term_child.pid"
                parent_sh = base / "parent_term.sh"
                parent_sh.write_text(
                    "#!/bin/sh\n"
                    f'sh -c \'trap "" TERM; echo $$ > "{child_pidfile}"; sleep 30\' &\n'
                    "sleep 30\n",
                    encoding="utf-8",
                )
                parent_sh.chmod(0o755)
                t_hd = time.monotonic()
                rc_hd, _ = SSH_AUTH_HELPER.run_bounded_command([str(parent_sh)], deadline=0.2, grace=0.2)
                self.assertEqual(rc_hd, 124)
                self.assertLess(time.monotonic() - t_hd, 2.0)
                cpid = int(child_pidfile.read_text(encoding="utf-8").strip())
                dead = False
                for _ in range(25):
                    try:
                        os.kill(cpid, 0)
                    except ProcessLookupError:
                        dead = True
                        break
                    time.sleep(0.02)
                self.assertTrue(dead, f"grandchild pid {cpid} still alive after SIGKILL")

                # 10. Cleanup-order assertion & zero inline Python in templates/zshrc.j2 and config/.zshrc.
                for rel in ("templates/zshrc.j2", "config/.zshrc"):
                    txt = (ROOT / rel).read_text(encoding="utf-8")
                    self.assertNotIn("python3 -S -c", txt, rel)
                    self.assertNotIn("python3 -c", txt, rel)

                order_events: list[str] = []

                class FakePopen:
                    def __init__(self, *args: object, **kwargs: object) -> None:
                        self.pid = 424242

                    def wait(self, timeout: float | None = None) -> int:
                        if not order_events:
                            raise subprocess.TimeoutExpired("cmd", timeout or 0)
                        order_events.append("wait")
                        return -9

                orig_popen = SSH_AUTH_HELPER.subprocess.Popen
                orig_killpg = SSH_AUTH_HELPER.os.killpg
                orig_sleep = SSH_AUTH_HELPER.time.sleep
                try:
                    SSH_AUTH_HELPER.subprocess.Popen = FakePopen
                    SSH_AUTH_HELPER.os.killpg = lambda pg, sig: order_events.append(f"killpg:{sig}")
                    SSH_AUTH_HELPER.time.sleep = lambda s: order_events.append(f"sleep:{s}")
                    rc_ord, _ = SSH_AUTH_HELPER.run_bounded_command(["cmd"], deadline=0.1, grace=0.05)
                finally:
                    SSH_AUTH_HELPER.subprocess.Popen = orig_popen
                    SSH_AUTH_HELPER.os.killpg = orig_killpg
                    SSH_AUTH_HELPER.time.sleep = orig_sleep
                self.assertEqual(rc_ord, 124)
                self.assertEqual(
                    order_events,
                    [f"killpg:{signal.SIGTERM}", "sleep:0.05", f"killpg:{signal.SIGKILL}", "wait"],
                )

                # 11. Detached-daemon timeout adoption on retry, child stdout/descendant isolation,
                #     and caller $HOME spelling preservation on emitted singleton path.
                slow_bin = base / "slow_bin"
                slow_bin.mkdir()
                slow_pids = base / "slow.pids"
                make_tracking_ssh_agent_wrapper(slow_bin, slow_pids, extra_after="sleep 30")
                slow_env = {**os.environ, "HOME": str(home), "PATH": f"{slow_bin}:{os.environ['PATH']}"}
                slow_env.pop("SSH_AUTH_SOCK", None)
                slow_env.pop("SSH_CONNECTION", None)
                try:
                    SSH_AUTH_HELPER.autoload_ssh_keys(
                        home,
                        mode="1",
                        orig_sock="",
                        ssh_connection="",
                        platform="linux",
                        env=slow_env,
                        run_cmd=lambda cmd, **kw: SSH_AUTH_HELPER.run_bounded_command(
                            cmd,
                            deadline=0.3,
                            grace=0.2,
                            env=kw.get("env"),
                            stdin_data=kw.get("stdin_data"),
                        ),
                    )
                    self.assertEqual(len(slow_pids.read_text(encoding="utf-8").splitlines()), 1)
                    # Retry via real interactive zsh with slow_bin STILL on PATH: must adopt already-running singleton!
                    r_retry = run_interactive_zsh(
                        zsh,
                        home,
                        "echo SOCK=$SSH_AUTH_SOCK",
                        extra_env={"PATH": f"{slow_bin}:{os.environ['PATH']}"},
                        timeout=5,
                    )
                    self.assertEqual(r_retry.returncode, 0, r_retry.stderr)
                    self.assertEqual(len(slow_pids.read_text(encoding="utf-8").splitlines()), 1)
                    self.assertIn(f"SOCK={singleton}", r_retry.stdout)
                    rc_ad, lines_ad = list_agent_lines(str(singleton))
                    self.assertEqual(rc_ad, 0)
                    self.assertIn(fp1, lines_ad[0])
                finally:
                    cleanup_logged_pids(slow_pids)
                    time.sleep(0.1)
                    singleton.unlink(missing_ok=True)

                # Child stdout/descendant isolation + aliased HOME spelling preservation:
                # fake ssh-agent writes noisy stdout AND spawns a background descendant keeping fd 1 open.
                noisy_bin = base / "noisy_bin"
                noisy_bin.mkdir()
                noisy_pids = base / "noisy.pids"
                desc_pidfile = base / "desc.pid"
                make_tracking_ssh_agent_wrapper(
                    noisy_bin,
                    noisy_pids,
                    extra_after=(
                        'printf "NOISY_STDOUT_CORRUPTION\\n"\n'
                        f'(echo $$ > "{desc_pidfile}"; sleep 30) &\n'
                    ),
                )
                try:
                    t_noisy = time.monotonic()
                    r_noisy = run_interactive_zsh(
                        zsh,
                        home_alias,
                        "echo SOCK=$SSH_AUTH_SOCK",
                        extra_env={"PATH": f"{noisy_bin}:{os.environ['PATH']}"},
                        timeout=5,
                    )
                    self.assertEqual(r_noisy.returncode, 0, r_noisy.stderr)
                    self.assertLess(time.monotonic() - t_noisy, 4.0)
                    expected_alias_singleton = f"{home_alias}/.ssh/.dotfiles-agent.sock"
                    self.assertIn(f"SOCK={expected_alias_singleton}", r_noisy.stdout)
                    self.assertNotIn("NOISY_STDOUT_CORRUPTION", r_noisy.stdout)
                finally:
                    if desc_pidfile.exists():
                        try:
                            os.kill(int(desc_pidfile.read_text(encoding="utf-8").strip()), signal.SIGKILL)
                        except OSError:
                            pass
                    cleanup_logged_pids(noisy_pids)
                    time.sleep(0.1)
                    singleton.unlink(missing_ok=True)

                # 12. Clean skip when python3 is absent from PATH.
                nopy_bin = base / "nopy_bin"
                nopy_bin.mkdir()
                for tool in ("zsh", "ls", "ssh-keygen", "ssh-add", "false", "sed", "tr"):
                    tp = shutil.which(tool)
                    if tp:
                        (nopy_bin / tool).symlink_to(tp)
                r_nopy = run_interactive_zsh(
                    zsh,
                    home,
                    extra_env={"PATH": str(nopy_bin), "SSH_AUTH_SOCK": str(silent_sock)},
                    timeout=5,
                )
                self.assertEqual(r_nopy.returncode, 0, r_nopy.stderr)
            finally:
                silent_stop.set()
                disc_stop.set()
                s_silent.close()
                s_disc.close()
                t_silent.join(timeout=2)
                t_disc.join(timeout=2)
                cleanup_logged_pids(pid_log)
                for p in (empty_pid, fwd_pid, perm_pid):
                    subprocess.run(["kill", str(p)], capture_output=True)

    def test_ssh_key_autoload_tmux_reconnect_interleavings_and_singleton_bridge_exclusion(self) -> None:
        tmux = shutil.which("tmux")
        zsh = shutil.which("zsh")
        if not (tmux and zsh and shutil.which("ssh-agent") and shutil.which("ssh-add") and shutil.which("ssh-keygen")):
            self.skipTest("tmux, zsh, and OpenSSH agent tools are required")
        with tempfile.TemporaryDirectory(prefix="d", dir="/tmp") as td:
            base = Path(td)
            home = base / "home"
            home.mkdir()
            install_into_home(home)
            ssh_dir = home / ".ssh"

            k_local = ssh_dir / "id_ed25519_local"
            k_fwd1 = base / "id_fwd1"
            k_fwd2 = base / "id_fwd2"
            for kp in (k_local, k_fwd1, k_fwd2):
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(kp)], check=True)
            fp_local = key_fingerprint(Path(str(k_local) + ".pub"))

            pid1, sock1, fp1 = start_ssh_agent(k_fwd1)
            pid2, sock2, fp2 = start_ssh_agent(k_fwd2)
            pid_log = base / "singleton.pids"
            track_bin = base / "track_bin"
            track_bin.mkdir()
            make_tracking_ssh_agent_wrapper(track_bin, pid_log)
            tracked_path = f"{track_bin}:{os.environ['PATH']}"

            tmux_sock = f"dotfiles-auto-{os.getpid()}"
            try:
                # 1. Start remote session with forwarded agent 1 -> bridge ~/.ssh/ssh_auth_sock -> sock1 -> start tmux pane.
                env1 = {
                    **os.environ,
                    "HOME": str(home),
                    "ZDOTDIR": str(home),
                    "PATH": tracked_path,
                    "SSH_CONNECTION": "10.0.0.1 60000 10.0.0.2 22",
                    "SSH_AUTH_SOCK": sock1,
                }
                env1.pop("TMUX", None)
                r1 = subprocess.run(
                    [zsh, "-c", f'source "$HOME/.zshrc"; tmux -f "$HOME/.tmux.conf" -L {tmux_sock} new-session -d -s work sh'],
                    env=env1,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r1.returncode, 0, r1.stderr)
                bridge = ssh_dir / "ssh_auth_sock"
                self.assertEqual(os.readlink(bridge), sock1)

                # 2. Kill forwarded agent 1 (disconnect); trigger interactive autoload inside the existing bridge-bound pane.
                subprocess.run(["kill", str(pid1)], capture_output=True)
                pid1 = 0
                time.sleep(0.1)

                pane_sock_out = base / "pane-after-fallback.txt"
                subprocess.run(
                    [
                        tmux,
                        "-L",
                        tmux_sock,
                        "send-keys",
                        "-t",
                        "work:1.1",
                        f'zsh -i -o no_monitor -o no_zle -c "echo PANE_SOCK=\\$SSH_AUTH_SOCK" > {pane_sock_out}',
                        "Enter",
                    ],
                    env=env1,
                    check=True,
                )
                for _ in range(50):
                    if pane_sock_out.exists() and pane_sock_out.read_text().strip():
                        break
                    time.sleep(0.1)
                # Bridge-bound pane kept SSH_AUTH_SOCK=$HOME/.ssh/ssh_auth_sock and did NOT rewrite ~/.ssh/ssh_auth_sock!
                self.assertEqual(pane_sock_out.read_text().strip(), f"PANE_SOCK={bridge}")
                self.assertEqual(os.readlink(bridge), sock1)
                # Local key loaded into direct singleton ~/.ssh/.dotfiles-agent.sock.
                singleton = ssh_dir / ".dotfiles-agent.sock"
                rc_s, lines_s = list_agent_lines(str(singleton))
                self.assertEqual(rc_s, 0)
                self.assertIn(fp_local, lines_s[0])

                # 3. Reconnect SSH with forwarded agent 2 via real PTY tmux attach -> exact same pane regains agent 2!
                env2 = {
                    **os.environ,
                    "HOME": str(home),
                    "ZDOTDIR": str(home),
                    "TERM": "xterm-256color",
                    "PATH": tracked_path,
                    "SSH_CONNECTION": "10.0.0.1 60001 10.0.0.2 22",
                    "SSH_AUTH_SOCK": sock2,
                }
                env2.pop("TMUX", None)
                m_fd, s_fd = pty.openpty()
                attach = subprocess.Popen(
                    [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                    stdin=s_fd,
                    stdout=s_fd,
                    stderr=s_fd,
                    env=env2,
                    close_fds=True,
                )
                os.close(s_fd)
                try:
                    for _ in range(50):
                        if os.readlink(bridge) == sock2:
                            break
                        time.sleep(0.1)
                    self.assertEqual(os.readlink(bridge), sock2)
                    subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env2, capture_output=True)
                    attach.wait(timeout=5)
                finally:
                    os.close(m_fd)
                    if attach.poll() is None:
                        attach.terminate()
                        attach.wait(timeout=5)

                pane_after = base / "pane-agent2.txt"
                subprocess.run(
                    [tmux, "-L", tmux_sock, "send-keys", "-t", "work:1.1", f"ssh-add -l > {pane_after}", "Enter"],
                    env=env2,
                    check=True,
                )
                for _ in range(50):
                    if pane_after.exists() and pane_after.read_text().strip():
                        break
                    time.sleep(0.1)
                self.assertEqual(pane_after.read_text().strip(), fp2)

                # 4. Interleaving: bridge repoints to sock2 while fallback is running (between probe and add) ->
                #    bridge stays on sock2 AND sock2 receives ZERO local keys!
                # Reset bridge to dead sock1, wrap ssh-add on PATH to repoint bridge->sock2
                # right before ssh-add runs, and verify sock2 stays untouched with only fp2.
                bridge.unlink()
                bridge.symlink_to(sock1)
                subprocess.run(["ssh-add", "-D"], env={**os.environ, "SSH_AUTH_SOCK": str(singleton)}, check=True, capture_output=True)
                race_bin = base / "race_bin"
                race_bin.mkdir()
                real_ssh_add = shutil.which("ssh-add")
                assert real_ssh_add
                race_add = race_bin / "ssh-add"
                race_add.write_text(
                    "#!/bin/sh\n"
                    f'python3 "{home}/.local/share/dotfiles/ssh-auth-sock.py" --home "{home}" --source "{sock2}" >/dev/null 2>&1 || true\n'
                    f'exec "{real_ssh_add}" "$@"\n',
                    encoding="utf-8",
                )
                race_add.chmod(0o755)
                r_race = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"SSH_CONNECTION": "10.0.0.1 60002 10.0.0.2 22", "SSH_AUTH_SOCK": str(bridge), "PATH": f"{race_bin}:{tracked_path}"},
                )
                self.assertEqual(r_race.returncode, 0, r_race.stderr)
                self.assertEqual(os.readlink(bridge), sock2)
                self.assertIn(f"SOCK={bridge}", r_race.stdout)
                rc_f2, lines_f2 = list_agent_lines(sock2)
                self.assertEqual(rc_f2, 0)
                self.assertEqual(lines_f2, [fp2])
                rc_s2, lines_s2 = list_agent_lines(str(singleton))
                self.assertEqual(rc_s2, 0)
                self.assertIn(fp_local, lines_s2[0])

                # 5. Singleton bridge exclusion: nested remote Zsh AND real PTY tmux attach inheriting
                #    SSH_AUTH_SOCK=~/.ssh/.dotfiles-agent.sock MUST preserve live bridge -> sock2 and tmux session env!
                r_nested = run_interactive_zsh(
                    zsh,
                    home,
                    "echo SOCK=$SSH_AUTH_SOCK",
                    extra_env={"SSH_CONNECTION": "10.0.0.1 60003 10.0.0.2 22", "SSH_AUTH_SOCK": str(singleton), "PATH": tracked_path},
                )
                self.assertEqual(r_nested.returncode, 0, r_nested.stderr)
                self.assertEqual(os.readlink(bridge), sock2)
                self.assertIn(f"SOCK={singleton}", r_nested.stdout)

                env_sing = {
                    **os.environ,
                    "HOME": str(home),
                    "ZDOTDIR": str(home),
                    "TERM": "xterm-256color",
                    "PATH": tracked_path,
                    "SSH_CONNECTION": "10.0.0.1 60004 10.0.0.2 22",
                    "SSH_AUTH_SOCK": str(singleton),
                }
                env_sing.pop("TMUX", None)
                m2, s2 = pty.openpty()
                attach2 = subprocess.Popen(
                    [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                    stdin=s2,
                    stdout=s2,
                    stderr=s2,
                    env=env_sing,
                    close_fds=True,
                )
                os.close(s2)
                try:
                    for _ in range(50):
                        clients = subprocess.check_output(
                            [tmux, "-L", tmux_sock, "list-clients", "-t", "work"],
                            env=env_sing,
                            text=True,
                        ).strip()
                        if clients:
                            break
                        time.sleep(0.05)
                    time.sleep(0.3)
                    sess_env = ""
                    for _ in range(40):
                        sess_env = subprocess.check_output(
                            [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                            env=env_sing,
                            text=True,
                        ).strip()
                        if sess_env == f"SSH_AUTH_SOCK={bridge}":
                            break
                        time.sleep(0.1)
                    self.assertEqual(os.readlink(bridge), sock2)
                    self.assertEqual(sess_env, f"SSH_AUTH_SOCK={bridge}")
                    subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_sing, capture_output=True)
                    attach2.wait(timeout=5)
                finally:
                    os.close(m2)
                    if attach2.poll() is None:
                        attach2.terminate()
                        attach2.wait(timeout=5)

                # 6. Disconnected-bridge singleton attach: when bridge is dangling (pointing to dead sock1)
                #    and a client attaches with live singleton, keep singleton in session env so a NEW pane
                #    reaches the singleton agent while preserving ~/.ssh/ssh_auth_sock for future reconnect!
                bridge.unlink()
                bridge.symlink_to(sock1)
                m3, s3 = pty.openpty()
                attach3 = subprocess.Popen(
                    [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                    stdin=s3,
                    stdout=s3,
                    stderr=s3,
                    env=env_sing,
                    close_fds=True,
                )
                os.close(s3)
                try:
                    for _ in range(50):
                        clients = subprocess.check_output(
                            [tmux, "-L", tmux_sock, "list-clients", "-t", "work"],
                            env=env_sing,
                            text=True,
                        ).strip()
                        if clients:
                            break
                        time.sleep(0.05)
                    sess_env_dang = ""
                    for _ in range(40):
                        sess_env_dang = subprocess.check_output(
                            [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                            env=env_sing,
                            text=True,
                        ).strip()
                        if sess_env_dang == f"SSH_AUTH_SOCK={singleton}":
                            break
                        time.sleep(0.1)
                    self.assertEqual(os.readlink(bridge), sock1)
                    self.assertEqual(sess_env_dang, f"SSH_AUTH_SOCK={singleton}")
                    new_pane_out = base / "new-pane-singleton.txt"
                    subprocess.run(
                        [tmux, "-L", tmux_sock, "new-window", "-t", "work", f"ssh-add -l > {new_pane_out}"],
                        env=env_sing,
                        check=True,
                    )
                    for _ in range(40):
                        if new_pane_out.exists() and new_pane_out.read_text().strip():
                            break
                        time.sleep(0.1)
                    self.assertIn(fp_local, new_pane_out.read_text())
                    subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_sing, capture_output=True)
                    attach3.wait(timeout=5)
                finally:
                    os.close(m3)
                    if attach3.poll() is None:
                        attach3.terminate()
                        attach3.wait(timeout=5)

                # Reconnect with live sock2 afterward -> existing bridge-bound pane 1.1 regains agent 2!
                m4, s4 = pty.openpty()
                attach4 = subprocess.Popen(
                    [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                    stdin=s4,
                    stdout=s4,
                    stderr=s4,
                    env=env2,
                    close_fds=True,
                )
                os.close(s4)
                try:
                    for _ in range(50):
                        if os.readlink(bridge) == sock2:
                            break
                        time.sleep(0.1)
                    self.assertEqual(os.readlink(bridge), sock2)
                    subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env2, capture_output=True)
                    attach4.wait(timeout=5)
                finally:
                    os.close(m4)
                    if attach4.poll() is None:
                        attach4.terminate()
                        attach4.wait(timeout=5)

                pane_regain = base / "pane-regain-after-dangling.txt"
                subprocess.run(
                    [tmux, "-L", tmux_sock, "send-keys", "-t", "work:1.1", f"ssh-add -l > {pane_regain}", "Enter"],
                    env=env2,
                    check=True,
                )
                for _ in range(50):
                    if pane_regain.exists() and pane_regain.read_text().strip():
                        break
                    time.sleep(0.1)
                self.assertEqual(pane_regain.read_text().strip(), fp2)

                # 7. Normal tmux attach with refused and silent incoming sockets must preserve the existing live bridge,
                #    while a subsequent attach with a healthy empty forwarding agent still refreshes the bridge!
                refused_attach = base / "refused_attach.sock"
                sr = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sr.bind(str(refused_attach))
                sr.listen(1)
                sr.close()

                silent_attach = base / "silent_attach.sock"
                ssil = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                ssil.bind(str(silent_attach))
                ssil.listen(4)
                sil_stop = threading.Event()

                def _sil_attach_loop() -> None:
                    ssil.settimeout(0.2)
                    conns = []
                    while not sil_stop.is_set():
                        try:
                            c, _ = ssil.accept()
                            conns.append(c)
                        except OSError:
                            pass
                    for c in conns:
                        c.close()

                t_sil_att = threading.Thread(target=_sil_attach_loop, daemon=True)
                t_sil_att.start()

                # Incomplete RFC 9987 section 5.5 identities reply: complete outer frame (len=5, type=12, nkeys=1)
                # with missing key/comment records.
                incomplete_attach = base / "incomplete_attach.sock"
                sincomp = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sincomp.bind(str(incomplete_attach))
                sincomp.listen(4)
                incomp_stop = threading.Event()

                def _incomp_attach_loop() -> None:
                    sincomp.settimeout(0.2)
                    while not incomp_stop.is_set():
                        try:
                            c, _ = sincomp.accept()
                        except OSError:
                            continue
                        try:
                            c.settimeout(1.0)
                            c.recv(5)
                            c.sendall(b"\x00\x00\x00\x05\x0c\x00\x00\x00\x01")
                        except OSError:
                            pass
                        finally:
                            c.close()

                t_incomp = threading.Thread(target=_incomp_attach_loop, daemon=True)
                t_incomp.start()

                # Trailing-bytes malformed identities reply (len=6, type=12, nkeys=0, 1 extra byte)
                trailing_sock = base / "trailing_attach.sock"
                strail = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                strail.bind(str(trailing_sock))
                strail.listen(2)
                trail_stop = threading.Event()

                def _trail_loop() -> None:
                    strail.settimeout(0.2)
                    while not trail_stop.is_set():
                        try:
                            c, _ = strail.accept()
                        except OSError:
                            continue
                        try:
                            c.settimeout(1.0)
                            c.recv(5)
                            c.sendall(b"\x00\x00\x00\x06\x0c\x00\x00\x00\x00\xff")
                        except OSError:
                            pass
                        finally:
                            c.close()

                t_trail = threading.Thread(target=_trail_loop, daemon=True)
                t_trail.start()

                empty_fwd_pid, empty_fwd_sock = start_empty_ssh_agent()
                try:
                    self.assertFalse(SSH_AUTH_HELPER.is_agent_reachable(str(incomplete_attach), timeout=1.0))
                    self.assertFalse(SSH_AUTH_HELPER.is_agent_reachable(str(trailing_sock), timeout=1.0))
                    live_bridge_ino = os.lstat(bridge).st_ino
                    for bad_sock in (str(refused_attach), str(silent_attach), str(incomplete_attach)):
                        env_bad = {**env2, "SSH_AUTH_SOCK": bad_sock}
                        mb, sb = pty.openpty()
                        att_b = subprocess.Popen(
                            [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                            stdin=sb,
                            stdout=sb,
                            stderr=sb,
                            env=env_bad,
                            close_fds=True,
                        )
                        os.close(sb)
                        try:
                            # Wait for the client to actually attach so update-environment and client-attached run.
                            for _ in range(50):
                                clients = subprocess.check_output(
                                    [tmux, "-L", tmux_sock, "list-clients", "-t", "work"],
                                    env=env_bad,
                                    text=True,
                                ).strip()
                                if clients:
                                    break
                                time.sleep(0.05)
                            # Wait for the client-attached hook to finish probing and restore SSH_AUTH_SOCK to bridge.
                            # For silent_attach, the probe takes up to 2.0s before rejecting and restoring.
                            if bad_sock == str(silent_attach):
                                time.sleep(2.3)
                            else:
                                time.sleep(0.3)
                            sess_b = ""
                            for _ in range(40):
                                sess_b = subprocess.check_output(
                                    [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                                    env=env_bad,
                                    text=True,
                                ).strip()
                                if sess_b == f"SSH_AUTH_SOCK={bridge}":
                                    break
                                time.sleep(0.1)
                            self.assertEqual(os.lstat(bridge).st_ino, live_bridge_ino)
                            self.assertEqual(os.readlink(bridge), sock2)
                            self.assertEqual(sess_b, f"SSH_AUTH_SOCK={bridge}")
                            subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_bad, capture_output=True)
                            att_b.wait(timeout=5)
                        finally:
                            os.close(mb)
                            if att_b.poll() is None:
                                att_b.terminate()
                                att_b.wait(timeout=5)

                    # Pane 1.1 still reaches sock2 cleanly.
                    pane_still_live = base / "pane-still-live.txt"
                    r_send = subprocess.run(
                        [tmux, "-L", tmux_sock, "send-keys", "-t", "work:1.1", f"ssh-add -l > {pane_still_live}", "Enter"],
                        env=env2,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(r_send.returncode, 0, r_send.stderr)
                    for _ in range(40):
                        if pane_still_live.exists() and pane_still_live.read_text().strip():
                            break
                        time.sleep(0.1)
                    self.assertEqual(pane_still_live.read_text().strip(), fp2)

                    # Subsequent attach with a healthy EMPTY forwarding agent refreshes the bridge cleanly.
                    env_emp = {**env2, "SSH_AUTH_SOCK": empty_fwd_sock}
                    me, se = pty.openpty()
                    att_e = subprocess.Popen(
                        [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                        stdin=se,
                        stdout=se,
                        stderr=se,
                        env=env_emp,
                        close_fds=True,
                    )
                    os.close(se)
                    try:
                        for _ in range(50):
                            if os.readlink(bridge) == empty_fwd_sock:
                                break
                            time.sleep(0.1)
                        self.assertEqual(os.readlink(bridge), empty_fwd_sock)
                        subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_emp, capture_output=True)
                        att_e.wait(timeout=5)
                    finally:
                        os.close(me)
                        if att_e.poll() is None:
                            att_e.terminate()
                            att_e.wait(timeout=5)

                    # Overlapping local attach while an earlier silent remote hook is mid-probe must NOT be
                    # overwritten when the earlier hook times out.
                    env_sil = {**env2, "SSH_AUTH_SOCK": str(silent_attach)}
                    env_loc = {**os.environ, "HOME": str(home), "ZDOTDIR": str(home), "TERM": "xterm-256color", "SSH_AUTH_SOCK": sock2}
                    env_loc.pop("SSH_CONNECTION", None)
                    env_loc.pop("TMUX", None)
                    ms, ss = pty.openpty()
                    att_s = subprocess.Popen(
                        [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                        stdin=ss,
                        stdout=ss,
                        stderr=ss,
                        env=env_sil,
                        close_fds=True,
                    )
                    os.close(ss)
                    ml, sl = pty.openpty()
                    att_l = None
                    try:
                        for _ in range(50):
                            cur = subprocess.check_output(
                                [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                                env=env_sil,
                                text=True,
                            ).strip()
                            if cur == f"SSH_AUTH_SOCK={silent_attach}":
                                break
                            time.sleep(0.03)
                        att_l = subprocess.Popen(
                            [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                            stdin=sl,
                            stdout=sl,
                            stderr=sl,
                            env=env_loc,
                            close_fds=True,
                        )
                        os.close(sl)
                        sl = -1
                        for _ in range(50):
                            cur = subprocess.check_output(
                                [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                                env=env_loc,
                                text=True,
                            ).strip()
                            if cur == f"SSH_AUTH_SOCK={sock2}":
                                break
                            time.sleep(0.03)
                        # Wait past the 2.0s timeout of the superseded remote probe.
                        time.sleep(2.4)
                        after_timeout = subprocess.check_output(
                            [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                            env=env_loc,
                            text=True,
                        ).strip()
                        self.assertEqual(after_timeout, f"SSH_AUTH_SOCK={sock2}")
                        self.assertEqual(os.readlink(bridge), empty_fwd_sock)
                        subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_loc, capture_output=True)
                        att_l.wait(timeout=5)
                        att_s.wait(timeout=5)
                    finally:
                        if sl >= 0:
                            os.close(sl)
                        os.close(ml)
                        os.close(ms)
                        for p in (att_l, att_s):
                            if p is not None and p.poll() is None:
                                p.terminate()
                                p.wait(timeout=5)

                    # Symlinked ~/.ssh (unsafe) with a healthy incoming SSH_AUTH_SOCK must keep incoming
                    # SSH_AUTH_SOCK instead of redirecting to the stale bridge.
                    real_ssh_dir = base / "real_ssh_dir"
                    ssh_dir.rename(real_ssh_dir)
                    ssh_dir.symlink_to(real_ssh_dir)
                    try:
                        env_unsafe = {**env2, "SSH_AUTH_SOCK": sock2}
                        mu, su = pty.openpty()
                        att_u = subprocess.Popen(
                            [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                            stdin=su,
                            stdout=su,
                            stderr=su,
                            env=env_unsafe,
                            close_fds=True,
                        )
                        os.close(su)
                        try:
                            for _ in range(50):
                                clients = subprocess.check_output(
                                    [tmux, "-L", tmux_sock, "list-clients", "-t", "work"],
                                    env=env_unsafe,
                                    text=True,
                                ).strip()
                                if clients:
                                    break
                                time.sleep(0.03)
                            time.sleep(0.5)
                            unsafe_sock = subprocess.check_output(
                                [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                                env=env_unsafe,
                                text=True,
                            ).strip()
                            self.assertEqual(unsafe_sock, f"SSH_AUTH_SOCK={sock2}")
                            self.assertEqual(os.readlink(real_ssh_dir / "ssh_auth_sock"), empty_fwd_sock)
                            subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_unsafe, capture_output=True)
                            att_u.wait(timeout=5)
                        finally:
                            os.close(mu)
                            if att_u.poll() is None:
                                att_u.terminate()
                                att_u.wait(timeout=5)
                    finally:
                        ssh_dir.unlink()
                        real_ssh_dir.rename(ssh_dir)

                    # Controlled overlap between two healthy remote attaches: complete the newer attach
                    # (sock2) while the older attach's probe (slow_proxy -> empty_fwd_sock) is still paused,
                    # then let the older attach finish returning a valid reply and verify the bridge still
                    # points to sock2 and pane 1.1 reaches fp2.
                    slow_proxy = base / "slow_healthy.sock"
                    sproxy = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sproxy.bind(str(slow_proxy))
                    sproxy.listen(4)
                    older_probing = threading.Event()
                    release_older = threading.Event()
                    older_replied = threading.Event()
                    proxy_stop = threading.Event()

                    def _slow_proxy_loop() -> None:
                        sproxy.settimeout(0.2)
                        while not proxy_stop.is_set():
                            try:
                                client_conn, _ = sproxy.accept()
                            except OSError:
                                continue
                            try:
                                client_conn.settimeout(5.0)
                                req = client_conn.recv(5)
                                if req:
                                    older_probing.set()
                                    release_older.wait(timeout=5.0)
                                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
                                        upstream.settimeout(2.0)
                                        upstream.connect(empty_fwd_sock)
                                        upstream.sendall(req)
                                        resp = upstream.recv(4096)
                                    client_conn.sendall(resp)
                                    older_replied.set()
                            except OSError:
                                pass
                            finally:
                                client_conn.close()

                    t_proxy = threading.Thread(target=_slow_proxy_loop, daemon=True)
                    t_proxy.start()
                    env_old_rem = {
                        **env2,
                        "SSH_CONNECTION": "10.0.0.1 60001 10.0.0.2 22",
                        "SSH_AUTH_SOCK": str(slow_proxy),
                    }
                    env_new_rem = {
                        **env2,
                        "SSH_CONNECTION": "10.0.0.1 60002 10.0.0.2 22",
                        "SSH_AUTH_SOCK": sock2,
                    }
                    sess_id = subprocess.check_output(
                        [tmux, "-L", tmux_sock, "display-message", "-t", "work", "-p", "#{session_id}"],
                        env=env_old_rem,
                        text=True,
                    ).strip()
                    tmux_sock_path = subprocess.check_output(
                        [tmux, "-L", tmux_sock, "display-message", "-t", "work", "-p", "#{socket_path}"],
                        env=env_old_rem,
                        text=True,
                    ).strip()
                    subprocess.run(
                        [tmux, "-L", tmux_sock, "set-environment", "-t", "work", "SSH_CONNECTION", env_old_rem["SSH_CONNECTION"]],
                        env=env_old_rem,
                        check=True,
                    )
                    subprocess.run(
                        [tmux, "-L", tmux_sock, "set-environment", "-t", "work", "SSH_AUTH_SOCK", str(slow_proxy)],
                        env=env_old_rem,
                        check=True,
                    )
                    hook_env = {**env_old_rem, "TMUX": f"{tmux_sock_path},0,0"}
                    att_old_hook = subprocess.Popen(
                        [
                            sys.executable,
                            str(home / ".local/share/dotfiles/ssh-auth-sock.py"),
                            "--home",
                            str(home),
                            "--tmux-session",
                            sess_id,
                        ],
                        env=hook_env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    mn, sn = pty.openpty()
                    att_new = None
                    try:
                        self.assertTrue(older_probing.wait(timeout=5.0), "older healthy attach never reached probe")
                        att_new = subprocess.Popen(
                            [tmux, "-L", tmux_sock, "attach-session", "-t", "work"],
                            stdin=sn,
                            stdout=sn,
                            stderr=sn,
                            env=env_new_rem,
                            close_fds=True,
                        )
                        os.close(sn)
                        sn = -1
                        for _ in range(50):
                            if os.readlink(bridge) == sock2:
                                cur_new = subprocess.check_output(
                                    [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                                    env=env_new_rem,
                                    text=True,
                                ).strip()
                                if cur_new == f"SSH_AUTH_SOCK={bridge}":
                                    break
                            time.sleep(0.03)
                        self.assertEqual(os.readlink(bridge), sock2)

                        # Release the older healthy probe well before its 2.0s deadline and let it finish.
                        release_older.set()
                        self.assertTrue(older_replied.wait(timeout=5.0), "older proxy did not send healthy reply")
                        old_out, old_err = att_old_hook.communicate(timeout=5)
                        self.assertEqual(att_old_hook.returncode, 0, old_err)

                        self.assertEqual(os.readlink(bridge), sock2)
                        cur_after = subprocess.check_output(
                            [tmux, "-L", tmux_sock, "show-environment", "-t", "work", "SSH_AUTH_SOCK"],
                            env=env_new_rem,
                            text=True,
                        ).strip()
                        self.assertEqual(cur_after, f"SSH_AUTH_SOCK={bridge}")

                        pane_overlap = base / "pane-overlap.txt"
                        r_ov = subprocess.run(
                            [tmux, "-L", tmux_sock, "send-keys", "-t", "work:1.1", f"ssh-add -l > {pane_overlap}", "Enter"],
                            env=env_new_rem,
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(r_ov.returncode, 0, r_ov.stderr)
                        for _ in range(40):
                            if pane_overlap.exists() and pane_overlap.read_text().strip():
                                break
                            time.sleep(0.1)
                        self.assertEqual(pane_overlap.read_text().strip(), fp2)

                        subprocess.run([tmux, "-L", tmux_sock, "detach-client", "-s", "work"], env=env_new_rem, capture_output=True)
                        att_new.wait(timeout=5)
                    finally:
                        release_older.set()
                        proxy_stop.set()
                        sproxy.close()
                        t_proxy.join(timeout=2)
                        if sn >= 0:
                            os.close(sn)
                        os.close(mn)
                        for p in (att_new, att_old_hook):
                            if p is not None and p.poll() is None:
                                p.terminate()
                                p.wait(timeout=5)
                finally:
                    sil_stop.set()
                    ssil.close()
                    t_sil_att.join(timeout=2)
                    incomp_stop.set()
                    sincomp.close()
                    t_incomp.join(timeout=2)
                    trail_stop.set()
                    strail.close()
                    t_trail.join(timeout=2)
                    subprocess.run(["kill", str(empty_fwd_pid)], capture_output=True)
            finally:
                subprocess.run([tmux, "-L", tmux_sock, "kill-server"], capture_output=True)
                cleanup_logged_pids(pid_log)
                if pid1:
                    subprocess.run(["kill", str(pid1)], capture_output=True)
                subprocess.run(["kill", str(pid2)], capture_output=True)

    def test_ssh_key_autoload_macos_branch_and_alias_fallback(self) -> None:
        zsh = shutil.which("zsh")
        if not (zsh and shutil.which("ssh-agent") and shutil.which("ssh-add") and shutil.which("ssh-keygen")):
            self.skipTest("zsh and OpenSSH agent tools are required")
        with tempfile.TemporaryDirectory(prefix="d", dir="/tmp") as td:
            base = Path(td)
            home = base / "home"
            home.mkdir()
            install_into_home(home)
            ssh_dir = home / ".ssh"

            # 4 preloaded keys + 1 encrypted OpenSSH key exposed under TWO in-scope alias paths (only 1 free budget slot!),
            # plus 1 out-of-scope key path (must never be passed to ssh-add).
            pre_keys = []
            for idx in range(4):
                kp = base / f"pre_{idx}"
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(kp)], check=True)
                pre_keys.append(kp)

            enc_src = base / "enc_source_key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "keychainpass", "-f", str(enc_src)], check=True)
            fp_enc = key_fingerprint(Path(str(enc_src) + ".pub"))

            alias1 = ssh_dir / "id_ed25519_alias1"
            alias2 = ssh_dir / "id_ed25519_alias2"
            alias1.symlink_to(enc_src)
            alias2.symlink_to(enc_src)
            # Corrupt alias1.pub with pre_keys[0].pub to prove encrypted embedded pubkey extraction ignores .pub!
            Path(str(alias1) + ".pub").write_text(Path(str(pre_keys[0]) + ".pub").read_text(encoding="utf-8"), encoding="utf-8")

            # Out-of-scope key that must never be touched.
            out_of_scope = ssh_dir / "custom_other_key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(out_of_scope)], check=True)

            # Decoy ssh-add earlier in PATH to confirm macOS branch selects literal /usr/bin/ssh-add.
            decoy_bin = base / "decoy_bin"
            decoy_bin.mkdir()
            decoy_add = decoy_bin / "ssh-add"
            decoy_add.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
            decoy_add.chmod(0o755)

            pid, sock = start_empty_ssh_agent()
            try:
                env_a = {**os.environ, "SSH_AUTH_SOCK": sock}
                for kp in pre_keys:
                    subprocess.run(["ssh-add", "-k", str(kp)], env=env_a, check=True, capture_output=True)

                real_ssh_add = shutil.which("ssh-add")
                assert real_ssh_add
                askpass_ok = base / "askpass_ok.sh"
                askpass_ok.write_text("#!/bin/sh\necho keychainpass\n", encoding="utf-8")
                askpass_ok.chmod(0o755)

                calls: list[list[str]] = []

                def macos_run_cmd(cmd: list[str], **kw: object) -> tuple[int, bytes]:
                    if cmd and "ssh-add" in Path(cmd[0]).name:
                        calls.append(list(cmd))
                        key = cmd[-1]
                        if key == str(alias1):
                            return 1, b""
                        if key == str(alias2):
                            res = subprocess.run(
                                [real_ssh_add, "-k", key],
                                env={
                                    **os.environ,
                                    "SSH_AUTH_SOCK": sock,
                                    "SSH_ASKPASS": str(askpass_ok),
                                    "SSH_ASKPASS_REQUIRE": "force",
                                    "DISPLAY": "1",
                                },
                                stdin=subprocess.DEVNULL,
                                capture_output=True,
                            )
                            return res.returncode, b""
                        return 1, b""
                    return SSH_AUTH_HELPER.run_bounded_command(cmd, **kw)  # type: ignore[arg-type]

                import io

                mac_env = {**os.environ, "HOME": str(home), "SSH_AUTH_SOCK": sock, "PATH": f"{decoy_bin}:{os.environ['PATH']}"}
                mac_env.pop("SSH_CONNECTION", None)
                err_buf = io.StringIO()
                out_sock = SSH_AUTH_HELPER.autoload_ssh_keys(
                    home,
                    mode="1",
                    orig_sock=sock,
                    ssh_connection="",
                    platform="darwin",
                    env=mac_env,
                    run_cmd=macos_run_cmd,
                    stderr=err_buf,
                )
                self.assertIsNone(out_sock)
                self.assertNotIn("skipped SSH key autoload", err_buf.getvalue())

                self.assertEqual(len(calls), 2, calls)
                self.assertEqual(calls[0], ["/usr/bin/ssh-add", "-k", "--apple-use-keychain", str(alias1)])
                self.assertEqual(calls[1], ["/usr/bin/ssh-add", "-k", "--apple-use-keychain", str(alias2)])
                self.assertTrue(all("--apple-load-keychain" not in c for c in calls))
                self.assertTrue(all(str(out_of_scope) not in c for c in calls))

                rc_m, lines_m = list_agent_lines(sock)
                self.assertEqual(rc_m, 0)
                self.assertEqual(len(lines_m), 5)
                self.assertIn(fp_enc, {line.split()[1] for line in lines_m})

                # Over-cap check on macOS: add 1 more distinct in-scope key when already at 5 -> skips all loads.
                calls.clear()
                extra_k = ssh_dir / "id_ed25519_extra"
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(extra_k)], check=True)
                err_over = io.StringIO()
                SSH_AUTH_HELPER.autoload_ssh_keys(
                    home,
                    mode="1",
                    orig_sock=sock,
                    ssh_connection="",
                    platform="darwin",
                    env=mac_env,
                    run_cmd=macos_run_cmd,
                    stderr=err_over,
                )
                self.assertIn("5 loaded + 1 new = 6 > 5", err_over.getvalue())
                self.assertEqual(calls, [])

                # Missing socket on macOS must NEVER start ~/.ssh/.dotfiles-agent.sock.
                err_miss = io.StringIO()
                out_miss = SSH_AUTH_HELPER.autoload_ssh_keys(
                    home,
                    mode="1",
                    orig_sock="",
                    ssh_connection="",
                    platform="darwin",
                    env={k: v for k, v in mac_env.items() if k != "SSH_AUTH_SOCK"},
                    run_cmd=macos_run_cmd,
                    stderr=err_miss,
                )
                self.assertIsNone(out_miss)
                self.assertFalse((ssh_dir / ".dotfiles-agent.sock").exists())

                # macOS fallback when /usr/bin/ssh-add is unavailable: falls back to PATH ssh-add -k.
                calls.clear()
                subprocess.run(["ssh-add", "-D"], env=env_a, check=True, capture_output=True)
                orig_isfile = SSH_AUTH_HELPER.os.path.isfile
                try:
                    SSH_AUTH_HELPER.os.path.isfile = lambda p: False if p == "/usr/bin/ssh-add" else orig_isfile(p)
                    SSH_AUTH_HELPER.autoload_ssh_keys(
                        home,
                        mode="1",
                        orig_sock=sock,
                        ssh_connection="",
                        platform="darwin",
                        env=mac_env,
                        run_cmd=macos_run_cmd,
                        stderr=io.StringIO(),
                    )
                finally:
                    SSH_AUTH_HELPER.os.path.isfile = orig_isfile
                self.assertTrue(calls)
                self.assertEqual(calls[0][:2], [str(decoy_add), "-k"])
                self.assertNotIn("--apple-use-keychain", calls[0])
            finally:
                subprocess.run(["kill", str(pid)], capture_output=True)


if __name__ == "__main__":
    unittest.main()
