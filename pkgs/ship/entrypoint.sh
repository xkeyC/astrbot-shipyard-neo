#!/run/current-system/sw/bin/bash
# Docker entrypoint script for Ship container (NixOS, no systemd)
#
# Root stage: link the host's GPU driver libraries, hand /workspace to
# shipyard, then drop to shipyard for good (no capabilities, no_new_privs) and
# run this script again as the user stage. Root never writes into the
# workspace or the caches: the agent controls those paths (a planted symlink
# would make root write where it points).
#
# User stage (also used when the container starts unprivileged, e.g. a pod
# securityContext): package mirrors, the env file, shell startup files,
# built-in skills, Nix bookkeeping, then exec the server under catatonit.
# It runs before the server, so nothing in it may run code the agent left in
# the workspace: commands come from the system profile only, and programs that
# read per-user config get none.

set -e

EXEC_USER=shipyard
# The system profile is root-owned. This script runs its own commands from
# there only: the NixOS PATH starts with ~/.local/bin and ~/.nix-profile/bin,
# which the agent writes, and a planted `catatonit` or `python3` there would
# otherwise run in place of ours (and survive into the next container).
SYS_BIN=/run/current-system/sw/bin
NIX_USER_PROFILE=/nix/var/nix/profiles/per-user/shipyard/profile
MANAGED_MARKER="# Managed by Ship entrypoint"
USER_STAGE_FLAG=--ship-user-stage

quote_shell_value() {
    local value="$1"
    value=${value//\'/\'\\\'\'}
    printf "'%s'" "$value"
}

# ── NixOS environment ───────────────────────────────────
# What a login shell would get (PATH with the system and nix profiles, the
# variables from nix/configuration.nix). Docker starts us with almost nothing.
# NIXOS_PATH is what the server and the agent's commands get; this script
# keeps PATH=$SYS_BIN for itself.
load_nixos_env() {
    export HOME=/workspace USER="$EXEC_USER" LOGNAME="$EXEC_USER"
    export SHELL=$SYS_BIN/bash
    # The image's TMPDIR is root's private one; set-environment gives
    # shipyard /tmp again.
    unset __NIXOS_SET_ENVIRONMENT_DONE TMPDIR TMUX_TMPDIR
    # shellcheck disable=SC1091
    . /etc/set-environment
    # cargo install / bun add -g land here; the NVIDIA runtime puts
    # nvidia-smi & co. in /usr/bin.
    NIXOS_PATH="$PATH:$CARGO_HOME/bin:$BUN_INSTALL/bin:/usr/bin"
    export PATH=$SYS_BIN
}

# ── GPU driver libraries (root) ─────────────────────────
# Nix-built programs look for libcuda & co. in /run/opengl-driver/lib. On a
# NixOS host CDI mounts that directory (and sets NVIDIA_CTK_LIBCUDA_DIR); the
# legacy NVIDIA runtime injects the host's libraries wherever the host keeps
# them (/usr/lib on Arch, /usr/lib/x86_64-linux-gnu on Debian, ...). Link
# whatever was injected.
link_gpu_driver() {
    local dir lib name soname target=/run/opengl-driver/lib
    # Mounted by CDI (NixOS host): nothing to do.
    mountpoint -q /run/opengl-driver && return 0
    mountpoint -q "$target" && return 0
    # Our links from a previous start may point at an older driver's files
    # (left empty in the container layer after a host driver upgrade).
    [ -d "$target" ] && find "$target" -maxdepth 1 -type l -delete
    for dir in ${NVIDIA_CTK_LIBCUDA_DIR:-} /usr/lib64 /usr/lib/x86_64-linux-gnu /usr/lib \
               /usr/local/nvidia/lib64 /usr/local/nvidia/lib; do
        lib=$(ls "$dir"/libcuda.so.* 2>/dev/null | head -n 1)
        [ -n "$lib" ] && [ -s "$(readlink -f "$lib")" ] || continue
        mkdir -p "$target"
        for lib in "$dir"/libcuda.so* "$dir"/libcudadebugger.so* "$dir"/libnvidia-*.so* \
                   "$dir"/libnvcuvid.so* "$dir"/libnvoptix.so* "$dir"/libEGL_nvidia.so* \
                   "$dir"/libGLX_nvidia.so* "$dir"/libGLESv*_nvidia.so*; do
            [ -e "$lib" ] && ln -sfn "$lib" "$target/${lib##*/}"
        done
        # Injected files may carry only the full version (libcuda.so.615.71.09);
        # programs load the soname from the ELF header (libcuda.so.1), and
        # linkers want the bare .so.
        for lib in "$target"/*.so.*; do
            [ -e "$lib" ] || continue
            name=${lib##*/}
            soname=$(readelf -d "$lib" 2>/dev/null | sed -n 's/.*(SONAME).*\[\(.*\)\]/\1/p')
            if [ -n "$soname" ] && [ "$soname" != "$name" ] && [ ! -e "$target/$soname" ]; then
                ln -sfn "$name" "$target/$soname"
            fi
            [ -e "$target/${name%%.so.*}.so" ] || ln -sfn "$name" "$target/${name%%.so.*}.so"
        done
        echo "[ship] linked GPU driver libraries from $dir"
        return 0
    done
}

