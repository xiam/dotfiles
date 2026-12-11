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
# Read-only, errno-aware, comment-independent SSH-agent protocol probe (RFC 9987 §5.5).
# Prints "<state>\t<nkeys>" on line 1, followed by one SHA256 fingerprint per plain key.
dotfiles_ssh_autoload_probe() {
  local sock_path="$1"
  local timeout="${2:-2.0}"
  python3 -S -c '
import base64, errno, hashlib, os, socket, stat, struct, sys, time
sock_path = sys.argv[1]
timeout = float(sys.argv[2])
if not sock_path:
    print("missing\t0")
    sys.exit(0)
try:
    st = os.stat(sock_path)
except OSError as e:
    if e.errno in (errno.ENOENT, errno.ENOTDIR):
        print("missing\t0")
    else:
        print("ambiguous\t0")
    sys.exit(0)
if not stat.S_ISSOCK(st.st_mode):
    print("ambiguous\t0")
    sys.exit(0)
end = time.monotonic() + timeout
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
try:
    rem = end - time.monotonic()
    if rem <= 0:
        print("ambiguous\t0")
        sys.exit(0)
    s.settimeout(rem)
    try:
        s.connect(sock_path)
    except OSError as e:
        if e.errno == errno.ECONNREFUSED:
            print("refused\t0")
        else:
            print("ambiguous\t0")
        sys.exit(0)
    rem = end - time.monotonic()
    if rem <= 0:
        print("ambiguous\t0")
        sys.exit(0)
    s.settimeout(rem)
    s.sendall(b"\x00\x00\x00\x01\x0b")

    def recv_exact(n):
        chunks = []
        left = n
        while left > 0:
            r = end - time.monotonic()
            if r <= 0:
                raise TimeoutError()
            s.settimeout(r)
            chunk = s.recv(left)
            if not chunk:
                raise EOFError()
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)

    (resp_len,) = struct.unpack(">I", recv_exact(4))
    if resp_len < 5 or resp_len > 16 * 1024 * 1024:
        print("ambiguous\t0")
        sys.exit(0)
    payload = recv_exact(resp_len)
    if payload[0] != 12:
        print("ambiguous\t0")
        sys.exit(0)
    (nkeys,) = struct.unpack_from(">I", payload, 1)
    off = 5
    plain_fps = []
    for _ in range(nkeys):
        if off + 4 > len(payload):
            print("ambiguous\t0")
            sys.exit(0)
        (klen,) = struct.unpack_from(">I", payload, off)
        off += 4
        if off + klen > len(payload):
            print("ambiguous\t0")
            sys.exit(0)
        blob = payload[off : off + klen]
        off += klen
        if off + 4 > len(payload):
            print("ambiguous\t0")
            sys.exit(0)
        (clen,) = struct.unpack_from(">I", payload, off)
        off += 4
        if off + clen > len(payload):
            print("ambiguous\t0")
            sys.exit(0)
        off += clen
        if len(blob) >= 4:
            (tlen,) = struct.unpack_from(">I", blob, 0)
            if 4 + tlen <= len(blob):
                ktype = blob[4 : 4 + tlen].decode("ascii", errors="ignore")
                if "-cert-v" not in ktype:
                    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
                    plain_fps.append(fp)
    if off != len(payload):
        print("ambiguous\t0")
        sys.exit(0)
    state = "populated" if nkeys > 0 else "empty"
    print(f"{state}\t{nkeys}")
    for fp in plain_fps:
        print(fp)
except (OSError, EOFError, struct.error, TimeoutError):
    print("ambiguous\t0")
finally:
    s.close()
' "$sock_path" "$timeout" 2>/dev/null
}

# Maintain a stable SSH agent symlink for remote sessions (survives tmux reconnects).
# Local desktop sessions (SSH_CONNECTION unset), the dotfiles singleton, and unusable/ambiguous
# incoming sockets are never promoted into ~/.ssh/ssh_auth_sock.
if [[ -n "${SSH_CONNECTION:-}" && -n "${SSH_AUTH_SOCK:-}" ]] && command -v python3 >/dev/null 2>&1; then
  dotfiles_bridge_sock="$HOME/.ssh/ssh_auth_sock"
  dotfiles_singleton_sock="$HOME/.ssh/.dotfiles-agent.sock"
  if [[ "${SSH_AUTH_SOCK:a}" != "${dotfiles_bridge_sock:a}" && "${SSH_AUTH_SOCK:a}" != "${dotfiles_singleton_sock:a}" ]]; then
    dotfiles_ssh_helper="$HOME/.local/share/dotfiles/ssh-auth-sock.py"
    if [[ -f "$dotfiles_ssh_helper" ]]; then
      dotfiles_bridge_probe="$(dotfiles_ssh_autoload_probe "$SSH_AUTH_SOCK" 2.0)"
      dotfiles_bridge_state="${${dotfiles_bridge_probe%%$'\n'*}%%$'\t'*}"
      if [[ "$dotfiles_bridge_state" == "populated" || "$dotfiles_bridge_state" == "empty" ]] && python3 "$dotfiles_ssh_helper" --home "$HOME" --source "$SSH_AUTH_SOCK"; then
        export SSH_AUTH_SOCK="$dotfiles_bridge_sock"
      fi
      unset dotfiles_bridge_probe dotfiles_bridge_state
    fi
    unset dotfiles_ssh_helper
  fi
  unset dotfiles_bridge_sock dotfiles_singleton_sock
