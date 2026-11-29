---
name: shipyard-neo
description: "How to work in the Shipyard Neo sandbox that AstrBot gives this chat: running commands (exec_command / write_stdin, or astrbot_execute_shell), editing and moving files (apply_patch, astrbot_file_* tools, astrbot_upload_file / astrbot_download_file), the browser (camoufox-cli in the sandbox), the 20 GiB disk budget and its warnings, and the Neo skill lifecycle tools (execution history, payload → candidate → release). Use it when a task needs the sandbox, when a sandbox tool fails in a confusing way, or when turning a proven workflow into a reusable skill."
---

# Shipyard Neo Sandbox (AstrBot)

AstrBot binds one Shipyard Neo sandbox to this chat and starts it on the first sandbox tool call. There is **no sandbox ID to pass and no create/delete step**: every sandbox tool works on the chat's own sandbox. The sandbox is a NixOS container (user `shipyard`, no root) with 4 CPUs, 8 GiB memory, an NVIDIA GPU and a 20 GiB disk budget; `/workspace` is its persistent home. What is installed and how to add more is in the sandbox's own guide, the `python-sandbox` skill (also [references/sandbox-environment.md](references/sandbox-environment.md)).

The examples below give a tool name and its JSON arguments. Call the tools the way your runtime offers them (directly, or from `run_code` in code mode); the arguments are the same.

## Which Tool For What

| Task | Tool |
|------|------|
| Run a command, a script, a build, a server | `exec_command` (Codex runner) or `astrbot_execute_shell` (other runners) |
| Feed input to / poll a running command | `write_stdin` |
| Create, edit, move or delete files | `apply_patch` (Codex runner); `astrbot_file_write_tool`, `astrbot_file_edit_tool` |
| Read a file (text or image) | `astrbot_file_read_tool` |
| Search file contents | `astrbot_grep_tool`, or `rg` through `exec_command` |
| A file the user sent → into the sandbox | `astrbot_upload_file` |
| A sandbox file → to the user | `send_message_to_user` with the sandbox path (on platforms that allow bot-initiated messages; do not download it first) |
| A sandbox file → kept on the host | `astrbot_download_file` (only when a host copy is wanted; it also sends the file to the user unless `also_send_to_user` is false) |
| Web pages, logins, screenshots | `camoufox-cli` through `exec_command` ([references/browser.md](references/browser.md)) |
| Speech to text, text to speech, OCR, object detection, embeddings with the operator's GPU models | `lmi` through `exec_command` (`lmi models` first; see the `python-sandbox` skill) |
| What ran before in this sandbox | `astrbot_get_execution_history`, `astrbot_annotate_execution` |
| Turn a proven workflow into a skill | `astrbot_create_skill_payload` → `astrbot_create_skill_candidate` → `astrbot_promote_skill_candidate` ([references/skills-lifecycle.md](references/skills-lifecycle.md)) |

Full parameter lists: [references/tools-reference.md](references/tools-reference.md).

## Running Commands

`exec_command` runs `cmd` in a fresh shell (`sh`, or the one `shell` names) as `shipyard`, in `/workspace` unless `workdir` says otherwise:

```
exec_command {"cmd": "python analyze.py data.csv", "workdir": "project"}
exec_command {"cmd": "pip install tabulate && python -c 'import tabulate'"}
```

- It returns when the command exits or after `yield_time_ms` at the latest (default 10 000, at most 30 000); a command still running then keeps running as a session, and the result gives its session ID. Continue with `write_stdin` (`chars: ""` just polls; `chars: "q"` types into it). A session whose turn ended reports back by itself when it finishes.
- A session still running about 30 minutes after it started is stopped. Anything a command starts with a plain `&` ends when that command ends. For servers, training runs and other long jobs, detach them: `nohup python train.py > train.log 2>&1 &` (or `setsid`), then check the log in later calls.
- Commands get a real terminal when tmux is available (it is), so prompts, REPLs and progress bars behave as for a person.
- Nothing in memory carries over between calls: keep intermediate results in files.
- Missing tools: `, <command>` (comma) or `nix shell nixpkgs#<pkg> -c <command>`; Python packages: `pip install <pkg>` (into `~/.local`, kept in the workspace).