# ── Host references into /nix/store (root) ──────────────
# CDI on a NixOS host injects host files that refer to host store paths this
# container lacks: the RUNPATH of nvidia-smi & co. and the driver libraries,
# the symlink farm mounted at /run/opengl-driver (mesa, VA-API, Vulkan layers),
# and absolute library paths in EGL/Vulkan/OpenCL JSON files. The agent may
# add new entries to /nix/store, so it could create one of those paths and
# plant a library that root (nvidia-smi, ffmpeg with VA-API, anything using
# EGL/Vulkan) would load. Claim every such path first as an empty root-owned
# directory (replacing one the agent made in an earlier run of this
# container); the user stage registers them so `nix store gc` leaves them alone.
HOST_STORE_PATHS=/run/ship/host-store-paths
STORE_PATH_RE='/nix/store/[a-z0-9]{32}-[A-Za-z0-9+._?=-]+'
host_store_references() {
    local file path target mounts
    # A grep without matches is normal here; it runs in the pipeline's
    # subshell, where errexit would end the whole scan.
    set +e
    # Only files the runtime mounted are read (root must not open anything
    # the agent may have created: a FIFO would hang this, a symlink loop
    # stall it): the host store paths mounted into /nix/store, the injected
    # binaries, and driver files under /run/opengl-driver and the config dirs.
    # Every store path named anywhere in them counts (RUNPATH, the host
    # loader's built-in search dirs, paths libc dlopens, shebangs, JSON).
    mounts=$(awk '$5 ~ "^/nix/store/" {print $5}' /proc/self/mountinfo | cut -d/ -f1-4 | sort -u)
    for path in $mounts; do
        grep -rhaoE "$STORE_PATH_RE" "$path" 2>/dev/null
    done
    for file in /usr/bin/nvidia-*; do
        [ -f "$file" ] && grep -haoE "$STORE_PATH_RE" "$file" 2>/dev/null
    done
    # Symlink targets under the injected driver tree.
    find /run/opengl-driver -type l -exec readlink {} \; 2>/dev/null
    find /run/opengl-driver /usr/share/egl /usr/share/glvnd /usr/share/vulkan /etc/vulkan /etc/OpenCL \
        -type f 2>/dev/null | while read -r file; do
        grep -haoE "$STORE_PATH_RE" "$file" 2>/dev/null
    done
}

guard_host_runpaths() {
    local path
    mkdir -p "$(dirname "$HOST_STORE_PATHS")"
    : > "$HOST_STORE_PATHS"
    host_store_references | grep -oE "^$STORE_PATH_RE" | sort -u | while read -r path; do
        if [ -e "$path" ] || [ -L "$path" ]; then
            if [ "$(stat -c %u "$path")" = 0 ] && [ ! -L "$path" ]; then
                echo "$path" >> "$HOST_STORE_PATHS"
                continue
            fi
            # The agent's: renamed away at once (it may be a huge tree); the
            # user stage deletes it as shipyard.
            mv -f "$path" "/nix/store/.ship-discard-$(basename "$path")-$$" || continue
        fi
        mkdir -m 755 "$path" && echo "$path" >> "$HOST_STORE_PATHS"
    done
    chmod 644 "$HOST_STORE_PATHS"
}

