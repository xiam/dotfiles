from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
GENERATED = (
    "config/.vimrc",
    "config/.tmux.conf",
    "config/.zshrc",
    "config/.gitconfig",
    "config/.gitconfig.modern",
    "config/.ssh/config",
    "config/.vim/colors/dotfiles.vim",
    "config/.config/btop/themes/dotfiles.theme",
    "config/.config/htop/htoprc",
    "config/.config/procps/toprc",
    "config/.config/ghostty/themes/dotfiles",
    "config/.config/ghostty/config",
    "exports/windows-terminal-color-scheme.json",
    "exports/windows/.gitconfig",
    "exports/windows/.gitconfig.modern",
    "exports/windows/ssh_config",
    "exports/windows/_vimrc",
    "exports/windows/Microsoft.PowerShell_profile.ps1",
)


def run(*args: str, env: dict[str, str] | None = None, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True)


class RenderAndInstallTests(unittest.TestCase):
    def test_templates_are_fresh_and_bindings_are_preserved(self) -> None:
        generated_paths = [ROOT / relative for relative in GENERATED]
        before = {path: path.read_bytes() for path in generated_paths}
        result = run(sys.executable, "scripts/render.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, {path: path.read_bytes() for path in generated_paths})

        vim = (ROOT / "config/.vimrc").read_text()
        tmux = (ROOT / "config/.tmux.conf").read_text()
        zsh = (ROOT / "config/.zshrc").read_text()
        gitconfig = (ROOT / "config/.gitconfig").read_text()
        ssh_config = (ROOT / "config/.ssh/config").read_text()
        ghostty = (ROOT / "config/.config/ghostty/config").read_text()
        htoprc = (ROOT / "config/.config/htop/htoprc").read_text()

        for binding in (
            'let mapleader = " "',
            "nnoremap <C-T> :tabnew<CR>:e .<CR>",
            "nnoremap <C-P> :tabprev<CR>",
            "nnoremap <C-N> :tabnext<CR>",
            r"nnoremap <C-W>\| :vsplit .<CR>",
            r"nnoremap <C-W>- :split .<CR>",
            "nnoremap <C-h> <C-W>h",
            "nnoremap <C-j> <C-W>j",
            "nnoremap <C-k> <C-W>k",
            "nnoremap <C-l> <C-W>l",
            "nnoremap <C-Q> :q<CR>",
            "inoremap jk <Esc>",
            "nnoremap <leader>w :w<CR>",
            "nnoremap <leader>/ :nohlsearch<CR>",
            'nnoremap <leader>ap :%d _<CR>"0P',
        ):
            self.assertIn(binding, vim)
        self.assertNotIn("scripts/python.sh", vim)

        for binding in (
            "set -g prefix C-b",
            "set -s set-clipboard on",
            "bind | split-window -h -c",
            "bind - split-window -v -c",
            "bind '\"' split-window -v -c",
            "bind % split-window -h -c",
            "bind r source-file",
            "bind h select-pane -L",
            "bind j select-pane -D",
            "bind k select-pane -U",
            "bind l select-pane -R",
            "bind -n M-h select-pane -L",
            "bind -n M-j select-pane -D",
            "bind -n M-k select-pane -U",
            "bind -n M-l select-pane -R",
            "bind -n M-Left select-pane -L",
            "bind -n M-Right select-pane -R",
            "bind -n M-Up select-pane -U",
            "bind -n M-Down select-pane -D",
            "bind -r H resize-pane -L 5",
            "bind -r J resize-pane -D 5",
            "bind -r K resize-pane -U 5",
            "bind -r L resize-pane -R 5",
            *[f"bind -n M-{i} select-window -t {i}" for i in range(1, 10)],
            "bind c new-window -c",
            "bind x kill-pane",
            "bind X kill-window",
            "bind S setw synchronize-panes",
            "bind m set-option -g mouse on",
            "bind M set-option -g mouse off",
            "bind -T copy-mode-vi v send -X begin-selection",
            "bind -T copy-mode-vi y send -X copy-selection-and-cancel",
            "bind -T root F12",
            "bind -T off F12",
            "#H",
            "client-attached",
        ):
            self.assertIn(binding, tmux)

        self.assertIn("bindkey -e", zsh)
        self.assertIn("38;2;149;127;184m", zsh)
        self.assertNotIn("38;2;149,127,184", zsh)
        self.assertIn("DOTFILES_COLOR_USER='%F{magenta}'", zsh)
        self.assertNotIn("native-brew", zsh)
        self.assertNotIn("python-current", zsh)

        for setting in (
            "defaultBranch = main",
            "editor = vim",
            "autocrlf = input",
            "algorithm = histogram",
            "colorMoved = default",
            "conflictStyle = diff3",
            "prune = true",
            "autoSetupRemote = true",
            "autoStash = true",
            "autoSquash = true",
            "sort = -committerdate",
            "sort = version:refname",
            "path = ~/.gitconfig.local",
        ):
            self.assertIn(setting, gitconfig)
        self.assertNotIn("zdiff3", gitconfig)
        self.assertNotIn(".gitconfig.modern", gitconfig)
        modern_gitconfig = (ROOT / "config/.gitconfig.modern").read_text()
        self.assertIn("conflictStyle = zdiff3", modern_gitconfig)
        self.assertNotIn(".gitconfig.modern", modern_gitconfig)

        for setting in (
            "Include ~/.ssh/config.local",
            "Include ~/.ssh/config.d/*.conf",
            "ServerAliveInterval 60",
            "ServerAliveCountMax 3",
            "SendEnv COLORTERM",
            "AddKeysToAgent yes",
            "IgnoreUnknown UseKeychain",
            "UseKeychain yes",
            "ControlMaster auto",
            "ControlPersist 10m",
            "ControlPath ~/.ssh/s/%C",
        ):
            self.assertIn(setting, ssh_config)

        self.assertIn("macos-option-as-alt = true", ghostty)
        self.assertIn("Kanagawa", htoprc)
        self.assertNotIn("Tokyo Night", htoprc)

        # Native Windows rendered exports
        win_git = (ROOT / "exports/windows/.gitconfig").read_text()
        win_git_modern = (ROOT / "exports/windows/.gitconfig.modern").read_text()
        win_ssh = (ROOT / "exports/windows/ssh_config").read_text()
        win_vim = (ROOT / "exports/windows/_vimrc").read_text()
        win_ps = (ROOT / "exports/windows/Microsoft.PowerShell_profile.ps1").read_text()
        self.assertIn("autocrlf = true", win_git)
        self.assertIn("conflictStyle = diff3", win_git)
        self.assertNotIn("zdiff3", win_git)
        self.assertNotIn(".gitconfig.modern", win_git)
        self.assertIn("conflictStyle = zdiff3", win_git_modern)
        self.assertNotIn(".gitconfig.modern", win_git_modern)
        self.assertIn("Include ~/.ssh/config.local", win_ssh)
        self.assertNotIn("ControlMaster", win_ssh)
        self.assertNotIn("UseKeychain", win_ssh)
        self.assertIn("vimfiles/dotfiles/format.py", win_vim)
        self.assertIn("38;2;149;127;184m", win_ps)
        self.assertIn(".powershell.local.ps1", win_ps)

    def test_semantic_theme_contrast_and_fallback_colors(self) -> None:
        theme = yaml.safe_load((ROOT / "theme.yml").read_text())["theme"]

        def luminance(color: str) -> float:
            channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def ratio(first: str, second: str) -> float:
            lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
            return (lighter + 0.05) / (darker + 0.05)

        for foreground in ("fg", "fg_dim", "muted", "pane_inactive_fg"):
            self.assertGreaterEqual(ratio(theme["bg"], theme[foreground]), 4.5, foreground)
        self.assertGreaterEqual(ratio(theme["surface"], theme["muted"]), 4.5)
        vim_theme = (ROOT / "config/.vim/colors/dotfiles.vim").read_text()
        self.assertIn("ctermfg=252", vim_theme)
        self.assertIn("ctermbg=234", vim_theme)
        windows_scheme = json.loads((ROOT / "exports/windows-terminal-color-scheme.json").read_text())
        self.assertEqual(windows_scheme["name"], "Kanagawa")
        self.assertEqual(windows_scheme["background"], theme["bg"])

    def test_disposable_home_repeat_override_ssh_perms_and_refresh_seeded(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles home ") as name:
            home = Path(name)
            (home / ".vim").mkdir()
            (home / ".vim/pack/user/start/keep-plugin").mkdir(parents=True)
            (home / ".vim/pack/user/start/keep-plugin/marker").write_text("foreign\n")
            (home / ".vimrc.local").write_text("let g:local_override = 1\n")
            (home / ".tmux.conf.local").write_text("set -g status-interval 19\n")
            (home / ".zshrc.local").write_text("export DOTFILES_LOCAL_OVERRIDE=present\n")
            (home / ".gitconfig.local").write_text("[user]\n\tname = Local Name\n")
            (home / ".config/btop").mkdir(parents=True)
            (home / ".config/btop/btop.conf").write_text('color_theme = "user-theme"\n')
            (home / ".config/ghostty").mkdir(parents=True)
            (home / ".config/ghostty/config").write_text("font-size = 13\n")
            env = os.environ.copy()
            env["DOTFILES_HOME"] = str(home)
            first = run(sys.executable, "scripts/install.py", env=env)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("Missing fetched Vim plugins", first.stdout)
            second = run(sys.executable, "scripts/install.py", env=env)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertTrue((home / ".vimrc").is_symlink())
            self.assertTrue((home / ".tmux.conf").is_symlink())
            self.assertTrue((home / ".ssh/config").is_symlink())
            self.assertEqual((home / ".ssh").stat().st_mode & 0o777, 0o700)
            self.assertEqual((home / ".ssh/s").stat().st_mode & 0o777, 0o700)
            self.assertEqual((ROOT / "config/.ssh/config").stat().st_mode & 0o077, 0)
            self.assertEqual((home / ".vimrc.local").read_text(), "let g:local_override = 1\n")
            self.assertEqual((home / ".tmux.conf.local").read_text(), "set -g status-interval 19\n")
            self.assertEqual((home / ".zshrc.local").read_text(), "export DOTFILES_LOCAL_OVERRIDE=present\n")
            self.assertEqual((home / ".gitconfig.local").read_text(), "[user]\n\tname = Local Name\n")
            self.assertEqual((home / ".config/btop/btop.conf").read_text(), 'color_theme = "user-theme"\n')
            self.assertEqual((home / ".config/ghostty/config").read_text(), "font-size = 13\n")
            self.assertEqual((home / ".vim/pack/user/start/keep-plugin/marker").read_text(), "foreign\n")
            self.assertTrue((home / ".config/btop/themes/dotfiles.theme").is_file())
            if sys.platform.startswith("linux"):
                self.assertTrue((home / ".config/procps/toprc").is_file())

            # Explicit --refresh-seeded updates seeded configs on demand.
            refreshed = run(sys.executable, "scripts/install.py", "--refresh-seeded", env=env)
            self.assertEqual(refreshed.returncode, 0, refreshed.stderr)
            self.assertEqual(
                (home / ".config/btop/btop.conf").read_bytes(),
                (ROOT / "config/.config/btop/btop.conf").read_bytes(),
            )
            self.assertEqual(
                (home / ".config/ghostty/config").read_bytes(),
                (ROOT / "config/.config/ghostty/config").read_bytes(),
            )

    def test_unmanaged_dotfile_and_ssh_directory_conflicts_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles home ") as name:
            home = Path(name)
            (home / ".tmux.conf").write_text("user configuration\n")
            (home / ".ssh").write_text("not a directory\n")
            env = os.environ.copy()
            env["DOTFILES_HOME"] = str(home)
            result = run(sys.executable, "scripts/install.py", env=env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((home / ".tmux.conf").read_text(), "user configuration\n")
            self.assertEqual((home / ".ssh").read_text(), "not a directory\n")
            self.assertIn("conflict preserved", result.stderr)

    def test_symlinked_application_and_ssh_directories_are_not_modified(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles home ") as name:
            root = Path(name)
            home = root / "home"
            home.mkdir()
            foreign_vim = root / "user vim"
            foreign_vim.mkdir()
            vim_marker = foreign_vim / "keep"
            vim_marker.write_text("user plugin tree\n")
            (home / ".vim").symlink_to(foreign_vim, target_is_directory=True)
            foreign_config = root / "user config"
            foreign_config.mkdir()
            config_marker = foreign_config / "keep"
            config_marker.write_text("user app settings\n")
            (home / ".config").symlink_to(foreign_config, target_is_directory=True)
            foreign_ssh = root / "user ssh"
            foreign_ssh.mkdir()
            ssh_marker = foreign_ssh / "keep"
            ssh_marker.write_text("user ssh\n")
            (home / ".ssh").symlink_to(foreign_ssh, target_is_directory=True)
            env = os.environ.copy()
            env["DOTFILES_HOME"] = str(home)
            result = run(sys.executable, "scripts/install.py", env=env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(vim_marker.read_text(), "user plugin tree\n")
            self.assertEqual(config_marker.read_text(), "user app settings\n")
            self.assertEqual(ssh_marker.read_text(), "user ssh\n")
            self.assertEqual(list(foreign_vim.iterdir()), [vim_marker])
            self.assertEqual(list(foreign_config.iterdir()), [config_marker])
            self.assertEqual(list(foreign_ssh.iterdir()), [ssh_marker])

    def test_repo_owned_legacy_link_is_removed_without_touching_foreign_tree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles home ") as name:
            root = Path(name)
            home = root / "home"
            home.mkdir()
            old_checkout = root / "old-dotfiles"
            arduino = old_checkout / "config/.arduino15"
            arduino.mkdir(parents=True)
            (arduino / "config.yaml").write_text("synthetic legacy config\n")
            (old_checkout / "README.md").write_text("unrelated tracked file\n")
            run("git", "init", "-q", str(old_checkout))
            run("git", "-C", str(old_checkout), "remote", "add", "origin", "https://github.com/xiam/dotfiles.git")
            run("git", "-C", str(old_checkout), "add", "config/.arduino15/config.yaml", "README.md")
            link = home / ".arduino15"
            link.symlink_to(arduino, target_is_directory=True)
            unrelated_tracked_link = home / ".config/vim-ai"
            unrelated_tracked_link.parent.mkdir(parents=True)
            unrelated_tracked_link.symlink_to(old_checkout / "README.md")
            foreign_plugin = home / ".vim/pack/user/start/foreign"
            foreign_plugin.mkdir(parents=True)
            marker = foreign_plugin / "keep"
            marker.write_text("preserve\n")
            env = os.environ.copy()
            env["DOTFILES_HOME"] = str(home)
            result = run(sys.executable, "scripts/install.py", env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(link.exists())
            self.assertFalse(link.is_symlink())
            self.assertTrue(unrelated_tracked_link.is_symlink())
            self.assertEqual(marker.read_text(), "preserve\n")

    def test_moved_plugin_link_is_removed_only_when_its_old_path_was_tracked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles home ") as name:
            root = Path(name)
            home = root / "home"
            home.mkdir()
            old_checkout = root / "old-dotfiles"
            plugin_file = old_checkout / "config/.vim/bundle/rust.vim/plugin/rust.vim"
            plugin_file.parent.mkdir(parents=True)
            plugin_file.write_text("synthetic old plugin\n")
            run("git", "init", "-q", str(old_checkout))
            run("git", "-C", str(old_checkout), "config", "user.name", "Fixture")
            run("git", "-C", str(old_checkout), "config", "user.email", "fixture@example.invalid")
            run("git", "-C", str(old_checkout), "remote", "add", "origin", "https://github.com/xiam/dotfiles.git")
            run("git", "-C", str(old_checkout), "add", "config/.vim/bundle/rust.vim")
            run("git", "-C", str(old_checkout), "commit", "-qm", "old plugin path")
            stale_target = old_checkout / "config/.vim/bundle/rust.vim"
            link = home / ".vim/bundle/rust.vim"
            link.parent.mkdir(parents=True)
            link.symlink_to(stale_target, target_is_directory=True)
            run("git", "-C", str(old_checkout), "rm", "-qr", "config/.vim/bundle/rust.vim")
            run("git", "-C", str(old_checkout), "commit", "-qm", "move plugin path")
            env = os.environ.copy()
            env["DOTFILES_HOME"] = str(home)
            result = run(sys.executable, "scripts/install.py", env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(link.is_symlink())

    def test_advisory_doctor_never_mutates_disposable_home(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles doctor ") as name:
            home = Path(name)
            env = {**os.environ, "DOTFILES_HOME": str(home)}
            result = run(sys.executable, "scripts/doctor.py", "--home", str(home), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Doctor is advisory only", result.stdout)
            self.assertIn("Fetched Vim plugins", result.stdout)
            self.assertEqual(list(home.iterdir()), [])

    def test_install_creates_nonexistent_alternate_home_and_enforces_ssh_0700(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dotfiles fresh ") as name:
            base = Path(name)
            nonexistent_home = base / "brand new home" / "user"
            self.assertFalse(nonexistent_home.exists())
            env = {**os.environ, "DOTFILES_HOME": str(nonexistent_home)}
            res = run(sys.executable, "scripts/install.py", "--home", str(nonexistent_home), "--skip-terminfo", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue((nonexistent_home / ".vimrc").is_symlink())
            self.assertTrue((nonexistent_home / ".ssh/config").is_symlink())
            self.assertEqual((nonexistent_home / ".ssh").stat().st_mode & 0o777, 0o700)
            self.assertEqual((nonexistent_home / ".ssh/s").stat().st_mode & 0o777, 0o700)

            # Pre-existing 0755 SSH directories are tightened to 0700.
            existing_home = base / "existing ssh home"
            (existing_home / ".ssh/s").mkdir(parents=True)
            os.chmod(existing_home / ".ssh", 0o755)
            os.chmod(existing_home / ".ssh/s", 0o755)
            res2 = run(
                sys.executable,
                "scripts/install.py",
                "--home",
                str(existing_home),
                "--skip-terminfo",
                env={**os.environ, "DOTFILES_HOME": str(existing_home)},
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual((existing_home / ".ssh").stat().st_mode & 0o777, 0o700)
            self.assertEqual((existing_home / ".ssh/s").stat().st_mode & 0o777, 0o700)

    def test_zsh_prompt_bytes_for_tmux_truecolor_and_basic_fallback(self) -> None:
        zsh = subprocess.run(["which", "zsh"], capture_output=True, text=True).stdout.strip()
        if not zsh:
            self.skipTest("zsh is not installed")
        with tempfile.TemporaryDirectory(prefix="zsh prompt ") as name:
            home = Path(name)
            subprocess.run(
                [sys.executable, str(ROOT / "scripts/install.py"), "--home", str(home), "--skip-plugins", "--skip-terminfo"],
                env={**os.environ, "HOME": str(home), "DOTFILES_HOME": str(home)},
                check=True,
                capture_output=True,
            )
            env_tc = {k: v for k, v in os.environ.items() if k != "COLORTERM"}
            env_tc.update(HOME=str(home), ZDOTDIR=str(home), TERM="tmux-256color")
            tc = subprocess.run(
                [zsh, "-c", 'source "$HOME/.zshrc"; print -r -- "$DOTFILES_COLOR_USER|$DOTFILES_COLOR_HOST|$DOTFILES_COLOR_PATH|$DOTFILES_COLOR_GIT"'],
                env=env_tc,
                capture_output=True,
                text=True,
            )
            self.assertEqual(tc.returncode, 0, tc.stderr)
            self.assertIn("\x1b[38;2;149;127;184m", tc.stdout)
            self.assertIn("\x1b[38;2;152;187;108m", tc.stdout)
            self.assertIn("\x1b[38;2;126;156;216m", tc.stdout)
            self.assertIn("\x1b[38;2;230;195;132m", tc.stdout)
            self.assertNotIn("38;2;149,127,184", tc.stdout)

            env_fb = {k: v for k, v in os.environ.items() if k != "COLORTERM"}
            env_fb.update(HOME=str(home), ZDOTDIR=str(home), TERM="xterm")
            fb = subprocess.run(
                [zsh, "-c", 'source "$HOME/.zshrc"; print -r -- "$DOTFILES_COLOR_USER|$DOTFILES_COLOR_HOST|$DOTFILES_COLOR_PATH|$DOTFILES_COLOR_GIT"'],
                env=env_fb,
                capture_output=True,
                text=True,
            )
            self.assertEqual(fb.returncode, 0, fb.stderr)
            self.assertEqual(fb.stdout.strip(), "%F{magenta}|%F{green}|%F{blue}|%F{yellow}")

    def test_older_git_and_procps3_skip_incompatible_settings(self) -> None:
        with tempfile.TemporaryDirectory(prefix="compat shim ") as name:
            base = Path(name)
            fake_bin = base / "old-bin"
            fake_bin.mkdir()
            old_git = fake_bin / "git"
            old_git.write_text("#!/bin/sh\necho 'git version 2.34.1'\n")
            old_git.chmod(0o755)
            # Match real Ubuntu 22.04 procps-ng 3.3.17: rejects -V, prints version on -v,
            # and exits 1 with incompatible rcfile if the active HOME/XDG_CONFIG_HOME contains an Id:k toprc!
            old_top = fake_bin / "top"
            old_top.write_text(
                "#!/bin/sh\n"
                "for rc in \"$HOME/.config/procps/toprc\" \"$XDG_CONFIG_HOME/procps/toprc\" \"$HOME/.toprc\"; do\n"
                "  if [ -r \"$rc\" ] && grep -q 'Id:k,' \"$rc\" 2>/dev/null; then\n"
                "    echo 'incompatible rcfile' >&2; exit 1\n"
                "  fi\n"
                "done\n"
                "if [ \"$1\" = \"-v\" ]; then echo 'procps-ng 3.3.17'; exit 0; fi\n"
                "exit 1\n"
            )
            old_top.chmod(0o755)

            home = base / "jammy-home"
            home.mkdir()
            # A pre-existing user .gitconfig.modern containing zdiff3 must be preserved
            # and never included by the installed diff3 .gitconfig.
            user_modern = home / ".gitconfig.modern"
            user_modern.write_text("[merge]\n\tconflictStyle = zdiff3\n")
            env_old = {
                **os.environ,
                "DOTFILES_HOME": str(home),
                "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
            }
            res = run(sys.executable, "scripts/install.py", "--home", str(home), "--skip-plugins", "--skip-terminfo", env=env_old)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((home / ".gitconfig").resolve(), (ROOT / "config/.gitconfig").resolve())
            self.assertEqual(user_modern.read_text(), "[merge]\n\tconflictStyle = zdiff3\n")
            self.assertFalse((home / ".config/procps/toprc").exists())
            self.assertIn("diff3", res.stdout)
            # Verify real git resolves diff3 (ignoring unrelated ~/.gitconfig.modern).
            real_git = shutil.which("git")
            if real_git:
                cfg = subprocess.run(
                    [real_git, "config", "--get", "merge.conflictStyle"],
                    env={**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "GIT_CONFIG_NOSYSTEM": "1"},
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(cfg.returncode, 0, cfg.stderr)
                self.assertEqual(cfg.stdout.strip(), "diff3")

            # User-created procps-3 toprc survives both default install and --refresh-seeded on procps-ng 3.x.
            (home / ".config/procps").mkdir(parents=True, exist_ok=True)
            (home / ".config/procps/toprc").write_text("user procps-3 toprc\n")
            res_ref = run(
                sys.executable,
                "scripts/install.py",
                "--home",
                str(home),
                "--refresh-seeded",
                "--skip-plugins",
                "--skip-terminfo",
                env=env_old,
            )
            self.assertEqual(res_ref.returncode, 0, res_ref.stderr)
            self.assertEqual((home / ".config/procps/toprc").read_text(), "user procps-3 toprc\n")
            self.assertNotIn("Id:k", res_ref.stderr)

            # On modern Git 2.47 + procps-ng 4.0.4 (-V only, rejects -v), modern .gitconfig (zdiff3) and toprc are installed.
            new_bin = base / "new-bin"
            new_bin.mkdir()
            new_git = new_bin / "git"
            new_git.write_text("#!/bin/sh\necho 'git version 2.47.3'\n")
            new_git.chmod(0o755)
            new_top = new_bin / "top"
            new_top.write_text("#!/bin/sh\nif [ \"$1\" = \"-V\" ]; then echo 'top from procps-ng 4.0.4'; exit 0; fi\nexit 1\n")
            new_top.chmod(0o755)
            modern_home = base / "modern-home"
            env_new = {
                **os.environ,
                "DOTFILES_HOME": str(modern_home),
                "PATH": str(new_bin) + os.pathsep + os.environ.get("PATH", ""),
            }
            res_new = run(
                sys.executable,
                "scripts/install.py",
                "--home",
                str(modern_home),
                "--skip-plugins",
                "--skip-terminfo",
                env=env_new,
            )
            self.assertEqual(res_new.returncode, 0, res_new.stderr)
            self.assertEqual((modern_home / ".gitconfig").resolve(), (ROOT / "config/.gitconfig.modern").resolve())
            if sys.platform.startswith("linux"):
                self.assertTrue((modern_home / ".config/procps/toprc").is_file())

                # When top version probe fails (exit 127), preserve existing toprc untouched!
                bad_bin = base / "bad-bin"
                bad_bin.mkdir()
                bad_top = bad_bin / "top"
                bad_top.write_text("#!/bin/sh\nexit 127\n")
                bad_top.chmod(0o755)
                res_unknown = run(
                    sys.executable,
                    "scripts/install.py",
                    "--home",
                    str(modern_home),
                    "--skip-plugins",
                    "--skip-terminfo",
                    env={**os.environ, "DOTFILES_HOME": str(modern_home), "PATH": str(bad_bin) + os.pathsep + os.environ.get("PATH", "")},
                )
                self.assertEqual(res_unknown.returncode, 0, res_unknown.stderr)
                self.assertTrue((modern_home / ".config/procps/toprc").is_file())

            # Dangling historical config/.gitconfig.legacy symlink from an earlier install must migrate cleanly,
            # while a foreign symlink still triggers a preserved conflict.
            migrated_home = base / "legacy-link-home"
            migrated_home.mkdir()
            (migrated_home / ".gitconfig").symlink_to(ROOT / "config/.gitconfig.legacy")
            res_mig = run(
                sys.executable,
                "scripts/install.py",
                "--home",
                str(migrated_home),
                "--skip-plugins",
                "--skip-terminfo",
                env={**env_old, "DOTFILES_HOME": str(migrated_home)},
            )
            self.assertEqual(res_mig.returncode, 0, res_mig.stderr)
            self.assertEqual((migrated_home / ".gitconfig").resolve(), (ROOT / "config/.gitconfig").resolve())

            foreign_home = base / "foreign-git-home"
            foreign_home.mkdir()
            foreign_target = base / "other-gitconfig"
            foreign_target.write_text("[user]\n\tname = Foreign\n")
            (foreign_home / ".gitconfig").symlink_to(foreign_target)
            res_foreign = run(
                sys.executable,
                "scripts/install.py",
                "--home",
                str(foreign_home),
                "--skip-plugins",
                "--skip-terminfo",
                env={**env_old, "DOTFILES_HOME": str(foreign_home)},
            )
            self.assertEqual(res_foreign.returncode, 1)
            self.assertEqual(os.readlink(foreign_home / ".gitconfig"), str(foreign_target))
            self.assertNotIn("linked diff3 gitconfig", res_foreign.stdout)

            # Moving that modern profile back to confirmed Git 2.34 + procps-ng 3.3.17 (with the SAME active HOME!)
            # swaps .gitconfig to the diff3 default and removes the unmodified procps-ng 4.x seed.
            res_down = run(
                sys.executable,
                "scripts/install.py",
                "--home",
                str(modern_home),
                "--skip-plugins",
                "--skip-terminfo",
                env={
                    **env_old,
                    "HOME": str(modern_home),
                    "XDG_CONFIG_HOME": str(modern_home / ".config"),
                    "DOTFILES_HOME": str(modern_home),
                },
            )
            self.assertEqual(res_down.returncode, 0, res_down.stderr)
            self.assertEqual((modern_home / ".gitconfig").resolve(), (ROOT / "config/.gitconfig").resolve())
            if sys.platform.startswith("linux"):
                self.assertFalse((modern_home / ".config/procps/toprc").exists())
                # If a user edited the procps-ng 4.x toprc (Id:k), preserve it and emit an actionable warning.
                edited_toprc = (ROOT / "config/.config/procps/toprc").read_text() + "# user edit\n"
                (modern_home / ".config/procps/toprc").write_text(edited_toprc)
                res_warn = run(
                    sys.executable,
                    "scripts/install.py",
                    "--home",
                    str(modern_home),
                    "--refresh-seeded",
                    "--skip-plugins",
                    "--skip-terminfo",
                    env={**env_old, "DOTFILES_HOME": str(modern_home)},
                )
                self.assertEqual(res_warn.returncode, 0, res_warn.stderr)
                self.assertEqual((modern_home / ".config/procps/toprc").read_text(), edited_toprc)
                self.assertIn("Id:k", res_warn.stderr)

                # Unreadable file (000), unwritable procps dir (0555), and inaccessible procps dir (000)
                # must all warn, preserve, and allow unrelated install steps to finish (non-root users).
                if not hasattr(os, "geteuid") or os.geteuid() != 0:
                    unreadable_home = base / "unreadable-toprc-home"
                    (unreadable_home / ".config/procps").mkdir(parents=True)
                    unreadable_toprc = unreadable_home / ".config/procps/toprc"
                    unreadable_toprc.write_text("private personal toprc\n")
                    unreadable_toprc.chmod(0o000)
                    try:
                        res_unreadable = run(
                            sys.executable,
                            "scripts/install.py",
                            "--home",
                            str(unreadable_home),
                            "--skip-plugins",
                            "--skip-terminfo",
                            env={**env_old, "DOTFILES_HOME": str(unreadable_home)},
                        )
                        self.assertEqual(res_unreadable.returncode, 0, res_unreadable.stderr)
                        self.assertIn("could not inspect", res_unreadable.stderr)
                        self.assertTrue((unreadable_home / ".vimrc").is_symlink())
                        self.assertTrue((unreadable_home / ".config/htop/htoprc").is_file())
                    finally:
                        unreadable_toprc.chmod(0o600)
                    self.assertEqual(unreadable_toprc.read_text(), "private personal toprc\n")

                    # Mode 0555 directory prevents unlink() of an unmodified 4.x seed.
                    ro_dir_home = base / "ro-procps-dir-home"
                    ro_procps = ro_dir_home / ".config/procps"
                    ro_procps.mkdir(parents=True)
                    ro_toprc = ro_procps / "toprc"
                    ro_toprc.write_bytes((ROOT / "config/.config/procps/toprc").read_bytes())
                    ro_procps.chmod(0o555)
                    try:
                        res_ro = run(
                            sys.executable,
                            "scripts/install.py",
                            "--home",
                            str(ro_dir_home),
                            "--skip-plugins",
                            "--skip-terminfo",
                            env={**env_old, "DOTFILES_HOME": str(ro_dir_home)},
                        )
                        self.assertEqual(res_ro.returncode, 0, res_ro.stderr)
                        self.assertIn("could not inspect or clean", res_ro.stderr)
                        self.assertTrue((ro_dir_home / ".vimrc").is_symlink())
                        self.assertTrue((ro_dir_home / ".config/htop/htoprc").is_file())
                    finally:
                        ro_procps.chmod(0o755)
                    self.assertTrue(ro_toprc.is_file())

                    # Mode 000 directory prevents even stat/is_symlink() on toprc.
                    noaccess_home = base / "noaccess-procps-dir-home"
                    noaccess_procps = noaccess_home / ".config/procps"
                    noaccess_procps.mkdir(parents=True)
                    (noaccess_procps / "toprc").write_text("personal\n")
                    noaccess_procps.chmod(0o000)
                    try:
                        res_noaccess = run(
                            sys.executable,
                            "scripts/install.py",
                            "--home",
                            str(noaccess_home),
                            "--skip-plugins",
                            "--skip-terminfo",
                            env={**env_old, "DOTFILES_HOME": str(noaccess_home)},
                        )
                        self.assertEqual(res_noaccess.returncode, 0, res_noaccess.stderr)
                        self.assertIn("could not inspect or clean", res_noaccess.stderr)
                        self.assertTrue((noaccess_home / ".vimrc").is_symlink())
                        self.assertTrue((noaccess_home / ".config/htop/htoprc").is_file())
                    finally:
                        noaccess_procps.chmod(0o755)
                    self.assertEqual((noaccess_procps / "toprc").read_text(), "personal\n")


if __name__ == "__main__":
    unittest.main()
