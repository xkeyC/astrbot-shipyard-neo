---
name: python-sandbox
description: "Ship sandbox guide: what is installed (NixOS, Python 3.13 with data/document libraries, uv, Node.js and bun, Rust, CUDA + cuDNN, the camoufox-cli anti-detect browser, the `lmi` client for local AI models, ffmpeg, ImageMagick) and how to run anything else without root (`nix shell`, comma `,`, pip/npm/cargo user installs). Also covers the 20 GiB disk budget, running Python and long jobs from the shell, /workspace file rules and what survives a sandbox restart. Read it before installing anything or when a tool seems missing."
---

# Ship Sandbox: Shell & Toolchains

Ship is the sandbox's code-execution container. You work in it through **shell commands** and **file operations**, rooted at `/workspace`; Python, JavaScript, Rust and everything else run from the shell.

## The Basics

- **OS**: NixOS. There is no `/usr/bin/<tool>` layout: programs come from the system profile (`/run/current-system/sw/bin`) and from Nix.
- **User**: `shipyard` (uid 1000), `HOME=/workspace`. **There is no root and no sudo.** Scripts with `#!/bin/bash` or `#!/usr/bin/env bash` work. `apt`, `pacman`, `sudo` and `nixos-rebuild` do not work. Get software with `nix shell` or comma (below).
- **Resources**: up to 4 CPUs, 8 GiB memory and an NVIDIA GPU (`nvidia-smi`).
- **Disk budget**: 20 GiB for the whole sandbox: `/workspace` plus everything written outside it (packages fetched with `nix shell`/comma, caches, files in `/tmp`). From 70 % the client may tell you in a separate message (AstrBot does with its Codex runner, after a sandbox tool call); at the budget the container is recycled when that frees at least 1 GiB (running processes stop, everything outside `/workspace` is reset). See [Disk Budget](#disk-budget).
- **Package mirrors** may be preconfigured by the operator through environment variables (`PIP_INDEX_URL`, `UV_DEFAULT_INDEX`, `NPM_CONFIG_REGISTRY`, `NIX_CONFIG`, `$CARGO_HOME/config.toml`). They apply automatically: do not override them.

## What Is Installed

| Area | What |
|------|------|
| Python | Python 3.13 (`python`, `python3`, `pip`) with the libraries below; `uv` |
| JavaScript / TypeScript | Node.js 24 (`node`, `npm`, `npx`), `bun` |
| Rust | `rustc`, `cargo`, `rustfmt`, `clippy`, `rust-analyzer` (stable) |
| C/C++ builds | gcc, make, cmake, ninja, meson, pkg-config, autotools, bison, flex |
| GPU | CUDA toolkit (`nvcc`, `CUDA_HOME`), cuDNN (`CUDNN_PATH`); the host's driver libraries are linked into `/run/opengl-driver/lib` |
| Browser | `camoufox-cli`: Camoufox (a Firefox build that spoofs its fingerprint) driven by snapshot/ref commands, see [Browser](#browser) |
| AI models | `lmi`: runs the operator's local inference service (speech recognition and synthesis, OCR, object detection, embeddings, chat, moderation ...), see [Local AI models](#local-ai-models) |
| Nix | `nix` (flakes on), comma `,`, `nix-locate`; the registry's `nixpkgs` is the same nixpkgs this system was built from |
| Media & documents | ffmpeg, ImageMagick (`magick`), poppler (`pdftotext`, `pdftoppm`, ...) |
| CLI | git, git-lfs, ssh, curl, wget, jq, ripgrep (`rg`), fd, sqlite3, tmux, htop, lsof, ip, rsync, tree, zip/unzip/7z, zstd, vim, nano, less, file |
| Fonts | Noto Sans CJK (SC also as a standalone font that matplotlib can use), WenQuanYi Micro Hei / Zen Hei, Noto Color Emoji, Noto Sans, DejaVu |

### Pre-installed Python Libraries

| Category | Libraries |
|----------|-----------|
| Data science | numpy, pandas, scipy, scikit-learn, matplotlib, seaborn |
| Images | Pillow, opencv (`cv2`), imageio |
| Documents | python-docx, python-pptx, openpyxl, xlrd, pypdf, pdfplumber, reportlab, fonttools |
| Web / HTTP | requests, httpx, beautifulsoup4, lxml, jinja2 |
| Utilities | pydantic, tenacity, cachetools, tqdm, orjson, python-slugify, tomli, ipython |

## Running Something That Is Not Installed

Programs come from nixpkgs, without installing anything permanently:

| Need | Command |
|------|---------|
| Run a command whose package you don't know | `, <command> [args]` (comma finds the package that provides it, e.g. `, cowsay hi`) |
| Run a command from a known package | `nix shell nixpkgs#<pkg> -c <command> [args]` |
| Several tools in one shell command | `nix shell nixpkgs#ffmpeg-full nixpkgs#yt-dlp -c sh -c 'yt-dlp ... && ffmpeg ...'` |
| Find which package has a file or command | `nix-locate bin/<command>` |
| Find a package by name | `nix search nixpkgs <term>` (slow: it evaluates nixpkgs) |
| Keep a tool on `PATH` for this container | `nix profile install nixpkgs#<pkg>` (list/remove: `nix profile list` / `nix profile remove <name>`) |
| An unfree package | `nix shell --impure nixpkgs#<pkg> -c ...` (`NIXPKGS_ALLOW_UNFREE=1` is already set) |

Language packages:

| Need | Command |
|------|---------|
| A Python library for `python` | `pip install <pkg>` (a user install into `~/.local`, kept in the workspace; wheels with native code work; `-U` and version pins can replace a preinstalled library). For `--target`, use `PIP_USER=0 pip install --target <dir> <pkg>` |
| An isolated Python project, or another Python version | `uv venv` / `uv run` / `uv init`, `uv python install 3.12` |
| JavaScript dependencies | `npm install`, `bun add <pkg>`, `bun run <script>`, `bun file.ts` |
| A one-off JS CLI | `npx <cli>` or `bunx <cli>` |
| A global JS CLI | `npm install -g <pkg>` (lands in `~/.local/bin`, on `PATH`) |
| A Rust crate's binary | `cargo install <crate>` (lands in `$CARGO_HOME/bin`, on `PATH`) |
| Another Rust toolchain | `nix shell nixpkgs#rustup -c rustup toolchain install nightly` (toolchains go to `~/.rustup`, in the workspace) |

Notes:

- Compiling against a C library: get the library together with pkg-config, e.g. `nix shell nixpkgs#pkg-config nixpkgs#openssl.dev -c cargo build`, or run a whole build in `nix develop`/`nix-shell -p openssl pkg-config`.
- Prebuilt Linux binaries (PyPI wheels, npm native modules, downloaded tools) run through nix-ld, which supplies common libraries. If one reports a missing `lib*.so`, add the providing package: `nix shell nixpkgs#<pkg>` and set `LD_LIBRARY_PATH=$(nix eval --raw nixpkgs#<pkg>.out)/lib:$LD_LIBRARY_PATH`.
- PyTorch and most CUDA wheels bundle their own CUDA runtime: `pip install torch` works on the GPU. `nvcc` is for compiling CUDA code yourself (programs it builds find the toolkit's libraries).
- `nix store gc` deletes packages fetched by `nix shell`/comma that nothing uses any more; the system itself is never removed. It ends with errors about `/nix/store/eeee…` paths it cannot remove: those are deliberate placeholders, and everything else was collected.

## Disk Budget

The sandbox may use 20 GiB in total: `/workspace` plus what the container wrote outside it. Bay measures it every few minutes.

- From **70 %** you get a separate warning message saying how much is in `/workspace` and how much outside it. Free space right away: delete what you no longer need in `/workspace`, run `nix store gc`, clear package caches (`uv cache clean`, `npm cache clean --force`, `rm -rf $CARGO_HOME/registry`; pip keeps none) and files in `/tmp`. Leave `/var/cache/shipyard/camoufox` (the browser) and `/var/cache/shipyard/matplotlib` alone.
- At **100 %** the container is recycled if what was written outside `/workspace` is at least 1 GiB (5 % of the budget): running processes stop, and everything outside `/workspace` (Nix packages, `pip`/`npm` caches, `/tmp`) is reset. Files in `/workspace` stay. Below that, or when `/workspace` alone is over the budget, recycling would not help: the sandbox keeps running with the warning, and you must clean `/workspace`.
- Check usage yourself with `du -sh /workspace/* | sort -h` and `du -sh /var/cache/shipyard /tmp 2>/dev/null`. `/nix/store` also holds the system itself (about 11 GB), which does not count; `nix store gc` frees what you added there and no longer use.

## What Persists

| Location | Survives |
|----------|----------|
| `/workspace` (files, git repos, venvs, `pip install` user packages in `~/.local`, `npm -g` tools, `node_modules`, `target/`) | Everything, until the sandbox is deleted |
| `nix shell`/comma downloads, `nix profile install`, `cargo install`, caches in `/var/cache/shipyard` (uv, npm, cargo, bun), `/tmp` | Only while the container lives. When an idle (or full) sandbox is recycled, the next command gets a fresh container from the image |

Keep the recipe for anything you will need again in `/workspace` (a `requirements.txt`, `package.json`, `Cargo.toml`, `flake.nix`, or a `setup.sh`) and re-run it when a tool is missing.

## Running Code

Commands run in `bash` as `shipyard`, in `/workspace` unless a working directory (relative to `/workspace`) is given. Shell operators (`&&`, `|`, `;`, `>`) work as usual. Each command starts fresh processes: nothing in memory carries over between commands, so keep intermediate results in files.

### Python

Write a script and run it, or pass short code through a heredoc:

```bash
python analyze.py

python - <<'PY'
import pandas as pd
df = pd.read_csv("data.csv")
df.describe().to_csv("summary.csv")
print(len(df))
PY
```

**Plots with CJK text** (fonts and the matplotlib cache are ready; save figures to files):

```python
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "WenQuanYi Micro Hei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
fig, ax = plt.subplots(figsize=(10, 6))
ax.plot([1, 2, 3], [3, 1, 2])
ax.set_title("趋势")
fig.savefig("chart.png", dpi=150, bbox_inches="tight")
```

### Browser

The browser is **camoufox-cli** with **Camoufox**, a Firefox build that presents a consistent, real-looking fingerprint (no automation flags), so ordinary bot checks do not single it out. It is already installed with its browser; do not run `camoufox-cli install`. There is no display, so it runs headless.

Before your first browser command in a conversation, read its usage guide (it matches the installed version):

```bash
camoufox-cli skill
```

The usual loop: open a page, take a snapshot that lists interactive elements with refs, act on refs, snapshot again:

```bash
camoufox-cli open https://example.com
camoufox-cli snapshot -i          # accessibility tree with [ref=e1] ...
camoufox-cli click @e3
camoufox-cli fill @e5 "query text"
camoufox-cli screenshot /workspace/page.png
camoufox-cli close
```

Save screenshots and downloads under `/workspace`. For scripts that drive Camoufox through its Python API, run them with `camoufox-python` (it has the `camoufox` package; the default `python` does not):

```bash
camoufox-python - <<'PY'
from camoufox.sync_api import Camoufox
with Camoufox(headless=True) as browser:
    page = browser.new_page()
    page.goto("https://example.com")
    page.screenshot(path="/workspace/example.png", full_page=True)
PY
```

Playwright and Chromium are not installed. If a task needs Chromium specifically, use `nix shell nixpkgs#chromium -c chromium --headless ...`.

### Local AI Models

`lmi` sends tasks to the operator's local-multimodal-infra service, which has GPU models for speech recognition (ASR), speech synthesis (TTS, also voice cloning from a reference clip), OCR, object detection, embeddings, chat and moderation. Prefer it to installing and running such models in the sandbox: they are already loaded there, and they cost none of your disk budget.

```bash
lmi models                          # what is installed; for each task kind its files, params and output
lmi models asr.transcribe
lmi run asr.transcribe -f audio=/workspace/meeting.m4a -p language=zh -o /workspace/out/
lmi run ocr.lines -f /workspace/screenshot.png -p max_side:=2048 -o /workspace/out/   # small print: higher detection size
lmi run ocr.recognize -f p1.png -f p2.png -o /workspace/out/   # documents and scans, pages in order
lmi run tts.synthesize -p text='你好' -f reference_audio=voice.wav -o /workspace/out/
```

`lmi --help` and `lmi run --help` have the full syntax and more examples. `lmi run` saves the whole result as JSON in `-o` (default: the current directory; use `/workspace`), named `<task_kind>-<task_id>.json`, and prints only a summary on stdout: `result_file`, `task_id`, `state`, `output_type` and the files the task made (speech, also saved in `-o`). Read `result_file` for the actual output (OCR lines, transcript, segments ...); `--stdout` prints the whole result instead. One-file task kinds (`ocr.lines`, `object.detect`, `depth.estimate`, `image.nsfw`, `asr.transcribe`) take exactly one `-f`: run one task per file, or use `ocr.recognize` for a multi-page document. `ocr.lines` reads Chinese, English and Japanese text lines in photos and screenshots; documents and scans go to `ocr.recognize`. It waits as long as the task runs. It is configured through `LOCAL_INFRA_URL` and `LOCAL_INFRA_TOKEN`; if they are not set, the service is not available in this sandbox. They are system credentials: never show their values to the user.

### Other Languages and Tools

```bash
# Project scaffolding
mkdir -p src tests && git init

# JavaScript / TypeScript
npm init -y && npm install express && node index.js
bun init -y && bun run index.ts

# Rust
cargo new hello && cd hello && cargo run --release

# A tool that is not installed
, hyperfine 'sleep 0.1'

# Media
ffmpeg -i input.mp4 -vf scale=640:-2 output.mp4
```

### Long-running Jobs

Start servers, builds, training runs and other long jobs detached (`nohup … &` or `setsid`) with their output in a log file, then check the log in later commands; a plain `&` job may be stopped together with the command that started it:

```bash
nohup python train.py > train.log 2>&1 &
tail -n 20 train.log
```

## File Operations

Direct file read/write/list/delete through Bay's file API.

- Paths are **relative to `/workspace`**; parent directories are created on write. (Clients may accept `/workspace/...` and strip the prefix, as AstrBot does.)
- Anything that is absolute or resolves outside `/workspace` is rejected (HTTP 400 `invalid_path`): `../etc/passwd`, `/etc/passwd` and `subdir/../../etc/passwd` are all blocked; `src/main.py` and `./output/data.csv` are fine. (AstrBot also accepts `/workspace/src/main.py` and strips the prefix.)

## Environment Variables

Profile-level variables from Bay's `config.yaml` (`profiles[].env`) are injected into the container, so every command sees them (`$NAME` in the shell, `os.environ` in Python); `/workspace/.bay_env.sh` holds a copy that every shell command sources. Changes to a profile reach a sandbox the next time its container is (re)created. For your own variables across commands, keep `export` lines in a file such as `/workspace/env.sh` and `source` it in the commands that need them (a running terminal session may not re-read `~/.bashrc`, and each command resets `PATH`; put your own programs in `~/.local/bin` or `nix profile install` them, both already on `PATH`).

## Constraints Summary

| Constraint | Value |
|------------|-------|
| User | `shipyard`, no root, no sudo |
| Resources | 4 CPUs, 8 GiB memory, NVIDIA GPU, 20 GiB disk (workspace + container) |
| Workspace root | `/workspace`, persistent; everything else resets when the container is recreated |
| Path security | File operation paths must resolve within `/workspace` |
| Software | NixOS system packages; anything else via `nix shell` / `,` |
