# Docker Compose 生产部署

Bay + Ship + Gull 的 Docker Compose 自包含生产部署方案。

## 架构

```
┌──────────────────────────────────────────────────────┐
│  Docker Host                                          │
│                                                       │
│  ┌─────────────────────────────────────────────────┐  │
│  │  bay-network (bridge)                           │  │
│  │                                                  │  │
│  │  ┌──────────┐                                   │  │
│  │  │  Bay     │ :8114 ──→ Host :8114              │  │
│  │  │ (API GW) │                                   │  │
│  │  └────┬─────┘                                   │  │
│  │       │  container_network 直连                  │  │
│  │       ├──→ Ship Pod (sandbox-xxx)               │  │
│  │       ├──→ Ship Pod (sandbox-yyy)               │  │
│  │       └──→ Gull Pod (sandbox-zzz-browser)       │  │
│  │                                                  │  │
│  └─────────────────────────────────────────────────┘  │
│                                                       │
│  bay-data volume    ← SQLite 数据库                  │
│  bay-cargos volume  ← Cargo 持久化存储               │
└──────────────────────────────────────────────────────┘
```

## 前置条件

- Docker Engine 24+ (带 Compose v2 插件)
- 镜像已通过 CD 自动推送到 GHCR（`ghcr.io/astrbotdevs/shipyard-neo-{bay,ship,gull}`）
- 使用 `resources.gpus: all` 的 Ship profile 还要求宿主机已安装 NVIDIA
  驱动和 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)

## 快速开始

```bash
# 1. 编辑 config.yaml，搜索 CHANGE-ME 修改必须项：
#    - security.api_key → 设置强随机密钥 (e.g. `openssl rand -hex 32`)
#      （若同时设置 BAY_API_KEY 环境变量，则 BAY_API_KEY 优先）
vi config.yaml

# 2. 启动
docker compose up -d

# 3. 验证健康
curl http://localhost:8114/health

# 4. 查看日志
docker compose logs -f bay
```

## AstrBot 联合部署

使用 overlay compose 文件将 AstrBot 加入 Bay 编排：

```bash
# 启动 Bay + AstrBot
docker compose -f docker-compose.yaml -f docker-compose.with-astrbot.yaml up -d

# 查看日志
docker compose -f docker-compose.yaml -f docker-compose.with-astrbot.yaml logs -f
```

启动后：

1. **打开 Dashboard**: http://localhost:6185（默认用户名密码: astrbot）
2. **配置 Computer Use**:
   - 运行环境 → `sandbox`
   - 沙箱环境驱动器 → `shipyard_neo`
   - Endpoint → `http://bay:8114`（Docker 内部 DNS）
   - 访问令牌 → **留空**（自动从 bay-data 卷发现）
3. **保存** — 应显示 "保存成功~"

> **原理**: AstrBot 以只读方式挂载 Bay 的 `bay-data` 卷，通过 `BAY_DATA_DIR=/bay-data` 环境变量让 `_discover_bay_credentials()` 自动找到 `credentials.json` 中的 API Key。

## 文件说明

| 文件 | 说明 |
|------|------|
| `docker-compose.yaml` | Compose 编排文件，定义 Bay 服务、网络、存储卷 |
| `docker-compose.with-astrbot.yaml` | AstrBot overlay，联合部署 Bay + AstrBot |
| `config.yaml` | Bay 完整配置（profiles、driver、GC 等） |
| `README.md` | 本文档 |

## 配置

所有配置集中在 [`config.yaml`](config.yaml)，已针对生产环境优化：

- **驱动模式**: `container_network` — Bay 和 Ship/Gull 处于同一 Docker 网络，通过容器 IP 直连
- **端口映射**: 禁用 (`publish_ports: false`) — sandbox 容器不暴露宿主机端口，减少攻击面
- **认证**: 强制要求 API Key (`allow_anonymous: false`)
  - API Key 读取优先级：`BAY_API_KEY` > `security.api_key` >（首次启动且 DB 为空时）自动生成