fi

# Run a command in an isolated process group under a hard wall-clock deadline.
# Keeps the group leader unreaped until after SIGKILL so PGID cannot be recycled.
dotfiles_ssh_autoload_exec() {
  local deadline="$1"
  local grace="$2"
  shift 2
  python3 -S -c '
import os, signal, subprocess, sys, tempfile, time
deadline = float(sys.argv[1])
grace = float(sys.argv[2])
cmd = sys.argv[3:]
with tempfile.TemporaryFile() as out_f:
    p = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=out_f,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    pgid = p.pid
    try:
        rc = p.wait(timeout=deadline)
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
            p.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        sys.exit(124)
    out_f.seek(0)
    sys.stdout.buffer.write(out_f.read())
    sys.exit(rc)
' "$deadline" "$grace" "$@"
}

# Safely autoload SSH private keys from ~/.ssh in interactive shells.
# Controlled via DOTFILES_SSH_AUTOLOAD (1 = 5-identity cap, 0 = disabled, force = override cap).
dotfiles_autoload_ssh_keys() {
  [[ -o interactive ]] || return 0
  emulate -L zsh

  local mode="${DOTFILES_SSH_AUTOLOAD:-1}"
  [[ "$mode" == "0" ]] && return 0

  (( $+commands[python3] && $+commands[ssh-keygen] )) || return 0

  local ssh_dir="$HOME/.ssh"
  [[ -d "$ssh_dir" && ! -L "$ssh_dir" && -r "$ssh_dir" ]] || return 0

  local ssh_add_bin=""
  local -a ssh_add_args
  if [[ "$OSTYPE" == darwin* ]]; then
    if [[ -x /usr/bin/ssh-add ]]; then
      ssh_add_bin="/usr/bin/ssh-add"
      ssh_add_args=( -k --apple-use-keychain )
    elif (( $+commands[ssh-add] )); then
      ssh_add_bin="$commands[ssh-add]"
      ssh_add_args=( -k )
    else
      return 0
    fi
  elif (( $+commands[ssh-add] )); then
    ssh_add_bin="$commands[ssh-add]"
    ssh_add_args=( -k )
  else
    return 0
  fi

  local false_bin=""
  if (( $+commands[false] )); then
    false_bin="$commands[false]"
  elif [[ -x /usr/bin/false ]]; then
    false_bin="/usr/bin/false"
  elif [[ -x /bin/false ]]; then
    false_bin="/bin/false"
  else
    return 0
  fi

  local bridge_sock="$ssh_dir/ssh_auth_sock"
  local singleton_sock="$ssh_dir/.dotfiles-agent.sock"
  local lock_file="$ssh_dir/.dotfiles-ssh-autoload.lock"
  local orig_sock="${SSH_AUTH_SOCK:-}"

  local orig_is_bridge=0
  local orig_is_singleton=0
  if [[ -n "$orig_sock" ]]; then
    [[ "${orig_sock:a}" == "${bridge_sock:a}" || ( -e "$bridge_sock" && "${orig_sock:A}" == "${bridge_sock:A}" ) ]] && orig_is_bridge=1
    [[ "${orig_sock:a}" == "${singleton_sock:a}" || ( -e "$singleton_sock" && "${orig_sock:A}" == "${singleton_sock:A}" ) ]] && orig_is_singleton=1
  fi

  local probe_out probe_header probe_state
  probe_out="$(dotfiles_ssh_autoload_probe "$orig_sock" 2.0)"
  probe_header="${probe_out%%$'\n'*}"
  probe_state="${probe_header%%$'\t'*}"

  [[ "$probe_state" == "ambiguous" || -z "$probe_state" ]] && return 0

  # Never mutate a reachable managed forwarding bridge (even if SSH_CONNECTION was cleared)
  # or any reachable forwarded agent in a remote SSH session.
  if [[ "$probe_state" == "populated" || "$probe_state" == "empty" ]]; then
    if (( orig_is_bridge )); then
      return 0
    fi
    if [[ -n "${SSH_CONNECTION:-}" ]] && (( ! orig_is_singleton )); then
      return 0
    fi
  fi

  local need_singleton=0
  local check_singleton=0
  local target_sock=""
  if [[ "$probe_state" == "populated" || "$probe_state" == "empty" ]]; then
    target_sock="$orig_sock"
    (( orig_is_singleton )) && check_singleton=1
  else
    # missing or refused: never start a duplicate ssh-agent on macOS.
    [[ "$OSTYPE" == darwin* ]] && return 0
    (( $+commands[ssh-agent] )) || return 0
    need_singleton=1
    check_singleton=1
    target_sock="$singleton_sock"
  fi

  # Discover candidate private keys and derive private-key-bound fingerprints.
  local -a raw_candidates cand_gids cand_paths
  raw_candidates=( "$ssh_dir"/id_{ed25519,rsa,ecdsa}*(N-.) )
  (( ${#raw_candidates} == 0 )) && return 0

  local key first_line pub_line fp_line fp unverified_n=0
  for key in "${raw_candidates[@]}"; do
    [[ -r "$key" ]] || continue
    [[ "$key" == *.pub || "$key" == *-cert || "$key" == *-cert.* ]] && continue
    IFS= read -r first_line < "$key" 2>/dev/null || continue
    [[ "$first_line" == "-----BEGIN "* ]] || continue

    pub_line="$(ssh-keygen -y -P "" -f "$key" </dev/null 2>/dev/null)"
    if [[ -n "$pub_line" ]]; then
      fp_line="$(printf '%s\n' "$pub_line" | ssh-keygen -lf - 2>/dev/null)"
      fp="${${=fp_line}[2]}"
      if [[ -n "$fp" ]]; then
        cand_gids+=( "$fp" )
        cand_paths+=( "$key" )
      fi
    elif [[ "$OSTYPE" == darwin* ]]; then
      fp=""
      local pem_prefix="-----BEGIN "
      local pem_openssh="${pem_prefix}OPENSSH PRIVATE KEY-----"
      if [[ "$first_line" == "${pem_openssh}"* ]]; then
        fp="$(python3 -S -c '
import base64, hashlib, struct, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8", errors="ignore") as f:
        lines = f.read().splitlines()
    pem_prefix = "-----BEGIN "
    if not lines or lines[0].strip() != pem_prefix + "OPENSSH PRIVATE KEY-----":
        sys.exit(0)
    body = "".join(l.strip() for l in lines[1:] if not l.startswith("-----"))
    raw = base64.b64decode(body)
    magic = b"openssh-key-v1\x00"
    if not raw.startswith(magic):
        sys.exit(0)
    off = len(magic)
    for _ in range(3):
        (n,) = struct.unpack_from(">I", raw, off)
        off += 4 + n
    (nkeys,) = struct.unpack_from(">I", raw, off)
    off += 4
    if nkeys < 1:
        sys.exit(0)
    (plen,) = struct.unpack_from(">I", raw, off)
    pub_blob = raw[off + 4 : off + 4 + plen]
    if len(pub_blob) == plen:
        print("SHA256:" + base64.b64encode(hashlib.sha256(pub_blob).digest()).decode("ascii").rstrip("="))
except Exception:
    pass
' "$key" 2>/dev/null)"
      fi
      if [[ -n "$fp" ]]; then
        cand_gids+=( "$fp" )
        cand_paths+=( "$key" )
      else
        unverified_n=$(( unverified_n + 1 ))
        cand_gids+=( "unverified:${unverified_n}" )
        cand_paths+=( "$key" )
      fi
    fi
  done

  (( ${#cand_paths} == 0 )) && return 0

  # Validate ~/.ssh permissions, non-blockingly bootstrap the lock inode (O_NONBLOCK|O_NOFOLLOW),
  # and verify the singleton socket path before acquiring flock.
  python3 -S -c '
import errno, os, stat, sys
ssh_dir, lock_file, singleton_sock, check_singleton = sys.argv[1:5]
uid = os.getuid()
try:
    ds = os.lstat(ssh_dir)
except OSError:
    sys.exit(1)
if not stat.S_ISDIR(ds.st_mode) or stat.S_ISLNK(ds.st_mode) or ds.st_uid != uid or (ds.st_mode & 0o022):
    sys.exit(1)
flags = os.O_CREAT | os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
try:
    fd = os.open(lock_file, flags, 0o600)
except OSError:
    sys.exit(1)
try:
    ls = os.fstat(fd)
    if not stat.S_ISREG(ls.st_mode) or ls.st_uid != uid:
        sys.exit(1)
finally:
    os.close(fd)
if check_singleton == "1":
    if len(singleton_sock.encode("utf-8")) > 104:
        sys.exit(1)
    try:
        ss = os.lstat(singleton_sock)
    except OSError as e:
        if e.errno != errno.ENOENT:
            sys.exit(1)
    else:
        if stat.S_ISLNK(ss.st_mode) or not stat.S_ISSOCK(ss.st_mode) or ss.st_uid != uid:
            sys.exit(1)
' "$ssh_dir" "$lock_file" "$singleton_sock" "$check_singleton" 2>/dev/null || return 0

  local lock_fd=""
  zmodload zsh/system 2>/dev/null || return 0
  zsystem flock -t 2 -f lock_fd "$lock_file" 2>/dev/null || return 0

  {
    if (( need_singleton )); then
      local s_out s_header s_state
      s_out="$(dotfiles_ssh_autoload_probe "$singleton_sock" 2.0)"
      s_header="${s_out%%$'\n'*}"
      s_state="${s_header%%$'\t'*}"
      if [[ "$s_state" == "refused" ]]; then
        python3 -S -c '
import errno, os, socket, stat, sys
p = sys.argv[1]
try:
    st = os.lstat(p)
except OSError:
    sys.exit(1)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
    sys.exit(1)
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(1.0)
try:
    s.connect(p)
    sys.exit(1)
except OSError as e:
    if e.errno != errno.ECONNREFUSED:
        sys.exit(1)
finally:
    s.close()
os.unlink(p)
' "$singleton_sock" 2>/dev/null || return 0
        dotfiles_ssh_autoload_exec 5 0.25 "$commands[ssh-agent]" -s -a "$singleton_sock" >/dev/null || return 0
      elif [[ "$s_state" == "missing" ]]; then
        dotfiles_ssh_autoload_exec 5 0.25 "$commands[ssh-agent]" -s -a "$singleton_sock" >/dev/null || return 0
      elif [[ "$s_state" != "populated" && "$s_state" != "empty" ]]; then
        return 0
      fi
    fi

    local live_out live_header live_state existing_count
    live_out="$(dotfiles_ssh_autoload_probe "$target_sock" 2.0)"
    local -a live_lines
    live_lines=( "${(@f)live_out}" )
    live_header="${live_lines[1]:-}"
    live_state="${live_header%%$'\t'*}"
    existing_count="${live_header#*$'\t'}"
    [[ "$live_state" == "populated" || "$live_state" == "empty" ]] || return 0
    [[ "$existing_count" == <-> ]] || return 0

    if (( need_singleton )) && (( ! orig_is_bridge )); then
      export SSH_AUTH_SOCK="$singleton_sock"
    fi

    typeset -A loaded_plain_fps group_seen
    local line
    for line in "${live_lines[@]:1}"; do
      [[ -n "$line" ]] && loaded_plain_fps[$line]=1
    done

    local -a missing_gids missing_paths
    local i gid missing_slots=0
    for (( i = 1; i <= ${#cand_paths}; i++ )); do
      gid="$cand_gids[i]"
      key="$cand_paths[i]"
      if [[ "$gid" != unverified:* ]] && (( ${+loaded_plain_fps[$gid]} )); then
        continue
      fi
      if (( ! ${+group_seen[$gid]} )); then
        group_seen[$gid]=1
        missing_slots=$(( missing_slots + 1 ))
      fi
      missing_gids+=( "$gid" )
      missing_paths+=( "$key" )
    done

    (( missing_slots == 0 )) && return 0

    local projected_total=$(( existing_count + missing_slots ))
    if [[ "$mode" != "force" ]] && (( projected_total > 5 )); then
      print -u2 -- "dotfiles: skipped SSH key autoload (${existing_count} loaded + ${missing_slots} new = ${projected_total} > 5 identity limit; set DOTFILES_SSH_AUTOLOAD=force or =0 in ~/.zshrc.local)"
      return 0
    fi

    typeset -A group_done
    for (( i = 1; i <= ${#missing_paths}; i++ )); do
      gid="$missing_gids[i]"
      key="$missing_paths[i]"
      (( ${+group_done[$gid]} )) && continue
      if SSH_AUTH_SOCK="$target_sock" \
         SSH_ASKPASS="$false_bin" \
         SSH_ASKPASS_REQUIRE=force \
         DISPLAY=1 \
         dotfiles_ssh_autoload_exec 5 0.25 "$ssh_add_bin" "${ssh_add_args[@]}" "$key" >/dev/null; then
        group_done[$gid]=1
      fi
    done
  } always {
    [[ -n "$lock_fd" ]] && zsystem flock -u "$lock_fd" 2>/dev/null
  }

  return 0
}

# Workstation-specific settings load last. Absence is normal.
if [[ -r "$HOME/.zshrc.local" ]]; then
  source "$HOME/.zshrc.local"
fi

# Run SSH key autoloading after ~/.zshrc.local so DOTFILES_SSH_AUTOLOAD overrides take effect.
dotfiles_autoload_ssh_keys
