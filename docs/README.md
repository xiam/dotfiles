# Setup and customization

[Quick start](../README.md)

## Rootless installation & plugins

Run `make plugins` once to fetch the 4 pinned Vim plugins listed in
`plugins.json` via plain Git into `~/.local/share/dotfiles/plugins/<name>-<commit>`.
Each checkout is verified against its pinned commit SHA, safe `.git/config`
settings (including `core.symlinks = false` for standard-user Git on Windows),
and a clean working tree (checking ignored files and replacement refs) before
linking.

Run `make install` to link core dotfiles, link verified fetched Vim plugins,
seed optional application configs (`btop`, `htop`, Ghostty, and `procps-ng` 4+
`top` on Linux), and compile `third-party/xterm-ghostty.terminfo` into
`~/.terminfo` when `tic` is installed. `config/.gitconfig` stays on
`merge.conflictStyle = diff3` so existing Git 2.34 profiles stay compatible
during in-place checkout updates; when Git 2.35+ is detected, `make install`
links `~/.gitconfig` to `config/.gitconfig.modern` (`zdiff3`). On Linux with a
confirmed `procps-ng` 3.x version (probed via `top -V` / `top -v`),
reinstalling removes an unmodified repository `procps-ng` 4.x `toprc` seed
automatically while preserving personal, edited, unreadable, or unknown-version
configs (warning without deleting if a preserved edited `Id:k` `toprc` remains).
`make install` is strictly offline and never downloads packages or modifies
system directories.

Existing installations with older clean plugin pins in
`~/.local/share/dotfiles/plugins/` upgrade automatically when `plugins.json`
changes. Modified cached plugins and foreign symlinks are preserved untouched
and reported as conflicts.

Install system tools (`vim`, `tmux`, `zsh`, `git`, `ssh`, `htop`, `btop`,
`ghostty`, formatters) through your operating system's normal package manager
(`brew`, `apt`, `dnf`, `pacman`, `apk`, `winget`, etc.). Run `make doctor` at
any time to inspect what is available.

## SSH multiplexing & agent forwarding

`config/.ssh/config` enables connection multiplexing with
`ControlPath ~/.ssh/s/%C` (`ControlMaster auto`, `ControlPersist 10m`),
keepalives, `SendEnv COLORTERM`, and macOS `UseKeychain` (safely ignored on
Linux via `IgnoreUnknown UseKeychain`).

OpenSSH binds a temporary startup socket with a 17-byte suffix (`.` plus 16
random characters) before renaming to the final path. Accounting for that
temporary socket and NUL terminator under Unix domain socket limits (104 bytes
on macOS, 108 bytes on Linux), the default `~/.ssh/s/%C` supports `$HOME` up to
**38 bytes on macOS** and **42 bytes on Linux**. If your home directory is
longer, add a fallback in `~/.ssh/config.local` (which loads before `Host *`):

```sshconfig
Host *
    ControlPath none
```

(Alternatively, set a shorter user-owned `0700` `ControlPath` such as
`/tmp/ssh-%u/%C`. Setting `ControlMaster no` alone does not bypass an overlong
`ControlPath`.)

For remote SSH sessions (`SSH_CONNECTION` set), Zsh and tmux's `client-attached`
hook atomically maintain `~/.ssh/ssh_auth_sock` via a same-directory rename so
surviving tmux panes regain agent forwarding after reconnects. Pre-existing
unmanaged files at `~/.ssh/ssh_auth_sock` are preserved untouched and reported,
local desktop sessions (`SSH_CONNECTION` unset) keep their native agent
environment untouched, and the dotfiles local singleton socket
(`~/.ssh/.dotfiles-agent.sock`) is excluded from forwarding-bridge promotion.

### Interactive SSH key autoloading

At the end of `config/.zshrc` — **after** `~/.zshrc.local` is sourced —
interactive shells invoke `~/.local/share/dotfiles/ssh-auth-sock.py --autoload`
(installed from `scripts/ssh-auth-sock.py`; non-interactive `zsh -c` sourcing
does not run it and exits `0`):

- **Forwarded-agent protection:** A read-only, deadline-bounded binary
  `SSH_AGENTC_REQUEST_IDENTITIES` probe (RFC 9987 §5.5), shared with bridge
  maintenance, inspects `$SSH_AUTH_SOCK`.
  In remote SSH sessions (`SSH_CONNECTION` set), any reachable forwarded agent
  (populated or empty) is left completely untouched. Ambiguous probe states
  (timeouts, disconnects, or `EACCES` permission errors on the socket or its
  parent directory) preserve `$SSH_AUTH_SOCK` and existing socket inodes with
  zero fallback activity.