- **GC**: 启用自动回收（包括 orphan container 检测），每 5 分钟一轮
- **Profile**: 只有一个 `python-gpu`，也是 Bay 的默认 profile：4 CPU / 8 GiB 内存 /
  20 GiB 磁盘 + 全部 NVIDIA GPU，不启用 warm pool（不预先占着 GPU）
- **磁盘预算**: `resources.disk: "20g"` 算的是 workspace 加上容器在 workspace 之外写下的
  内容（可写层，例如 agent 用 `nix shell`/comma 拉的包）。Docker 在 overlay2/btrfs 上限不了
  这两样，所以由 GC 的 `disk_usage` 任务每轮测量：达到 `gc.disk_usage.warn_ratio`（默认 0.7）
  时 `GET /v1/sandboxes/{id}/disk` 返回给 agent 看的 `warning`，客户端（AstrBot）在 agent
  下次用沙箱时以独立消息转告；用满时销毁该沙箱的容器（workspace 保留），并给出
  `reclaim_notice`。测量结果只在 Bay 进程内存里，重启后下一轮 GC 重新测

### 代理配置

如果需要让 sandbox 内的 Python / Shell 使用代理，不要只写 Docker `build.args`；`build.args` 只在构建镜像时生效，不会传给 Bay 运行时，也不会传给 Bay 动态创建的 Ship/Gull 容器。

推荐在 `docker-compose.yaml` 的 `bay.environment` 中启用 Bay 代理注入：

```yaml
environment:
  - BAY_PROXY__ENABLED=true
  - BAY_PROXY__HTTP_PROXY=http://host.docker.internal:7890
  - BAY_PROXY__HTTPS_PROXY=http://host.docker.internal:7890
  - BAY_PROXY__NO_PROXY=127.0.0.1,localhost,bay,bay-network
```

也可以在 `config.yaml` 的 `proxy:` 段配置同样的值。配置后需要重建 Bay 容器，并新建 sandbox；已存在的 sandbox 不会自动更新环境变量。

### 沙箱包管理镜像源

Ship 容器里是一套 NixOS，agent 以非 root 用户 `shipyard` 运行：预装软件都是 NixOS 系统包，
其他程序用 `nix shell nixpkgs#<pkg>` 或 comma（`, <command>`）临时运行（单用户 Nix，store
归 shipyard 所有）；Python 库 `pip install` 装到 `~/.local`，npm 全局包装到 `~/.local/bin`。
这些工具的镜像源通过 profile 的 `env` 注入，Ship 的入口脚本在容器启动时把下面的变量翻译成
各工具自己的设置，Python、Shell 和终端里都生效：

| 变量 | 作用于 | 示例 |
|------|--------|------|
| `SHIPYARD_PYPI_MIRROR` | pip（`PIP_INDEX_URL`）、uv（`UV_DEFAULT_INDEX`） | `https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple` |
| `SHIPYARD_NPM_MIRROR` | npm / bun registry | `https://registry.npmmirror.com` |
| `SHIPYARD_RUSTUP_MIRROR` | agent 自己用 `nix shell nixpkgs#rustup` 时的 rustup | `https://mirrors.tuna.tsinghua.edu.cn/rustup` |
| `SHIPYARD_CRATES_MIRROR` | cargo 的 crates.io 源替换（写入 `$CARGO_HOME/config.toml`） | `https://mirrors.tuna.tsinghua.edu.cn/crates.io-index/` |
| `SHIPYARD_NIX_MIRROR` | Nix substituters，排在 cache.nixos.org 之前（`extra-substituters`，带 priority） | `https://mirrors.tuna.tsinghua.edu.cn/nix-channels/store` |
| `SHIPYARD_PYTHON_MIRROR` | `uv python install` 下载的 Python 构建 | `https://registry.npmmirror.com/-/binary/python-build-standalone` |

