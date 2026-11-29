# Ship 镜像：容器里是一套 NixOS（flake.nix + nix/configuration.nix）。
#
# builder 阶段用 Nix 构建 NixOS system，把它的闭包连同 Nix 数据库拷进 /rootfs；
# 最终镜像从 scratch 开始，只有这份 /nix，构建时激活一次（生成 /etc、用户、
# /run/current-system），运行时不启动 systemd，由 entrypoint.sh 降权启动 Ship。
#
# ── Proxy support ──────────────────────────────────────
# Pass via --build-arg HTTP_PROXY=... HTTPS_PROXY=... NO_PROXY=...
# NOTE: before first FROM only ARG is allowed (no ENV).
ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy
# Override when Docker Hub is unreachable, e.g. docker.m.daocloud.io/nixos/nix:2.35.6
ARG NIX_IMAGE=nixos/nix:2.35.6

# ===== 构建 NixOS system =====
FROM ${NIX_IMAGE} AS builder

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

# 构建期镜像源，可选：不传就只用 cache.nixos.org（和 CUDA 的 cache.nixos-cuda.org）。
#   NIX_MIRROR   cache.nixos.org 的镜像（如 …/nix-channels/store），可空格分隔多个，优先使用
# flake 输入（nixpkgs、nix-index-database）从 GitHub 下载，需要时走代理。
# 运行期的镜像源由容器环境变量 SHIPYARD_*_MIRROR 决定（见 entrypoint.sh），与这里无关。
ARG NIX_MIRROR

# 下载源写进 builder 的 nix.conf：cache.nixos.org 之前先试 NIX_MIRROR，CUDA 在 cache.nixos-cuda.org。
RUN substituters="" && \
    for m in ${NIX_MIRROR}; do substituters="$substituters $m"; done && \
    printf '%s\n' \
      'experimental-features = nix-command flakes' \
      'sandbox = false' \
      "substituters =$substituters https://cache.nixos.org/ https://cache.nixos-cuda.org" \
      'extra-trusted-public-keys = cache.nixos-cuda.org:74DUi4Ye579gUqzH4ziL9IyiJBlDpMRn9MBN8oNan9M=' \
      'connect-timeout = 10' \
      >> /etc/nix/nix.conf

WORKDIR /src

# 分两层构建：先只用 flake.nix、flake.lock 和 nix/packages.nix 构建全部预装软件（.#heavy：
# CUDA、Python 环境、Rust、Node…），这一层只在它们变化时重跑；改 configuration.nix
# 只重跑下面那层，构建剩下的少量东西。
COPY flake.nix flake.lock ./
COPY nix/packages.nix ./nix/packages.nix
RUN export HTTP_PROXY="${HTTP_PROXY}" HTTPS_PROXY="${HTTPS_PROXY}" \
           http_proxy="${http_proxy}" https_proxy="${https_proxy}" \
           NO_PROXY="${NO_PROXY}" no_proxy="${no_proxy}" && \
    nix build --print-build-logs --out-link /src/heavy .#heavy

COPY nix ./nix
RUN export HTTP_PROXY="${HTTP_PROXY}" HTTPS_PROXY="${HTTPS_PROXY}" \
           http_proxy="${http_proxy}" https_proxy="${https_proxy}" \
           NO_PROXY="${NO_PROXY}" no_proxy="${no_proxy}" && \
    nix build --print-build-logs --out-link /src/system .#system

# 闭包和它的 Nix 数据库拷进 /rootfs/nix；system profile 指向这份 system，
# 同时也是它的 GC root（agent 跑 `nix store gc` 不会删掉系统）。
RUN system="$(readlink -f /src/system)" && \
    nix --extra-experimental-features nix-command copy --no-check-sigs --to /rootfs "$system" && \
    mkdir -p /rootfs/nix/var/nix/profiles/per-user/shipyard /rootfs/nix/var/nix/gcroots \
             /rootfs/bin /rootfs/etc /rootfs/tmp /rootfs/run /rootfs/var && \
    ln -s "$system" /rootfs/nix/var/nix/profiles/system-1-link && \
    ln -s system-1-link /rootfs/nix/var/nix/profiles/system && \
    ln -s /nix/var/nix/profiles /rootfs/nix/var/nix/gcroots/profiles && \
    ln -s "$system/sw/bin/sh" /rootfs/bin/sh && \
    ln -s /run/current-system/sw/bin/bash /rootfs/bin/bash

