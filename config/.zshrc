# Zsh Kanagawa workstation configuration
autoload -Uz promptinit
promptinit

SAVEHIST=99999
setopt SHARE_HISTORY INC_APPEND_HISTORY HIST_IGNORE_DUPS
HISTFILE=~/.zsh_history

autoload -Uz compinit
compinit
zstyle ':completion:*' menu select
zstyle ':completion:*' matcher-list '' 'm:{a-z}={A-Z}' 'm:{a-zA-Z}={A-Za-z}'

autoload -Uz vcs_info
precmd() { vcs_info }
if [[ "$COLORTERM" == truecolor || "$COLORTERM" == 24bit || "$TERM" == xterm-ghostty || "$TERM" == tmux-256color ]]; then
  typeset -g DOTFILES_COLOR_USER=$'%{\e[38;2;149;127;184m%}'
  typeset -g DOTFILES_COLOR_HOST=$'%{\e[38;2;152;187;108m%}'
  typeset -g DOTFILES_COLOR_PATH=$'%{\e[38;2;126;156;216m%}'
  typeset -g DOTFILES_COLOR_GIT=$'%{\e[38;2;230;195;132m%}'
else
  typeset -g DOTFILES_COLOR_USER='%F{magenta}'
  typeset -g DOTFILES_COLOR_HOST='%F{green}'
  typeset -g DOTFILES_COLOR_PATH='%F{blue}'
  typeset -g DOTFILES_COLOR_GIT='%F{yellow}'
fi
zstyle ':vcs_info:git:*' formats " ${DOTFILES_COLOR_GIT}(%b)%f"
setopt PROMPT_SUBST
PROMPT='${DOTFILES_COLOR_USER}%n%f@${DOTFILES_COLOR_HOST}%m%f:${DOTFILES_COLOR_PATH}%~%f${vcs_info_msg_0_}%# '
bindkey -e

export EDITOR=vim
export VISUAL=vim

# Portable ls colors across GNU Linux and BSD/macOS (interactive shells only).
if [[ -o interactive ]]; then
  export CLICOLOR=1
  if ls --color=auto / >/dev/null 2>&1; then
    alias ls='ls --color=auto'
  elif ls -G / >/dev/null 2>&1; then
    alias ls='ls -G'
  fi
fi

# Add only existing user tool directories; preserve the inherited PATH.
typeset -U path PATH
for dotfiles_path in "$HOME/.local/bin" "$HOME/bin" "$HOME/go/bin" \
  "/usr/local/go/bin" "$HOME/.cargo/bin" "$HOME/.pulumi/bin" \
  "$HOME/.yarn/bin" "$HOME/.local/share/pnpm" "$HOME/.rvm/bin" \
  "$HOME/opt/processing"; do
  [[ -d "$dotfiles_path" ]] && path=("$dotfiles_path" $path)
done

if [[ -d /opt/homebrew/bin ]]; then path=(/opt/homebrew/bin $path); fi
if [[ -d /usr/local/bin ]]; then path=(/usr/local/bin $path); fi

# Prefer the current Android variable, then its legacy alias, then existing
# platform defaults. Never invent SDK paths; valid caller values take precedence.
typeset dotfiles_android_sdk=''
if [[ -n "${ANDROID_HOME:-}" && -d "$ANDROID_HOME" ]]; then
  dotfiles_android_sdk="$ANDROID_HOME"
elif [[ -n "${ANDROID_SDK_ROOT:-}" && -d "$ANDROID_SDK_ROOT" ]]; then
  dotfiles_android_sdk="$ANDROID_SDK_ROOT"
  export ANDROID_HOME="$ANDROID_SDK_ROOT"
elif [[ -d "$HOME/Library/Android/sdk" ]]; then
  dotfiles_android_sdk="$HOME/Library/Android/sdk"
  export ANDROID_HOME="$dotfiles_android_sdk"
  export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-$dotfiles_android_sdk}"
elif [[ -d "$HOME/Android/Sdk" ]]; then
  dotfiles_android_sdk="$HOME/Android/Sdk"
  export ANDROID_HOME="$dotfiles_android_sdk"
  export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-$dotfiles_android_sdk}"
fi
if [[ -n "$dotfiles_android_sdk" && -d "$dotfiles_android_sdk/platform-tools" ]]; then
  path=("$dotfiles_android_sdk/platform-tools" $path)
fi
unset dotfiles_android_sdk

if [[ -d "$HOME/.nvm" ]]; then
  export NVM_DIR="$HOME/.nvm"
  [[ -s "$NVM_DIR/nvm.sh" ]] && source "$NVM_DIR/nvm.sh"
fi
[[ -f "$HOME/.cargo/env" ]] && source "$HOME/.cargo/env"
[[ -f "$HOME/.nix-profile/etc/profile.d/nix.sh" ]] && source "$HOME/.nix-profile/etc/profile.d/nix.sh"
# Maintain a stable SSH agent symlink for remote sessions (survives tmux reconnects).
# Local desktop sessions (SSH_CONNECTION unset), the dotfiles singleton, and unusable/ambiguous
# incoming sockets are never promoted into ~/.ssh/ssh_auth_sock.
if [[ -n "${SSH_CONNECTION:-}" && -n "${SSH_AUTH_SOCK:-}" ]] && command -v python3 >/dev/null 2>&1; then
  dotfiles_bridge_sock="$HOME/.ssh/ssh_auth_sock"
  dotfiles_singleton_sock="$HOME/.ssh/.dotfiles-agent.sock"
  if [[ "${SSH_AUTH_SOCK:a}" != "${dotfiles_bridge_sock:a}" && "${SSH_AUTH_SOCK:a}" != "${dotfiles_singleton_sock:a}" ]]; then
    dotfiles_ssh_helper="$HOME/.local/share/dotfiles/ssh-auth-sock.py"
    if [[ -f "$dotfiles_ssh_helper" ]]; then
      if python3 -S "$dotfiles_ssh_helper" --home "$HOME" --source "$SSH_AUTH_SOCK" --shell-bridge; then
        export SSH_AUTH_SOCK="$dotfiles_bridge_sock"
      fi
    fi
    unset dotfiles_ssh_helper
  fi
  unset dotfiles_bridge_sock dotfiles_singleton_sock
fi

# Workstation-specific settings load last. Absence is normal.
if [[ -r "$HOME/.zshrc.local" ]]; then
  source "$HOME/.zshrc.local"
fi

# Safely autoload SSH private keys from ~/.ssh in interactive shells after ~/.zshrc.local
# so DOTFILES_SSH_AUTOLOAD overrides (1 = 5-identity cap, 0 = disabled, force = override cap) take effect.
if [[ -o interactive && "${DOTFILES_SSH_AUTOLOAD:-1}" != "0" ]] && command -v python3 >/dev/null 2>&1 && command -v ssh-keygen >/dev/null 2>&1; then
  dotfiles_ssh_helper="$HOME/.local/share/dotfiles/ssh-auth-sock.py"
  if [[ -f "$dotfiles_ssh_helper" ]]; then
    dotfiles_autoload_sock="$(python3 -S "$dotfiles_ssh_helper" --autoload --home "$HOME" --mode "${DOTFILES_SSH_AUTOLOAD:-1}")"
    if [[ -n "$dotfiles_autoload_sock" ]]; then
      export SSH_AUTH_SOCK="$dotfiles_autoload_sock"
      unset SSH_AGENT_PID
    fi
    unset dotfiles_autoload_sock
  fi
  unset dotfiles_ssh_helper
fi