# ── Package mirrors (user) ──────────────────────────────
# Each SHIPYARD_*_MIRROR is translated into the setting its tools read. The
# result is exported here, so the Ship server and everything it starts
# (shell commands, the IPython kernel, terminals) inherit it. Tools' own
# variables (PIP_INDEX_URL, NPM_CONFIG_REGISTRY, ...) set on the container are
# inherited as well and need no translation.
apply_mirrors() {
    if [ -n "${SHIPYARD_PYPI_MIRROR:-}" ]; then
        export PIP_INDEX_URL="$SHIPYARD_PYPI_MIRROR"
        export UV_DEFAULT_INDEX="$SHIPYARD_PYPI_MIRROR"
    fi
    if [ -n "${SHIPYARD_NPM_MIRROR:-}" ]; then
        export NPM_CONFIG_REGISTRY="$SHIPYARD_NPM_MIRROR"
        export BUN_CONFIG_REGISTRY="$SHIPYARD_NPM_MIRROR"
    fi
    if [ -n "${SHIPYARD_RUSTUP_MIRROR:-}" ]; then
        export RUSTUP_DIST_SERVER="${SHIPYARD_RUSTUP_MIRROR%/}"
        export RUSTUP_UPDATE_ROOT="${SHIPYARD_RUSTUP_MIRROR%/}/rustup"
    fi
    if [ -n "${SHIPYARD_PYTHON_MIRROR:-}" ]; then
        export UV_PYTHON_INSTALL_MIRROR="$SHIPYARD_PYTHON_MIRROR"
    fi
    if [ -n "${SHIPYARD_NIX_MIRROR:-}" ]; then
        # Mirrors of cache.nixos.org carry its signatures, so the default
        # trusted key still applies. Several mirrors may be space-separated;
        # they rank before cache.nixos.org (priority 40) in the given order,
        # and the substituters from /etc/nix/nix.conf stay.
        local mirror mirrors="" priority=10
        for mirror in $SHIPYARD_NIX_MIRROR; do
            case "$mirror" in
                *priority=*) ;;
                *\?*) mirror="$mirror&priority=$priority" ;;
                *) mirror="$mirror?priority=$priority" ;;
            esac
            mirrors="${mirrors:+$mirrors }$mirror"
            priority=$((priority + 1))
        done
        export NIX_CONFIG="${NIX_CONFIG:+$NIX_CONFIG
}extra-substituters = $mirrors"
    fi

    # Cargo has no environment variable for source replacement, so the mirror
    # goes into $CARGO_HOME/config.toml. Only a file this script wrote is
    # rewritten or removed; one the agent wrote is left alone.
    local cargo_config="${CARGO_HOME:-/var/cache/shipyard/cargo}/config.toml"
    if [ -e "$cargo_config" ] && { [ ! -f "$cargo_config" ] || [ -L "$cargo_config" ] \
            || ! head -c 256 "$cargo_config" | head -n 1 | grep -qF "$MANAGED_MARKER"; }; then
        if [ -n "${SHIPYARD_CRATES_MIRROR:-}" ]; then
            echo "[ship] $cargo_config was edited in the sandbox; not applying SHIPYARD_CRATES_MIRROR"
        fi
    elif [ -n "${SHIPYARD_CRATES_MIRROR:-}" ]; then
        local registry="$SHIPYARD_CRATES_MIRROR"
        case "$registry" in
            sparse+*|git+*|registry+*) ;;
            *) registry="sparse+${registry%/}/" ;;
        esac
        mkdir -p "$(dirname "$cargo_config")"
        {
            echo "$MANAGED_MARKER from SHIPYARD_CRATES_MIRROR; edit it to take it over."
            echo '[source.crates-io]'
            echo 'replace-with = "shipyard-mirror"'
            echo '[source.shipyard-mirror]'
            printf 'registry = "%s"\n' "$registry"
        } > "$cargo_config"
    else
        rm -f "$cargo_config"
    fi
}

# ── Env file for shell/python execution (user) ──────────
# Always rewritten, so a reused workspace never keeps a stale one.
write_bay_env() {
    local env_file=/workspace/.bay_env.sh name value pair key tmp
    # A fresh file: a planted FIFO (or symlink) at a fixed name would hang or
    # redirect this write.
    tmp=$(mktemp /workspace/.bay_env.sh.XXXXXX)
    {
        echo "# Auto-generated by Ship from runtime environment"
        # Container-level proxy vars reach shell/python user processes.
        for name in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
            value="${!name}"
            if [ -n "$value" ]; then
                printf 'export %s=' "$name"
                quote_shell_value "$value"
                printf '\n'
            fi
        done
        # Profile env from Bay, colon-separated KEY=VALUE pairs.
        if [ -n "${BAY_PROFILE_ENV:-}" ]; then
            local -a env_pairs
            IFS=':' read -ra env_pairs <<< "$BAY_PROFILE_ENV"
            for pair in "${env_pairs[@]}"; do
                if [[ "$pair" == *"="* ]]; then
                    key="${pair%%=*}"
                    # BAY_PROFILE_ENV is split on ':', which cuts values
                    # such as URLs apart (and makes pieces of them look like
                    # pairs). Bay also sets each variable in the container's
                    # environment: names come from here, values from there.
                    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
                    [ -n "${!key+x}" ] || continue
                    value="${!key}"
                    printf 'export %s=' "$key"
                    quote_shell_value "$value"
                    printf '\n'
                fi
            done
        fi
    } > "$tmp"
    chmod 644 "$tmp"
    mv -f "$tmp" "$env_file"
    echo "[ship] generated /workspace/.bay_env.sh from runtime env"
}