# ===== 最终镜像 =====
FROM scratch

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY
ARG http_proxy
ARG https_proxy
ARG no_proxy

# store 里的系统归 root：入口脚本以 root 执行其中的 bash、set-environment 等，agent
# 不能改。/nix/store 和 /nix/var/nix 是 root:shipyard 1775（同多用户 Nix），agent 能往里
# 加新条目，不能改、删、换 root 的；单用户 Nix 要写的 db、gcroots、temproots 等归 shipyard。
# profiles 归 root：root 的 PATH 里有 /nix/var/nix/profiles/default/bin，agent 不能在那里放东西。
# root 的 nix 用 dummy store（/root/.config/nix/nix.conf）：store 数据库归 agent，agent 能抢先
# 登记任意路径，root 在容器里跑 nix / comma 就会执行它们。这个容器里只有 shipyard 用 nix。
COPY --from=builder /rootfs/nix /nix
COPY --from=builder /rootfs/bin /bin
COPY --from=builder /rootfs/etc /etc
COPY --from=builder /rootfs/tmp /tmp
COPY --from=builder /rootfs/run /run
COPY --from=builder /rootfs/var /var

ENV PATH=/run/current-system/sw/bin
# 传统 NVIDIA runtime 按镜像配置里的这个变量决定注入哪些驱动库（video：NVENC/NVDEC）。
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility,video

COPY nix/claim-missing-store-paths.sh /app-build/claim-missing-store-paths.sh

# 激活 NixOS：/etc、用户和组、/bin/sh、/usr/bin/env、/run/current-system；
# 再跑一遍 systemd 开机时会跑的 tmpfiles（/lib64 的 nix-ld 加载器、/root、/var/lib…）。
# 然后定 /nix 的归属（见上），/usr/bin/bash 给 Arch 风格的 shebang。
RUN /nix/var/nix/profiles/system/activate && \
    systemd-tmpfiles --create --remove --boot \
        --exclude-prefix=/dev --exclude-prefix=/proc --exclude-prefix=/sys --exclude-prefix=/nix && \
    test -e /lib64/ld-linux-x86-64.so.2 && \
    ln -sfn /run/current-system/sw/bin/bash /usr/bin/bash && \
    chown root:shipyard /nix/store && chmod 1775 /nix/store && \
    { [ ! -d /nix/store/.links ] || chown shipyard:shipyard /nix/store/.links; } && \
    chown -R root:root /nix/var && chmod 755 /nix/var && \
    chown root:shipyard /nix/var/nix && chmod 1775 /nix/var/nix && \
    mkdir -p /nix/var/nix/gcroots/auto /nix/var/nix/gcroots/per-user/shipyard /nix/var/nix/temproots \
             /nix/var/nix/gc-socket /nix/var/nix/builds /nix/var/nix/userpool /nix/var/log/nix && \
    touch /nix/var/nix/gc.lock && \
    /run/current-system/sw/bin/bash /app-build/claim-missing-store-paths.sh && rm -rf /app-build && \
    chown -R 1000:1000 /nix/var/nix/db /nix/var/nix/gcroots /nix/var/nix/temproots \
             /nix/var/nix/gc-socket /nix/var/nix/builds /nix/var/nix/userpool /nix/var/nix/gc.lock \
             /nix/var/nix/profiles/per-user/shipyard /nix/var/log/nix && \
    chmod 1777 /tmp && install -d -m 1777 /var/tmp && \
    install -d -o shipyard -g shipyard -m 755 /workspace /var/cache/shipyard && \
    install -d -m 700 /root/.config /root/.config/nix /root/tmp && \
    echo 'store = dummy://' > /root/.config/nix/nix.conf && \
    install -d -m 755 /app