```yaml
profiles:
  - id: python-gpu
    env:
      SHIPYARD_PYPI_MIRROR: "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple"
      SHIPYARD_NPM_MIRROR: "https://registry.npmmirror.com"
      SHIPYARD_CRATES_MIRROR: "https://mirrors.tuna.tsinghua.edu.cn/crates.io-index/"
      SHIPYARD_NIX_MIRROR: "https://mirrors.tuna.tsinghua.edu.cn/nix-channels/store"
```

- 不设置的变量不生效，工具使用各自的官方源。
- `SHIPYARD_CRATES_MIRROR` 不带协议前缀时按 sparse 索引处理（自动加 `sparse+`）；
  也可以直接写 `sparse+...` 或 `git+...`。入口脚本只改写自己生成的
  `config.toml`，agent 在沙箱里改过的文件不会被覆盖。
- `SHIPYARD_NIX_MIRROR` 可以写多个，用空格分隔，按顺序优先；cache.nixos.org 和
  CUDA 的 cache.nixos-cuda.org 始终保留兜底。
- registry 里的 `nixpkgs` 就是构建这套系统用的那份 nixpkgs（已在 store 里），求值不需要
  下载，`nix shell` 拿到的包和系统包同一版本；运行期 Nix 只从 substituters 下载二进制。
- 旧的 `SHIPYARD_CONDA_MIRROR`、`SHIPYARD_PACMAN_MIRROR` 已无作用（镜像里没有 conda 和 pacman），
  留在配置里也无害。
- 工具自己的变量（`PIP_INDEX_URL`、`UV_DEFAULT_INDEX`、`NPM_CONFIG_REGISTRY`、
  `NIX_CONFIG`、`HF_ENDPOINT` 等）直接写进 `env` 同样有效。
- 和代理一样，修改后需要新建 sandbox 才会生效。

构建镜像时的下载源用 build args 指定，和运行期无关，全部可选，不传就走官方源：

| build arg | 作用 | 示例 |
|-----------|------|------|
| `NIX_IMAGE` | 构建 NixOS 用的 Nix 镜像（默认 `nixos/nix:2.35.6`） | `docker.m.daocloud.io/nixos/nix:2.35.6` |
| `NIX_MIRROR` | cache.nixos.org 的镜像，可空格分隔多个 | `https://mirrors.tuna.tsinghua.edu.cn/nix-channels/store` |
| `PYPI_MIRROR` | 安装 camoufox-cli 用的 PyPI | `https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple` |

flake 输入（nixpkgs、nix-index-database）、Camoufox 浏览器和 GeoIP 库都从 GitHub 下载，
国内构建需要传 `HTTP_PROXY`/`HTTPS_PROXY` build args。`pkgs/ship/Makefile` 的 `make build`
和 `dev/docker-compose.yaml` 的 ship 构建默认带上国内镜像；`make build MIRROR_ARGS=` 则全部走官方源。

### Ship 镜像：NixOS

`pkgs/ship/flake.nix` + `pkgs/ship/nix/configuration.nix` 定义容器里的 NixOS
（`boot.isContainer`）。Dockerfile 的 builder 阶段用 Nix 构建这套系统，最终镜像从
`scratch` 开始，只含它的闭包，构建时激活一次（`/etc`、用户、`/run/current-system`，
外加 systemd-tmpfiles 建的 `/lib64` nix-ld 加载器等）。容器不跑 systemd：入口脚本以 root
修正 workspace、链接 GPU 驱动库，然后降权为 shipyard（无 capability、no_new_privs），
以 shipyard 写镜像源配置、注入内置技能，再在 catatonit 下启动 Ship。预装软件和 Python 环境在
`nix/packages.nix`（`systemPackages`、`sandboxPython`），系统设置在 `nix/configuration.nix`，
`nix flake update` 升级 nixpkgs。

浏览器是 camoufox-cli + Camoufox（在 C++ 层伪装指纹的 Firefox），装在 root 拥有的
`/opt/camoufox-cli`（它锁定的 camoufox/playwright 版本和 nixpkgs 不一致），浏览器本体在
`/var/cache/shipyard/camoufox`；镜像里不再有 Playwright/Chromium。

### Ship 容器的隔离（运维须知）

