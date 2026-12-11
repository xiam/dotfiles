# My Dotfiles

> **Personal repository.** These are my personal workstation configurations and
> parts of my daily workflow across Linux, macOS, WSL2, and Windows (Vim, tmux,
> Zsh, Git, SSH, Ghostty, PowerShell, Windows Terminal, `htop`, `btop`, and
> `top`), generated from a single semantic palette ([theme.yml](theme.yml)) and
> Jinja2 templates ([templates/](templates)).
>
> Everything below is written as my own setup and maintenance runbook. The
> repository is public for convenience and reference, not as a general-purpose
> framework — if you borrow pieces, review them first and adapt them to your own
> workflow rather than running the installer blindly.

Platform verification note: tested on Linux; native macOS, WSL2, and native
Windows host runs have not been executed on this revision.

## New Machine Setup

### Linux, macOS, and WSL2

Needs Python 3.10+ and Make (plus Git for `make plugins`). Installation is
rootless and strictly offline once plugins are fetched — it never installs OS
packages.

```sh
git clone https://github.com/xiam/dotfiles.git
cd dotfiles
make plugins   # fetch pinned Vim plugins into ~/.local/share/dotfiles/plugins
make install   # offline: link configs, seed optional app configs, compile terminfo
make doctor    # advisory check of tools, versions, and plugin cache
```

Notes for myself when setting up a box:

- Core dotfiles (`.vimrc`, `.tmux.conf`, `.zshrc`, `.gitconfig`, `.ssh/config`,
  Vim colorscheme, and verified fetched Vim plugins) are symlinked.
  `config/.gitconfig` defaults to `merge.conflictStyle = diff3` so existing Git
  < 2.35 checkouts stay safe during `git pull`; `make install` links
  `config/.gitconfig.modern` (`zdiff3`) automatically when Git 2.35+ is present.
- Optional app configs (`btop`, `htop`, Ghostty, and Linux `procps-ng` 4+ `top`)
  are seeded only when absent. On a confirmed `procps-ng` 3.x host, reinstalling
  removes an unmodified 4.x `toprc` seed automatically while preserving
  personal, edited, unreadable, or unknown-version files.
- Unmanaged conflicting files are never overwritten — conflicts are listed so I
  can move or merge them and rerun `make install`.
- Running `make install` before `make plugins` (or from a source archive) still
  installs all non-plugin configs and lists any missing plugin paths.

### Native Windows

No Make, WSL, administrator privileges, or symlink permissions required:

```powershell
git clone https://github.com/xiam/dotfiles.git
cd dotfiles
.\scripts\install.ps1 -FetchPlugins
.\scripts\install.ps1
```

Installs `_vimrc`, `vimfiles\colors\dotfiles.vim`, `vimfiles\dotfiles\format.py`,
verified Vim plugins, `.gitconfig` (`zdiff3` on Git 2.35+, `diff3` otherwise),
`.ssh\config`, and a Kanagawa PowerShell profile, and prints the path to
[exports/windows-terminal-color-scheme.json](exports/windows-terminal-color-scheme.json).
To apply the Windows Terminal palette, add the exported Kanagawa scheme object
from `exports/windows-terminal-color-scheme.json` to the `schemes` array in
Windows Terminal's `settings.json`, then select it for your profile (for
example, `"colorScheme": "Kanagawa"` under `profiles.defaults` or the target
profile in `settings.json`).

## Per-Machine Overrides

Keep host-specific settings and identity outside tracked files:

- `~/.vimrc.local` (`~/_vimrc.local` on Windows) — loads last
- `~/.tmux.conf.local` — loads last
- `~/.zshrc.local` (`~/.powershell.local.ps1` on Windows) — loads last (before interactive SSH key autoloading, so `DOTFILES_SSH_AUTOLOAD=0` or `DOTFILES_SSH_AUTOLOAD=force` set here takes effect)
- `~/.gitconfig.local` — machine Git identity and overrides; loads last
- `~/.ssh/config.local` and `~/.ssh/config.d/*.conf` — load first per OpenSSH rules