- **Platform behavior:**
  - **macOS (`darwin`):** Never spawns a duplicate `ssh-agent` and
    never runs bulk `--apple-load-keychain`. Missing in-scope keys are added
    individually via `/usr/bin/ssh-add -k --apple-use-keychain` under
    `SSH_ASKPASS_REQUIRE=force`, unlocking unencrypted keys and Keychain-saved
    keys without prompting while skipping unkeychained encrypted keys silently.
  - **Linux / WSL2:** Uses any reachable local agent already set in
    `$SSH_AUTH_SOCK` (desktop keyring, systemd `ssh-agent`, or user `keychain`
    configured in `~/.zshrc.local`). When `$SSH_AUTH_SOCK` is absent or
    positively refused (`ECONNREFUSED`), manages a single `0600` local
    `ssh-agent` at `~/.ssh/.dotfiles-agent.sock` inside a verified owner-owned
    `~/.ssh` directory with group and other write permissions clear (no
    `keychain` package required, never writing `~/.ssh/ssh_auth_sock`).
- **Discovery, plain keys, and 5-identity budget:** Matches readable files and
  symlinks `~/.ssh/id_{ed25519,rsa,ecdsa}*` whose first line begins with
  `-----BEGIN ` (excluding `*.pub`, `*-cert`, and `*-cert.*`). Fingerprints are
  derived from the private key material itself (never trusting `.pub` sidecars).
  Every `ssh-add` call passes `-k` so companion `-cert.pub` sidecars are not
  auto-loaded, while preloaded certificates still count toward the 5-identity
  agent budget without masking missing plain keys. When `existing + missing > 5`
  (coordinated across cooperating autoloader invocations sharing `$HOME` via an
  `O_NOFOLLOW | O_NONBLOCK` lock file and a bounded ~2-second `flock` wait),
  autoloading skips, preserves all
  preloaded identities, and prints a one-line notice to `stderr`. This cap helps
  reduce SSH authentication-attempt failures (for example on servers using
  OpenSSH's default `MaxAuthTries 6`, though a server may enforce a lower limit,
  `IdentitiesOnly` is not forced globally, and independent external writers can
  still modify the agent concurrently).
- **Per-machine overrides (`~/.zshrc.local`):**
  - `DOTFILES_SSH_AUTOLOAD=0` (exported or plain) — disable autoloading silently.
  - `DOTFILES_SSH_AUTOLOAD=force` (exported or plain) — override the 5-identity cap.

## Customize & render templates

To change colors across all platforms at once, edit `theme.yml` and regenerate:

```sh
python3 -m pip install -r requirements-render.txt
make render
```

Edit templates under `templates/` and rerun `make render` — never hand-edit
generated files under `config/` or `exports/`. End-user installation does not
need Jinja2 or PyYAML because pre-rendered files are committed.

To enable Vim format-on-save, add this to `~/.vimrc.local` (or `~/_vimrc.local`
on Windows):

```vim
let g:dotfiles_format_on_save = 1
```

To intentionally update seeded configs (`btop`, `htop`, `top`, Ghostty) after
pulling changes, run:

```sh
make refresh-seeded
```

## Native Windows & WSL2

- **WSL2:** Use the standard Linux `make plugins` and `make install` commands
  inside your WSL2 distribution, and add
  `exports/windows-terminal-color-scheme.json` to your Windows Terminal
  `settings.json` `schemes` array.
- **Native Windows:** Run `.\scripts\install.ps1 -FetchPlugins` followed by
  `.\scripts\install.ps1` (supports `-DotfilesHome` and `-RefreshSeeded`). It
  copies pre-rendered Windows configs (`exports/windows/`) and `format.py` into
  your profile without needing admin privileges or symlinks.

## Try another home

Set `DOTFILES_HOME` to test installation in a disposable directory:

```sh
DOTFILES_HOME="$(mktemp -d)" make install
```

On native Windows:

```powershell
.\scripts\install.ps1 -DotfilesHome "$env:TEMP\dotfiles-test"
```

## Smoke checks

After `make install`:

```sh
make doctor
make test
tmux -f "$HOME/.tmux.conf" -L dotfiles-smoke new-session -d
tmux -L dotfiles-smoke kill-server
```

Run the tmux commands as a pair; the isolated socket avoids your live sessions.
Linux tests have passed on this revision; macOS, WSL2, and native Windows host
executions have not been run.