# ── Shell startup files (user) ──────────────────────────
# Older images baked a .bashrc/.bash_profile into the workspace that pinned
# PATH to the Ubuntu layout; on a reused workspace that line would hide the
# toolchains, so it is dropped. Missing files get a minimal default.
init_shell_files() {
    local legacy_path_line='export PATH=/opt/conda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
    local rc
    local tmp
    for rc in /workspace/.bashrc /workspace/.bash_profile; do
        # -f: regular files only (a FIFO would block the read).
        if [ -f "$rc" ] && [ ! -L "$rc" ] && grep -qxF "$legacy_path_line" "$rc"; then
            tmp=$(mktemp "$rc.XXXXXX")
            grep -vxF "$legacy_path_line" "$rc" > "$tmp" || true
            mv -f "$tmp" "$rc"
        fi
    done
    if [ ! -e /workspace/.bashrc ]; then
        echo "export PS1='\\u@shipyard:\\w\\$ '" > /workspace/.bashrc
    fi
    if [ ! -e /workspace/.bash_profile ]; then
        echo '[ -f ~/.bashrc ] && . ~/.bashrc' > /workspace/.bash_profile
    fi
}

# ── Python user site (user) ─────────────────────────────
# Python adds ~/.local/lib/pythonX.Y/site-packages to sys.path only if it
# exists at startup; create it so the kernel (started with the server) sees
# what `pip install` puts there later. Scripts pip installed with an older
# image point at that image's interpreter; repoint them at the current one.
init_python_user_site() {
    # -I: no user site, no PYTHON* variables, so nothing the agent put in
    # ~/.local (*.pth, usercustomize.py) runs here. One process for the whole
    # scan (a fork per file would let a huge ~/.local/bin stall the start),
    # regular files only, and a cap on how many it looks at.
    "$SYS_BIN/python3" -I - <<'PY' 2>/dev/null || true
import os, re, site, stat

os.makedirs(site.getusersitepackages(), exist_ok=True)
old = re.compile(rb"^#!/nix/store/[^/]*-sandbox-python3-env/bin/python[0-9.]*")
try:
    entries = os.scandir("/workspace/.local/bin")
except OSError:
    raise SystemExit
with entries:
    for n, entry in enumerate(entries):
        if n >= 5000:
            break
        try:
            st = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 1 << 20:
                continue
            fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                data = f.read()
            if old.match(data):
                tmp = entry.path + ".ship-tmp"
                with open(tmp, "xb") as f:
                    f.write(old.sub(b"#!/run/current-system/sw/bin/python3", data, count=1))
                os.chmod(tmp, st.st_mode & 0o7777)
                os.replace(tmp, entry.path)
        except OSError:
            continue
PY
}

# ── Built-in skills (user) ──────────────────────────────
# Each skill directory in /app/skills/ is individually rm+cp'd so that:
#   - built-in skills are always at the image version (idempotent)
#   - skills from other runtimes (Gull) or upper-layer agents are untouched
# Moves a directory the agent may have filled out of the way at once and
# deletes it in the background, so a huge tree cannot stall the start.
discard_dir() {
    local trash
    [ -e "$1" ] || [ -L "$1" ] || return 0
    trash=$(mktemp -d "$(dirname "$1")/.ship-discard.XXXXXX")
    mv -f "$1" "$trash/" && { rm -rf "$trash" >/dev/null 2>&1 & }
}