- agent 以 shipyard（uid 1000）运行，没有 root、没有 capability（no_new_privs）。系统（/nix/store 里的闭包、
  /etc、/run、/app、/opt/camoufox-cli）归 root；agent 能写 `/workspace`、`/var/cache/shipyard`、`/tmp`、单用户 Nix
  的数据库，并能往 `/nix/store`、`/nix/var/nix` 里新增条目（不能改、删 root 的）。
- 运维用 `docker exec -u 0` 进容器时：root 的 nix/comma 被配置成 `dummy://` store，会直接报错（store 数据库归 agent，
  agent 能预先登记伪造路径）；root 的 `TMPDIR`/`TMUX_TMPDIR` 是私有的 `/root/tmp`（镜像 ENV，不经 shell 的 exec 也是），
  bash 补全已关（它会加载命令旁边的补全脚本），`pip` 不从当前目录导入。不要以 root 在 agent 可写的目录（`/tmp`、
  `/var/tmp`、`/dev/shm`、`/workspace`、`/var/cache/shipyard`）下运行 python、cargo、npm/npx、uv 这类会从当前目录或
  上级目录加载代码/配置的工具，不要以 root 运行 agent 也在用的工具（camoufox-cli 会连到 agent
  起的 daemon socket），也不要 `source` workspace 里的文件。需要看沙箱时以 `-u 1000` 进去，并用登录 shell
  （`docker exec -it -u 1000 <ctr> bash -l`）：镜像 ENV 里的 `TMPDIR` 是 root 的，登录 shell 才会给 shipyard 换回 `/tmp`。
  这个 shell 的 PATH 比 agent 的少 `/usr/bin`（旧 NVIDIA runtime 注入的 `nvidia-smi` 等）和 `cargo install`/`bun -g` 的
  bin 目录，用绝对路径（`/usr/bin/nvidia-smi`）。
- CDI（NixOS 宿主）注入的宿主程序和驱动文件引用的、容器里没有的 store 路径，入口脚本在降权前都建成 root 所有的
  空目录占住，agent 不能抢先放库；本次启动认定的这些路径列在 `/run/ship/host-store-paths`。
- agent 和 Ship 服务同 uid：宿主需保持 `kernel.yama.ptrace_scope ≥ 1`（Arch、NixOS 默认即是），否则 agent 能 ptrace
  服务进程。

### Ship GPU

镜像预装 nixpkgs 的 CUDA toolkit（`cudaPackages.cudatoolkit`，含 `nvcc`，`CUDA_HOME`
指向它）和 cuDNN。镜像构建本身不需要 GPU；NVIDIA Container Toolkit 在 GPU 容器启动时
把宿主机的驱动库和 `nvidia-smi` 注入进来，入口脚本把它们链接到 Nix 程序查找驱动的
`/run/opengl-driver/lib`（宿主机是 NixOS 时 CDI 直接挂载这个目录）。宿主 NVIDIA
驱动需满足镜像中 CUDA 版本（当前 CUDA 13.x，需要 580 及以上驱动）的兼容要求。

`python-gpu` 的 `gpus: all` 由 Bay 映射为 Docker Engine `DeviceRequests`，方式由
`driver.docker.gpu_request` 决定：

- `auto`（默认）：Docker 的 `/info` 里有 CDI 设备 `nvidia.com/gpu=all` 就用 CDI，否则用旧的 nvidia 请求
- `cdi`：`{"Driver": "cdi", "DeviceIDs": ["nvidia.com/gpu=all"]}`，等同 `docker run --device nvidia.com/gpu=all`。
  NixOS 宿主只有这一种（`hardware.nvidia-container-toolkit.enable` + Docker `features.cdi`，没有 nvidia runtime）；
  CDI spec 把宿主的驱动库、`nvidia-smi` 和它要的 glibc 一起挂进容器
- `nvidia`：`{"Driver": "nvidia", "Count": -1, "Capabilities": [["gpu"]]}`，等同 `--gpus all`，需要 nvidia runtime