## SSH Key Autoloading

Interactive Zsh shells automatically load missing private keys matching
`~/.ssh/id_{ed25519,rsa,ecdsa}*` (including symlinked keys from
`make secrets-install`, excluding `.pub` and certificates) without prompting:

- **macOS:** uses the native `launchd` `ssh-agent` and loads each missing key
  via `/usr/bin/ssh-add -k --apple-use-keychain` (unlocking keys whose
  passphrases are saved in Apple Keychain without running bulk
  `--apple-load-keychain`).
- **Linux & WSL2:** uses any reachable local agent already active (desktop
  keyring, systemd, or `keychain` started in `~/.zshrc.local`), or manages one
  per-home singleton `ssh-agent` at `~/.ssh/.dotfiles-agent.sock` with no extra
  packages required.
- **Forwarded SSH agents:** reachable forwarded agents in remote SSH sessions
  are left untouched (including empty forwarded agents).
- **5-identity safety cap:** if preloaded agent identities plus missing local
  keys would exceed 5, autoloading skips with a one-line notice on `stderr`
  (helping avoid authentication-attempt limits on multi-key hosts). Override
  per machine in `~/.zshrc.local` with `export DOTFILES_SSH_AUTOLOAD=0`
  (disable silently) or `export DOTFILES_SSH_AUTOLOAD=force` (override the cap).

## Day-to-Day Maintenance

- **Update colors or templates:** edit [theme.yml](theme.yml) or files in
  [templates/](templates) and regenerate tracked outputs with `make render`
  (requires `requirements-render.txt`: Jinja2 + PyYAML).
- **Update Vim plugins:** bump pins in [plugins.json](plugins.json), then run
  `make plugins && make install` (or `.\scripts\install.ps1 -FetchPlugins` then
  `.\scripts\install.ps1` on Windows).
- **Refresh seeded app configs:** run `make refresh-seeded` to overwrite any
  existing regular file at the active Unix app-config destinations (`btop`,
  `htop`, Ghostty, and Linux `procps-ng` 4+ `top`), or
  `.\scripts\install.ps1 -RefreshSeeded` on Windows to overwrite an existing
  regular PowerShell profile — back up or preserve local edits before
  refreshing.
- **Check tool health:** run `make doctor` anytime (read-only; never mutates the
  system).

## Vim `:Format`

Run `:Format` to format the current buffer. Project-local tools and configs win
over `PATH` tools; missing tools or formatter errors leave the buffer untouched.
Format-on-save stays off unless I add `let g:dotfiles_format_on_save = 1` to
`~/.vimrc.local` (or `~/_vimrc.local` on Windows).

| Language | Formatter order |
|---|---|
| Go | `goimports`, `gofmt` |
| Rust | `rustfmt` |
| Python | `ruff`, `black` |
| JS/TS/JSX/TSX, YAML, JSON, Markdown | `prettier` |

## Encrypted Secrets (Optional)

Requires OpenSSL. Store plaintext under the gitignored `secrets/` directory
using home-relative paths:

- `make secrets-encrypt` — encrypt `secrets/` and create or replace `secrets.tar.gz.enc` (prompts for a password)
- `make secrets-install` — link files from `secrets/` into `$HOME`, decrypting `secrets.tar.gz.enc` (and prompting for a password) only when `secrets/` is absent
- `make secrets-decrypt` — decrypt `secrets.tar.gz.enc` into `secrets/` without linking (prompts for a password)

Existing plaintext in `secrets/` and existing files in `$HOME` are never
overwritten (only `make secrets-encrypt` replaces `secrets.tar.gz.enc`), failed
decryption installs nothing, and normal `make install` never touches secrets or
asks for a password.

## Reference Documentation

See [docs/README.md](docs/README.md) for the formal technical documentation
(theming tokens, SSH multiplexing path budgets, tmux agent forwarding, alternate
`DOTFILES_HOME` installs, and verification checks).
