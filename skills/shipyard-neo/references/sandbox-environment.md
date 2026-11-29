# Sandbox Environment Details

AstrBot binds one sandbox to the chat. Bay creates it from the profile `python-gpu`, its only profile: a single **Ship** container (Python, shell, files; no separate browser container) with 4 CPUs, 8 GiB memory, all NVIDIA GPUs and a 20 GiB disk budget, plus the workspace volume mounted at `/workspace`.

```
┌──────────────────────────────────────┐
│  Sandbox (profile python-gpu)        │
│  ┌────────────────────────────────┐  │
│  │  Ship container                │  │
│  │  NixOS, user shipyard, GPU     │  │
│  │  Python 3.13, Node, Rust, Nix  │  │
│  │  camoufox-cli browser          │  │
│  └──────────┬─────────────────────┘  │
│  ┌──────────┴─────────────────────┐  │
│  │  Workspace volume  /workspace  │  │
│  └────────────────────────────────┘  │
└──────────────────────────────────────┘
```

## Ship Container Environment

Ship containers run NixOS. Code runs as the unprivileged user `shipyard` (uid 1000, `HOME=/workspace`); there is **no root and no sudo** inside the sandbox. Preinstalled software comes from NixOS system packages; anything else runs through Nix without privileges. The default (and only) profile `python-gpu` gives 4 CPUs, 8 GiB memory, an NVIDIA GPU and a 20 GiB disk budget (workspace plus what the container writes outside it).

### Language Runtimes and Package Managers

| Runtime | Install more with |
|---------|-------------------|
| **Python 3.13** with preinstalled libraries (also behind the IPython kernel) | `pip install <pkg>` (goes to `~/.local`, in the workspace); `uv venv` / `uv run` for projects or other Python versions |
| **Node.js 24** and **bun** | `npm install`, `npm install -g <pkg>` (to `~/.local/bin`), `npx`, `bun add` |
| **Rust** stable (rustc, cargo, rustfmt, clippy, rust-analyzer) | `cargo install <crate>` |
| **Nix** (single-user, flakes on, registry `nixpkgs` = the system's own nixpkgs) | `nix shell nixpkgs#<pkg> -c <cmd>`, comma `, <cmd>` (finds the package), `nix profile install nixpkgs#<pkg>` |
| **CUDA** toolkit (`nvcc`, `CUDA_HOME`) + cuDNN | `pip install torch` etc. bring their own CUDA runtime |
| **Browser**: `camoufox-cli` (Camoufox, an anti-fingerprint Firefox, with snapshot/ref commands) | run `camoufox-cli skill` for its guide; `camoufox-python` for the Camoufox Python API. No Playwright/Chromium |
| **AI models**: `lmi` (client of the operator's local-multimodal-infra: ASR, TTS, OCR, detection, embeddings, chat, moderation) | `lmi models`, then `lmi run <task_kind> ... -o /workspace/out` (result saved as `<task_kind>-<task_id>.json`, stdout has its path; `--stdout` prints it whole); see `lmi --help`. Needs `LOCAL_INFRA_URL`/`LOCAL_INFRA_TOKEN` (never show their values) |

### Persistence and Disk Budget

Only `/workspace` (the Cargo Volume) persists. Everything installed elsewhere (Nix packages, caches) stays only while the container lives; when an idle sandbox is reclaimed, the next call starts a fresh container from the image. Keep install recipes (`requirements.txt`, `package.json`, `Cargo.toml`, a setup script) in `/workspace`. From 70 % of the 20 GiB budget the agent gets a separate warning message (with the Codex runner, after a sandbox tool call); at 100 % the container is recycled when at least 1 GiB was written outside `/workspace` (files in `/workspace` stay).

### Package Mirrors

Operators can preset mirrors through profile env (`SHIPYARD_PYPI_MIRROR`, `SHIPYARD_NPM_MIRROR`, `SHIPYARD_CRATES_MIRROR`, `SHIPYARD_NIX_MIRROR`, `SHIPYARD_RUSTUP_MIRROR`, `SHIPYARD_PYTHON_MIRROR`); Ship turns them into each tool's own setting at startup. Inside the sandbox they simply apply.

### Pre-installed Python Libraries

| Category | Libraries |
|----------|-----------|
| Data Science | numpy, pandas, scipy, scikit-learn, matplotlib, seaborn |
| Image Processing | Pillow, opencv (`cv2`), imageio |
| Document Processing | python-docx, python-pptx, openpyxl, xlrd, pypdf, pdfplumber, reportlab, fonttools |
| Web/XML | beautifulsoup4, lxml, jinja2, requests, httpx |
| Utilities | pydantic, tomli, tenacity, cachetools, tqdm, orjson, python-slugify, ipython |

### System Tools

Build: `gcc`, `make`, `cmake`, `ninja`, `meson`, `pkg-config`, autotools. CLI: `git`, `git-lfs`, `ssh`, `curl`, `wget`, `jq`, `rg`, `fd`, `sqlite3`, `tmux`, `htop`, `lsof`, `ip`, `rsync`, `tree`, `zip`/`unzip`/`7z`, `zstd`, `vim`, `nano`, `less`. Media/documents: `ffmpeg`, ImageMagick (`magick`), poppler (`pdftotext`, `pdftoppm`, ...).

### Fonts

CJK fonts (Noto Sans CJK, WenQuanYi Micro Hei / Zen Hei), emoji (Noto Color Emoji), Noto and DejaVu Sans are pre-installed. Matplotlib font cache is pre-warmed.

### Browser

`camoufox-cli` (Camoufox) runs inside this container; see [browser.md](browser.md). Save screenshots, downloads and generated files under `/workspace` so the file tools can reach them.

## Workspace Volume

| Property | Details |
|----------|---------|
| Mount path | `/workspace` (`HOME`) |
| Persistence | Survives container restarts and recycling; deleted with the sandbox |
| Budget | Counts toward the 20 GiB disk budget together with what the container writes outside it |