CDI spec 是按当时的驱动版本生成的静态文件，驱动升级后要重新生成（`nvidia-ctk cdi generate`，或启用
`nvidia-cdi-refresh.path`；NixOS 上由系统配置自动生成）。不要给 Compose 中的 `bay`、`gull-service`
或 AstrBot 服务添加 GPU reservation：reservation 只作用于那个静态 Compose 服务，不会
传播给 Bay 后续创建的 sandbox。唯一例外是 `dev/docker-compose.yaml` 中 profile 为
`build` 的静态 `ship` 服务。Gull 不会收到 GPU request。

### Profile API

通过 `GET /v1/profiles` 查看可用 profile：

```bash
# 基础信息
curl -H "Authorization: Bearer <your-api-key>" http://localhost:8114/v1/profiles

# 包含 description 和容器拓扑
curl -H "Authorization: Bearer <your-api-key>" "http://localhost:8114/v1/profiles?detail=true"
```

### upload / download

`upload` 和 `download` 功能已集成在 `filesystem` capability 中，无需单独声明。
对应 API 端点为 `POST .../filesystem/upload` 和 `GET .../filesystem/download`。

## 运维

### 停止 & 清理

```bash
# 停止 Bay（不影响已运行的 sandbox 容器）
docker compose down

# 停止 Bay 并清理所有 sandbox 容器
docker compose down
docker ps -a --filter "label=bay.managed=true" -q | xargs -r docker rm -f
docker volume ls --filter "label=bay.managed=true" -q | xargs -r docker volume rm
```

### 数据备份

```bash
# 备份 SQLite 数据库
docker cp bay:/app/data/bay.db ./bay-$(date +%Y%m%d).db

# 备份 cargo 存储
docker run --rm -v bay-cargos:/data -v $(pwd):/backup \
  alpine tar czf /backup/cargos-$(date +%Y%m%d).tar.gz -C /data .
```

### 监控

Bay 提供以下端点：

- `GET /health` — 健康检查（无需认证）
- `GET /v1/admin/gc/status` — GC 状态
- `POST /v1/admin/gc/run` — 手动触发 GC

### 升级

```bash
# 拉取新镜像（GHCR 自动构建）
docker compose pull

# 重建（Bay 容器无状态，sandbox 不受影响）
docker compose up -d --force-recreate bay
```

### 使用指定版本

默认使用 `latest` 标签。如需锁定版本，编辑对应文件中的镜像 tag：

```bash
# docker-compose.yaml 中 Bay 的镜像
image: ghcr.io/astrbotdevs/shipyard-neo-bay:0.1.0

# config.yaml 中 Ship/Gull 的镜像
image: "ghcr.io/astrbotdevs/shipyard-neo-ship:0.1.0"
image: "ghcr.io/astrbotdevs/shipyard-neo-gull:0.1.0"
```

可用标签格式：`latest`、`0.1.0`（semver）、`0.1`（major.minor）、`sha-abc1234`（commit hash）。

## 镜像来源

所有镜像通过 GitHub Actions CD 自动构建并推送到 GHCR：

| 镜像 | 地址 |
|------|------|
| Bay  | `ghcr.io/astrbotdevs/shipyard-neo-bay` |
| Ship | `ghcr.io/astrbotdevs/shipyard-neo-ship` |
| Gull | `ghcr.io/astrbotdevs/shipyard-neo-gull` |

触发方式：推送 `v*` 格式 tag 或在 GitHub Actions 页面手动触发。

## 安全建议

1. **必须配置 API Key** — 建议至少设置 `security.api_key`；若同时设置 `BAY_API_KEY`，以环境变量为准
2. **使用反向代理** — 在 Bay 前部署 nginx/traefik 进行 TLS 终止
3. **限制 Docker Socket 访问** — Bay 容器需要 Docker socket，建议使用 Docker Socket Proxy
4. **网络隔离** — sandbox 容器仅通过 `bay-network` 与 Bay 通信，不暴露宿主机端口
5. **定期备份** — SQLite 数据库和 cargo 存储