`astrbot_execute_shell` is the one-shot form (`command`, `timeout` up to 300 s, `background`) for runners without `exec_command`.

## Files

- File tool paths are relative to the workspace root (`report.md`, `out/chart.png`); `/workspace/...` means the same. Writing, editing, uploading, downloading and sending take nothing outside `/workspace`; `astrbot_file_read_tool` and `astrbot_grep_tool` also read other absolute paths (a log in `/tmp`).
- `apply_patch` takes a Codex-style patch (`*** Begin Patch` … `*** End Patch`) and is the way to make edits with the Codex runner.
- To give the user a file you made, send it with `send_message_to_user` using its sandbox path. `astrbot_download_file` copies to the host and leaves that copy there.
- Files the user attached live on the host; `astrbot_upload_file` puts them into the sandbox first.

## Browser

The sandbox has **camoufox-cli** with Camoufox, a Firefox build that presents a consistent, real-looking fingerprint. Drive it with `exec_command`: open a page, take a snapshot that lists interactive elements with refs, act on refs. Run `camoufox-cli skill` once before the first browser command for its usage guide. Details: [references/browser.md](references/browser.md).

The `astrbot_execute_browser*` and `astrbot_run_browser_skill` tools need a separate browser container, which this sandbox's profile (`python-gpu`) does not have; they may be offered before the sandbox has started and then fail. Use camoufox-cli.

## Disk Budget and Notices

The sandbox may use 20 GiB: `/workspace` plus what the container writes outside it (packages fetched with `nix shell`/comma, caches, `/tmp`). Bay measures it every few minutes.

- From 70 % a **separate message** (`<sandbox_disk_notice>`) tells you the usage. It comes with the Codex runner, after a sandbox tool call (Bay is asked at most once a minute, and a warning is repeated at most every 30 minutes). Clean up before you continue: delete what you no longer need in `/workspace`, `nix store gc`, clear package caches.
- At 100 % the container is recycled if at least 1 GiB (5 % of the budget) was written outside `/workspace`: running processes stop and everything outside `/workspace` is reset; a notice says so. Otherwise, or when `/workspace` alone is over the budget, it keeps running with the warning: clean `/workspace`.

## What Persists

- `/workspace` (files, git repos, venvs, pip user packages, `npm -g` tools) survives until the sandbox is deleted. A sandbox nobody uses for its TTL (12 h by default, set by the operator) is deleted with its workspace; every use renews the TTL.
- Everything else (Nix packages from `nix shell`/comma, `nix profile`, `cargo install`, caches in `/var/cache/shipyard`, `/tmp`) lasts only as long as the container. An idle sandbox's container is reclaimed (12 h idle), a full one is recycled; the next tool call starts a fresh container from the image. Keep install recipes (`requirements.txt`, `package.json`, `flake.nix`, a `setup.sh`) in `/workspace`.

## Reusable Skills (Neo Lifecycle)

Proven workflows become Neo skills through payload → candidate → release, never by writing skill folders by hand:

1. `astrbot_create_skill_payload` with `{"payload": {"skill_markdown": "...", "inputs": {...}, "outputs": {...}}}` → `payload_ref`
2. `astrbot_create_skill_candidate` with `skill_key`, `source_execution_ids` (records from `astrbot_get_execution_history` that show the work; see the reference for how `exec_command` shows up there) and `payload_ref` → `candidate_id`
3. `astrbot_evaluate_skill_candidate` with `passed: true` (required: a candidate without a passing evaluation cannot be promoted), then `astrbot_promote_skill_candidate` with `stage: "canary"` to try it or `stage: "stable"` (+ `sync_to_local: true`) to publish it as a local `neo_<skill_key>` skill

Updating a skill means a new payload, candidate and release, not editing the old folder. See [references/skills-lifecycle.md](references/skills-lifecycle.md).

## Key Constraints

| Constraint | Value |
|------------|-------|
| Sandbox | One per chat, bound by AstrBot; no sandbox IDs |
| User | `shipyard`, no root, no sudo |
| Resources | 4 CPUs, 8 GiB memory, NVIDIA GPU, 20 GiB disk |
| File tool paths | Relative to the workspace root (or `/workspace/...`); writes stay inside `/workspace` |
| Persistence | `/workspace` only |