# camoufox-cli：给 agent 用的反指纹浏览器 CLI（snapshot 出带 ref 的可访问性树，
# 按 ref 点击/填写）。它锁定的 camoufox / playwright 版本与 nixpkgs 不一致，
# 所以装进 root 拥有的独立 venv（agent 改不动），命令由系统包里的 wrapper 提供。
#   PYPI_MIRROR  PyPI simple index（可选，与运行期的 SHIPYARD_PYPI_MIRROR 无关）
ARG PYPI_MIRROR
ARG CAMOUFOX_CLI_VERSION=0.8.0
RUN export HTTP_PROXY="${HTTP_PROXY}" HTTPS_PROXY="${HTTPS_PROXY}" \
           http_proxy="${http_proxy}" https_proxy="${https_proxy}" \
           NO_PROXY="${NO_PROXY}" no_proxy="${no_proxy}" && \
    if [ -n "${PYPI_MIRROR}" ]; then export UV_DEFAULT_INDEX="${PYPI_MIRROR}"; fi && \
    uv venv --no-cache --python /run/current-system/sw/bin/python3 /opt/camoufox-cli && \
    uv pip install --no-cache --python /opt/camoufox-cli/bin/python "camoufox-cli==${CAMOUFOX_CLI_VERSION}" && \
    bash -lc '/opt/camoufox-cli/bin/python -c "from camoufox_cli.install import ensure_mmdb; ensure_mmdb()"' && \
    ls /opt/camoufox-cli/lib/python3*/site-packages/camoufox/GeoLite2-City.mmdb && \
    find /opt/camoufox-cli -type d -name __pycache__ -prune -exec rm -rf {} +

# GeoIP 库（--proxy 时按出口 IP 伪装时区/语言）放在 camoufox 包目录里，上面以 root 下好。
# Camoufox 浏览器和插件下载到 $XDG_CACHE_HOME/camoufox（容器本地，归 shipyard），
# 从 GitHub releases 下载，需要时走代理。
USER shipyard
RUN export HTTP_PROXY="${HTTP_PROXY}" HTTPS_PROXY="${HTTPS_PROXY}" \
           http_proxy="${http_proxy}" https_proxy="${https_proxy}" \
           NO_PROXY="${NO_PROXY}" no_proxy="${no_proxy}" && \
    bash -lc 'camoufox-cli install && camoufox-cli --version'

# 预热 matplotlib 字体缓存（$XDG_CACHE_HOME/matplotlib），运行时不用再扫字体。
RUN bash -l <<'EOF'
python3 - <<'PY'
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt

fm._load_fontmanager(try_read_cache=False)
names = {f.name for f in fm.fontManager.ttflist}
assert "Noto Sans CJK SC" in names, sorted(names)
fig, ax = plt.subplots()
ax.set_title("Font cache warmup")
plt.close(fig)
print("matplotlib font cache warmed up")
PY
EOF

USER root

# 构建过程中以 shipyard 身份写进 /workspace（HOME）的东西不进镜像：workspace 是挂载卷。
RUN find /workspace -mindepth 1 -delete

WORKDIR /app

# 复制项目文件（依赖 .dockerignore 排除不需要的文件）
COPY . .

# root 的临时文件放在私有目录，包括不经登录 shell 的 `docker exec -u 0 …`（pip 在 $TMPDIR 下构建时，
# cargo 会往上级目录找 .cargo/config.toml，/tmp 是 agent 也能写的）。入口脚本的 user stage
# 给 shipyard 设回 /tmp。放在最后：前面以 shipyard 跑的构建步骤用的是 /tmp。
ENV TMPDIR=/root/tmp TMUX_TMPDIR=/root/tmp

# 暴露端口
EXPOSE 8123

# 入口脚本以 root 修正 workspace 权限、接上宿主机的 GPU 驱动库，
# 然后降权为 shipyard（无 capability、no_new_privs）启动 Ship，之后容器里不再有 root 进程。
ENTRYPOINT ["/run/current-system/sw/bin/bash", "/app/entrypoint.sh"]

CMD ["/etc/ship/run"]
