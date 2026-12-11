from __future__ import annotations

import importlib.util
import os
import pty
import shutil
import socket
import subprocess
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
