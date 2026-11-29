# Sandbox Tools Reference (AstrBot)

Tools AstrBot offers for the chat's Shipyard Neo sandbox. None takes a sandbox ID: the sandbox is the one bound to the chat. `*` marks required parameters. Which tools appear depends on the runner and the user's permissions; the Codex runner replaces `astrbot_execute_shell` with `exec_command` / `write_stdin` and adds `apply_patch`.

## Commands

### `exec_command` (Codex runner)

Runs a command in a shell session as `shipyard`.

| Parameter | Type | Notes |
|-----------|------|-------|
| `cmd`* | string | Command line, run by the shell (`&&`, pipes, redirects work) |
| `workdir` | string | Working directory (relative paths are relative to `/workspace`) |
| `yield_time_ms` | integer | Return after this long at the latest (default 10 000, max 30 000); the command keeps running as a session, which is stopped about 30 minutes after it started (detach long jobs with `nohup … &`) |
| `max_output_tokens` | integer | Output cap for this call (the middle is cut) |
| `shell` | string | Shell to run `cmd` with |

The result has the output, the exit code when the command finished, or the session ID of a command still running.

### `write_stdin` (Codex runner)

| Parameter | Type | Notes |
|-----------|------|-------|
| `session_id`* | string | From `exec_command` |
| `chars` | string | Typed into the session; empty polls for new output |
| `yield_time_ms` | integer | How long to wait for output (max 30 000) |
| `max_output_tokens` | integer | Output cap |

### `astrbot_execute_shell` (other runners)

| Parameter | Type | Notes |
|-----------|------|-------|
| `command`* | string | Command line |
| `background` | boolean | Start it and return at once |
| `timeout` | integer | Seconds, at most 300 |
| `env` | object | Extra environment variables |

## Files

Paths are relative to the workspace root (`notes/todo.md`); `/workspace/notes/todo.md` means the same. Only the read and grep tools accept paths outside `/workspace`.

### `apply_patch` (Codex runner)

| Parameter | Type | Notes |
|-----------|------|-------|
| `patch`* | string | `*** Begin Patch` / `*** Add File:` / `*** Update File:` / `*** Move to:` / `*** Delete File:` / `*** End Patch` |

### `astrbot_file_read_tool`

| Parameter | Type | Notes |
|-----------|------|-------|
| `path`* | string | Text or image file |
| `offset`, `limit` | integer | Line window for long files |

### `astrbot_file_write_tool`

| Parameter | Type | Notes |
|-----------|------|-------|
| `path`* | string | Parent directories are created |
| `content`* | string | UTF-8 text |

### `astrbot_file_edit_tool`

| Parameter | Type | Notes |
|-----------|------|-------|
| `path`* | string | |
| `old`*, `new`* | string | Exact text to replace and its replacement |
| `replace_all` | boolean | Replace every occurrence |

### `astrbot_grep_tool`

| Parameter | Type | Notes |
|-----------|------|-------|
| `pattern`* | string | ripgrep pattern |
| `path`, `glob` | string | Where to search |
| `-A`, `-B`, `-C` | integer | Context lines |
| `result_limit` | integer | Cap on matches |

### `astrbot_upload_file`

Copies a host file (for example one the user attached) into the sandbox.

| Parameter | Type | Notes |
|-----------|------|-------|
| `local_path`* | string | Host path |

### `astrbot_download_file`

Copies a sandbox file to the host, where the copy stays, and by default sends it to the user too. To only send a file, use `send_message_to_user` with the sandbox path instead.

| Parameter | Type | Notes |
|-----------|------|-------|
| `remote_path`* | string | Sandbox path |
| `also_send_to_user` | boolean | Also send the copy to the chat (default true) |

## Execution History

Bay records every command run through its exec API, AstrBot's own probes included; the IDs are the evidence for skill candidates. With the Codex runner one `exec_command` call shows up as several records that share its 8-character session ID: the one that starts the session (its command text contains your command, quoted inside a wrapper script; its own output is just `tmux-ok`) and the polls that read the session's output (their command text has the session ID, not your command). `success` there is the wrapper's, not your command's exit code. Use the session ID to collect the start record and the poll records with the output, check that output, and annotate them.

### `astrbot_get_execution_history`

| Parameter | Type | Notes |
|-----------|------|-------|
| `exec_type` | string | `python`, `shell` or `browser` |
| `success_only` | boolean | |
| `limit`, `offset` | integer | Default 100 / 0 |
| `tags` | string | Comma-separated |
| `has_notes`, `has_description` | boolean | Only annotated records |

### `astrbot_annotate_execution`

| Parameter | Type | Notes |
|-----------|------|-------|
| `execution_id`* | string | |
| `description`, `tags`, `notes` | string | |

## Skill Lifecycle

See [skills-lifecycle.md](skills-lifecycle.md) for the workflow.

| Tool | Parameters |
|------|------------|
| `astrbot_create_skill_payload` | `payload`* (a JSON object with `skill_markdown`, plus e.g. `inputs`, `outputs`, `meta`; syncing to a local skill needs that object form), `kind` (default `astrbot_skill_v1`) |
| `astrbot_get_skill_payload` | `payload_ref`* |
| `astrbot_create_skill_candidate` | `skill_key`*, `source_execution_ids`* (array), `scenario_key`, `payload_ref` (needed for a release that is synced to a local skill) |
| `astrbot_list_skill_candidates` | `status`, `skill_key`, `limit`, `offset` |
| `astrbot_evaluate_skill_candidate` | `candidate_id`*, `passed`* (boolean), `score`, `benchmark_id`, `report` |
| `astrbot_promote_skill_candidate` | `candidate_id`* (needs a passing evaluation), `stage` (`canary` default, or `stable`), `sync_to_local` (default true; with `stable`, writes `payload.skill_markdown` to the local skill `neo_<skill_key>`; if that sync fails the new release is rolled back, except for the key's first release, which stays active unsynced: fix the cause and run `astrbot_sync_skill_release`). Promoting deactivates the key's other active releases: one active release per `skill_key` |
| `astrbot_list_skill_releases` | `skill_key`, `active_only`, `stage`, `limit`, `offset` |
| `astrbot_rollback_skill_release` | `release_id`* (does not re-sync the local skill: run `astrbot_sync_skill_release` afterwards: by `skill_key` it syncs the active stable release only; a canary needs its `release_id` with `require_stable: false`) |
| `astrbot_sync_skill_release` | `release_id` or `skill_key` (the key's active stable release), `require_stable` (default true; applies to `release_id`) |

## Browser Container Tools (not in this sandbox)

`astrbot_execute_browser`, `astrbot_execute_browser_batch` and `astrbot_run_browser_skill` drive a separate Gull browser container. The `python-gpu` profile has none, so use `camoufox-cli` in the sandbox instead ([browser.md](browser.md)).