inject_skills() {
    local skill_dir skill_name
    [ -d /app/skills ] && [ "$(ls -A /app/skills 2>/dev/null)" ] || return 0
    mkdir -p /workspace/skills
    for skill_dir in /app/skills/*/; do
        [ -d "$skill_dir" ] || continue
        skill_name=$(basename "$skill_dir")
        discard_dir "/workspace/skills/$skill_name"
        cp -r "$skill_dir" "/workspace/skills/$skill_name"
    done
    echo "[ship] injected built-in skills to /workspace/skills/"
}

# ── Host store paths (user) ─────────────────────────────
# CDI on a NixOS host bind-mounts host store paths (the NVIDIA driver, its
# glibc) into /nix/store, and guard_host_runpaths claimed more as empty
# directories. They are not in this store's database, so
# `nix store gc` would try to delete them, fail on the read-only mount and
# stop. Record them as valid and root them. `nix-store --register-validity`
# cannot be used: it chowns the path, which the read-only mount refuses. The
# hash is a placeholder (hashing ~1 GB on every start is not worth it, and
# nothing here ever copies these paths).
register_host_store_mounts() {
    local path db=/nix/var/nix/db/db.sqlite roots=/nix/var/nix/gcroots/host-mounts zero now sql
    # The database is the agent's: a regular file or nothing. One sqlite3
    # process for all paths, killed (SIGKILL: SQLite does not check for
    # interrupts inside a statement) if a crafted schema keeps it busy.
    [ -f "$db" ] && [ ! -L "$db" ] || return 1
    zero=$(printf '%064d' 0)
    now=$(date +%s)
    # Rebuilt from scratch each start (the agent owns gcroots and could fill it).
    discard_dir "$roots"
    mkdir -p "$roots"
    sql="BEGIN;"
    for path in $( {
            awk '$5 ~ "^/nix/store/" {print $5}' /proc/self/mountinfo | cut -d/ -f1-4
            [ -f "$HOST_STORE_PATHS" ] && cat "$HOST_STORE_PATHS"
        } | sort -u); do
        # Valid Nix store path names only (nix32 hash): quoting-safe too.
        [[ "$path" =~ ^/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]+$ ]] || continue
        sql+=" INSERT OR IGNORE INTO ValidPaths (path, hash, registrationTime, narSize) VALUES ('$path', 'sha256:$zero', $now, 0);"
        ln -sfn "$path" "$roots/${path#/nix/store/}"
    done
    sql+=" COMMIT;"
    timeout -s KILL 10 sqlite3 -init /dev/null "$db" "$sql" >/dev/null 2>&1
}

# `nix profile` installs into the profile ~/.nix-profile points at. Keep it
# in /nix, next to the store it refers to: the workspace outlives the
# container, the store does not.
link_nix_profile() {
    ln -sfn "$NIX_USER_PROFILE" /workspace/.nix-profile
}

# What the root stage renamed away in /nix/store (the agent's own trees).
discard_store_leftovers() {
    # One background process for all of them, however many there are.
    { find /nix/store -mindepth 1 -maxdepth 1 -name '.ship-discard-*' \
        -exec rm -rf {} + >/dev/null 2>&1 & }
}

user_stage() {
    local step
    load_nixos_env
    # Preparing mirrors and the workspace must not stop the server, e.g. when
    # started unprivileged on a root-owned volume this user cannot write.
    for step in apply_mirrors write_bay_env init_shell_files init_python_user_site inject_skills \
                link_nix_profile register_host_store_mounts discard_store_leftovers; do
        "$step" || echo "[ship] $step failed; continuing"
    done
    export PATH="$NIXOS_PATH"
    # catatonit stays PID 1 to reap orphaned processes (browsers, background
    # jobs), which the server would leave as zombies counting against the
    # pids limit.
    exec "$SYS_BIN/catatonit" -- "$@"
}

if [ "${1:-}" = "$USER_STAGE_FLAG" ]; then
    shift
    user_stage "$@"
fi

if [ "$(id -u)" != "0" ]; then
    # Already started unprivileged: nothing to fix or drop.
    user_stage "$@"
fi

link_gpu_driver
guard_host_runpaths

# /workspace is a mounted volume that may be root-owned or come from an older
# image. chown -R does not follow symlinks inside the tree.
# A workspace already owned by shipyard is left as is: nothing else writes
# into it, and walking a huge one on every start would stall the start.
mkdir -p /workspace
if [ "$(stat -c %u /workspace)" != "$(id -u "$EXEC_USER")" ]; then
    chown -R "$EXEC_USER:$EXEC_USER" /workspace 2>/dev/null || true
fi
chmod 755 /workspace 2>/dev/null || true

# Drop to shipyard for good: no capabilities, and no_new_privs so that no
# setuid binary can bring root back. The user stage runs from here on, with
# the same PID 1.
exec setpriv --reuid="$EXEC_USER" --regid="$EXEC_USER" --init-groups \
    --inh-caps=-all --bounding-set=-all --no-new-privs -- \
    "$SYS_BIN/bash" "$0" "$USER_STAGE_FLAG" "$@"
